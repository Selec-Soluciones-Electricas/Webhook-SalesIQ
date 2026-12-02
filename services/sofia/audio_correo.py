"""Adjunto opcional de Retell; no bloquea ni reintenta el envío de correo."""
import logging
import os
import re
import time
from urllib.parse import urlsplit

import requests

MAX_BYTES = 999_000
BASE = "https://www.zohoapis.com/crm/v8"
CALL_ID = re.compile(r"call_[A-Za-z0-9_-]{1,123}\Z")
HOST = re.compile(r"(?:retellai\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com|dxc03zgurdly9\.cloudfront\.net)\Z")


def _audio(call_id, max_bytes=MAX_BYTES, max_segundos=10):
    key = os.getenv("RETELL_API_KEY", "").strip()
    agente = os.getenv("RETELL_SOFIA_AGENT_ID", "").strip()
    if not key or not agente or not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
        return None
    with requests.get("https://api.retellai.com/v2/get-call/" + call_id,
                      headers={"Authorization": "Bearer " + key},
                      timeout=(3, 5), allow_redirects=False) as r:
        if r.status_code != 200:
            logging.getLogger(__name__).warning(
                "[SOFIA AUDIO] Retell HTTP=%s", r.status_code
            )
            return None
        llamada = r.json()
    if (not isinstance(llamada, dict) or llamada.get("call_id") != call_id
            or llamada.get("agent_id") != agente or llamada.get("call_status") != "ended"
            or llamada.get("call_type") != "phone_call"):
        return None
    # Priorizar la versión sin datos sensibles si Retell la ofrece.
    url = llamada.get("scrubbed_recording_url") or llamada.get("recording_url")
    if not isinstance(url, str):
        logging.getLogger(__name__).warning(
            "[SOFIA AUDIO] grabacion no disponible"
        )
        return None
    u = urlsplit(url)
    if (u.scheme != "https" or not HOST.fullmatch(u.hostname or "")
            or u.username or u.password or u.port not in (None, 443)
            or not u.path.lower().endswith(".wav")):
        logging.getLogger(__name__).warning(
            "[SOFIA AUDIO] URL rechazada por validacion de seguridad"
        )
        return None
    inicio = time.monotonic()
    # No enviar el token de Retell al almacenamiento ni seguir redirecciones.
    with requests.get(url, stream=True, timeout=(3, 5), allow_redirects=False) as r:
        if r.status_code != 200:
            logging.getLogger(__name__).warning(
                "[SOFIA AUDIO] descarga HTTP=%s", r.status_code
            )
            return None
        longitud = r.headers.get("Content-Length")
        if longitud is not None and (not longitud.isdecimal() or int(longitud) > max_bytes):
            logging.getLogger(__name__).warning(
                "[SOFIA AUDIO] omitido: tamano no admitido bytes=%s",
                longitud if longitud.isdecimal() else "desconocido",
            )
            return None
        buffer = bytearray()
        for fragmento in r.iter_content(chunk_size=16384):
            if time.monotonic() - inicio > max_segundos or len(buffer) + len(fragmento) > max_bytes:
                return None
            buffer.extend(fragmento)
        if longitud is not None and len(buffer) != int(longitud):
            return None
    if len(buffer) < 44 or buffer[:4] != b"RIFF" or buffer[8:12] != b"WAVE":
        return None
    return bytes(buffer)


def adjuntar_audio(payload, call_id, crm_token):
    if os.getenv("SOFIA_PROD_MAIL_AUDIO_ENABLED", "false").strip().lower() != "true":
        return
    try:
        audio = _audio(call_id)
        if audio is None:
            logging.getLogger(__name__).warning("[SOFIA AUDIO] omitido: no disponible o excede limite")
            return
        with requests.post(BASE + "/files", headers={"Authorization": "Zoho-oauthtoken " + crm_token},
                           files={"file": ("Sofia-" + call_id + ".wav", audio, "audio/wav")},
                           timeout=(3, 10), allow_redirects=False) as r:
            if r.status_code not in (200, 201):
                logging.getLogger(__name__).warning("[SOFIA AUDIO] carga no confirmada HTTP=%s", r.status_code)
                return
            datos = r.json().get("data")
        fila = datos[0] if isinstance(datos, list) and len(datos) == 1 else None
        if not isinstance(fila, dict) or fila.get("code") != "SUCCESS" or fila.get("status") != "success":
            return
        detalles = fila.get("details")
        ident = detalles.get("id") if isinstance(detalles, dict) else None
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", ident):
            return
        payload["data"][0]["attachments"] = [{"id": ident}]
        logging.getLogger(__name__).warning(
            "[SOFIA AUDIO] adjunto preparado bytes=%s", len(audio)
        )
    except Exception:
        # No registrar URLs firmadas, credenciales ni contenido de audio.
        logging.getLogger(__name__).warning("[SOFIA AUDIO] omitido por error de descarga o carga")

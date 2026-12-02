import logging
import os
import re

from services.sofia.audio_correo import _audio, CALL_ID

LOG = logging.getLogger(__name__)
MAX_BYTES = 20_000_000
CRM = "https://www.zohoapis.com/crm/v8"
CREATOR = (
    "https://www.zohoapis.com/creator/v2.1/data/"
    "selecspa/selec"
)


def activo():
    return os.getenv(
        "SOFIA_PROD_RECORD_AUDIO_ENABLED", "false"
    ).strip().lower() == "true"


def _id_valido(ident):
    return re.fullmatch(
        r"[0-9]{10,25}", str(ident or "")
    ) is not None


def _resultado(destino, estado):
    LOG.warning(
        "[SOFIA AUDIO REGISTRO] destino=%s estado=%s",
        destino, estado,
    )
    return estado


def _archivo(call_id):
    if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
        return None

    audio = _audio(
        call_id,
        max_bytes=MAX_BYTES,
        max_segundos=30,
    )

    if (
        not isinstance(audio, bytes)
        or len(audio) < 44
        or len(audio) > MAX_BYTES
        or audio[:4] != b"RIFF"
        or audio[8:12] != b"WAVE"
    ):
        return None

    return ("Sofia-" + call_id + ".wav", audio, "audio/wav")


def guardar_creator(call_id, ident, fila, token, post):
    if not activo():
        return "desactivado"

    try:
        if (
            not _id_valido(ident)
            or not isinstance(fila, dict)
            or str(fila.get("ID")) != str(ident)
            or not token
        ):
            return _resultado("CREATOR", "registro_invalido")

        # Nunca sobrescribir archivos existentes.
        if "Archivos" not in fila:
            return _resultado("CREATOR", "campo_no_visible")

        if fila["Archivos"] not in (None, "", []):
            return _resultado("CREATOR", "campo_ocupado")

        archivo = _archivo(call_id)

        if archivo is None:
            return _resultado("CREATOR", "audio_no_disponible")

        url = (
            CREATOR + "/report/Licitaci_n_Report/"
            + str(ident) + "/Archivos/upload"
        )

        r = post(
            url,
            headers={"Authorization": "Zoho-oauthtoken " + token},
            params={"skip_workflow": '["schedules","form_workflow"]'},
            files={"file": archivo},
            timeout=(5, 30),
            allow_redirects=False,
        )

        datos = r.json()

        LOG.warning(
            "[SOFIA AUDIO CREATOR] HTTP=%s codigo=%s bytes=%s",
            r.status_code,
            datos.get("code") if isinstance(datos, dict) else None,
            len(archivo[1]),
        )

        if (
            r.status_code in (200, 201)
            and isinstance(datos, dict)
            and datos.get("code") == 3000
        ):
            return _resultado("CREATOR", "subido")

        return _resultado("CREATOR", "carga_no_confirmada")

    except Exception as exc:
        return _resultado(
            "CREATOR", "error_" + type(exc).__name__
        )


def guardar_caso(call_id, ident, token, get, post):
    if not activo():
        return "desactivado"

    try:
        if (
            not _id_valido(ident)
            or not isinstance(call_id, str)
            or not CALL_ID.fullmatch(call_id)
            or not token
        ):
            return _resultado("CASO_CRM", "registro_invalido")

        url = CRM + "/Cases/" + str(ident) + "/Attachments"
        headers = {"Authorization": "Zoho-oauthtoken " + token}
        nombre = "Sofia-" + call_id + ".wav"

        # Comprobar que no exista la misma grabacion.
        lectura = get(
            url,
            headers=headers,
            params={"fields": "id,File_Name"},
            timeout=15,
            allow_redirects=False,
        )

        if lectura.status_code == 200:
            datos = lectura.json()
            filas = datos.get("data")
            info = datos.get("info") or {}

            if not isinstance(filas, list):
                return _resultado("CASO_CRM", "lista_invalida")

            if any(
                isinstance(x, dict)
                and x.get("File_Name") == nombre
                for x in filas
            ):
                return _resultado("CASO_CRM", "ya_adjunto")

            if (
                info.get("more_records") is not False
                or any(
                    not isinstance(x, dict)
                    or not isinstance(x.get("File_Name"), str)
                    for x in filas
                )
            ):
                return _resultado("CASO_CRM", "lista_incompleta")

        elif lectura.status_code != 204:
            LOG.warning(
                "[SOFIA AUDIO CASO] consulta HTTP=%s",
                lectura.status_code,
            )
            return _resultado("CASO_CRM", "consulta_no_confirmada")

        archivo = _archivo(call_id)

        if archivo is None:
            return _resultado("CASO_CRM", "audio_no_disponible")

        r = post(
            url,
            headers=headers,
            files={"file": archivo},
            timeout=(5, 30),
            allow_redirects=False,
        )

        datos = r.json()
        filas = datos.get("data") if isinstance(datos, dict) else None

        LOG.warning(
            "[SOFIA AUDIO CASO] HTTP=%s bytes=%s",
            r.status_code, len(archivo[1]),
        )

        if (
            r.status_code in (200, 201)
            and isinstance(filas, list)
            and len(filas) == 1
            and isinstance(filas[0], dict)
            and filas[0].get("code") == "SUCCESS"
            and filas[0].get("status") == "success"
        ):
            return _resultado("CASO_CRM", "subido")

        return _resultado("CASO_CRM", "carga_no_confirmada")

    except Exception as exc:
        return _resultado(
            "CASO_CRM", "error_" + type(exc).__name__
        )

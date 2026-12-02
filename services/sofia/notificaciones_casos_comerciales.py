"""Correo para un Caso REAL recién creado. Sin envíos sobre ya_registrado.

Modo prueba: únicamente ederth@selec.cl. Para correos reales se exigen
aprobación y direcciones explícitas por variable de entorno.
"""

import os
import re
from html import escape
from urllib.parse import urlparse

import requests

from services.sofia import numeracion_nombres

from services.sofia.crm_produccion import obtener_conexion_produccion
from services.sofia.casos_comerciales import BASE, ID, NUM

ORG_UI = "org706345205"
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\Z")


def _activo(nombre):
    return os.getenv(nombre, "false").strip().lower() == "true"


def _url_retell(call_id):
    plantilla = os.getenv("SOFIA_RETELL_CALL_URL_TEMPLATE", "").strip()
    if plantilla.count("{call_id}") != 1:
        return None
    url = plantilla.replace("{call_id}", call_id)
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or (host != "retellai.com" and not host.endswith(".retellai.com")) or u.username or u.password:
        return None
    return url


def _destinatarios(tipo, prueba):
    if prueba:
        if _activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED"):
            return None
        correo = os.getenv("SOFIA_PROD_REAL_CASES_MAIL_TEST_TO", "").strip().lower()
        return [{"email": correo, "user_name": "Prueba Sofía"}] if correo == "ederth@selec.cl" else None
    if not (_activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED") and
            _activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED")):
        return None
    from services.sofia.destinatarios_comerciales import destinatarios_reales
    return destinatarios_reales(tipo)


def notificar_caso_comercial_creado(decision, clasificacion, *, conexion=None, http_post=None):
    if not _activo("SOFIA_PROD_REAL_CASES_MAILS_ENABLED"):
        return {"estado": "desactivado"}
    if not isinstance(decision, dict) or decision.get("estado") != "creado":
        return {"estado": "bloqueado", "motivo": "caso_no_recien_creado"}
    if not isinstance(clasificacion, dict):
        return {"estado": "bloqueado", "motivo": "clasificacion_invalida"}
    call_id = clasificacion.get("call_id")
    caso_id = str(decision.get("case_id") or "")
    tipo = clasificacion.get("tipo_solicitud")
    prueba = decision.get("prueba")
    if not isinstance(call_id, str) or ID.fullmatch(call_id) is None or NUM.fullmatch(caso_id) is None or tipo not in ("postventa", "consulta", "cotizacion_incompleta") or type(prueba) is not bool:
        return {"estado": "bloqueado", "motivo": "identificadores_invalidos"}
    destinos = _destinatarios(tipo, prueba)
    from_email = os.getenv("SOFIA_PROD_REAL_CASES_MAIL_FROM", "").strip()
    retell = _url_retell(call_id)
    if not destinos or EMAIL.fullmatch(from_email) is None or not retell:
        return {"estado": "bloqueado", "motivo": "correo_no_autorizado"}

    try:
        c = conexion if conexion is not None else obtener_conexion_produccion()
        if not isinstance(c, dict) or c.get("base") != "https://www.zohoapis.com" or not callable(c.get("http_get")) or not callable(c.get("obtener_token")):
            return {"estado": "bloqueado", "motivo": "conexion_invalida"}
        token = c["obtener_token"]()
        if not isinstance(token, str) or not token:
            return {"estado": "bloqueado", "motivo": "token_no_disponible"}
        h = {"Authorization": "Zoho-oauthtoken " + token}
        r = c["http_get"](BASE + "/Cases/" + caso_id, headers=h,
            params={"fields": "id,Subject,Description,ID_de_llamada_Retell,Case_Number,Registro_de_prueba_Sof_a"},
            timeout=20, allow_redirects=False)
        if r.status_code != 200:
            return {"estado": "bloqueado", "motivo": "caso_no_verificable"}
        cuerpo = r.json()
        datos = cuerpo.get("data") if isinstance(cuerpo, dict) else None
        if not isinstance(datos, list) or len(datos) != 1 or not isinstance(datos[0], dict):
            return {"estado": "bloqueado", "motivo": "caso_no_verificable"}
        caso = datos[0]
        descripcion = caso.get("Description")
        asunto = caso.get("Subject")
        numero_sofia = numeracion_nombres.numero_visible(tipo, asunto)
        asunto_valido = numero_sofia is not None or (
            isinstance(asunto, str) and asunto.startswith("SOFIA_" + tipo.upper() + "_")
        )
        from services.sofia.solicitudes_multiples import clave_secundaria
        clave_caso = decision.get("clave_caso", call_id)
        if clave_caso not in (call_id, clave_secundaria(call_id, tipo)):
            return {"estado": "bloqueado", "motivo": "clave_caso_invalida"}
        if (str(caso.get("id")) != caso_id or caso.get("ID_de_llamada_Retell") != clave_caso
                or not asunto_valido
                or not isinstance(descripcion, str) or call_id not in descripcion):
            return {"estado": "bloqueado", "motivo": "caso_inconsistente"}
        if prueba:
            if caso.get("Registro_de_prueba_Sof_a") is not True or not descripcion.startswith("[PRUEBA SOFIA]"):
                return {"estado": "bloqueado", "motivo": "marca_prueba_invalida"}
        elif caso.get("Registro_de_prueba_Sof_a") is True or descripcion.startswith("[PRUEBA SOFIA]"):
            return {"estado": "bloqueado", "motivo": "caso_prueba_en_modo_real"}

        numero = str(caso.get("Case_Number") or "")
        numero = numero if numero and not (numero.isdecimal() and len(numero) > 12) else "S-" + caso_id[-8:]
        if numero_sofia is not None:
            numero = str(numero_sofia)
        asunto_mail = asunto if numero_sofia is not None else "Nuevo Caso de " + tipo + " #" + numero
        url_caso = f"https://crm.zoho.com/crm/{ORG_UI}/tab/Cases/{caso_id}"
        contenido = (
            "<p>Se creó un nuevo Caso de Sofía para gestión.</p>"
            "<p><b>Tipo:</b> " + escape(tipo.title()) + "<br>"
            "<b>Referencia:</b> " + escape(numero) + "<br>"
            '<b>Zoho CRM:</b> <a href="' + escape(url_caso, quote=True) + '">Abrir Caso</a><br>'
            '<b>Llamada Retell:</b> <a href="' + escape(retell, quote=True) + '">Abrir llamada</a></p>'
            "<p><b>Solicitud recibida:</b></p>"
            '<pre style="font-family:Arial,sans-serif;white-space:pre-wrap">' + escape(descripcion[:15000]) + "</pre>"
            "<p>Mensaje automático del sistema Sofía — SELEC.</p>"
        )
        from services.sofia import formato_final
        if formato_final.activo():
            contenido = formato_final.correo_caso(
                descripcion, url_caso, retell
            )

        payload = {"data": [{"from": {"email": from_email, "user_name": "Sofía - SELEC"},
                   "to": destinos[:1],
                   **({"cc": destinos[1:]} if not prueba else {}),
                   "subject": ("[PRUEBA SOFIA] " if prueba else "[SOFIA] ") + asunto_mail,
                   "content": contenido, "mail_format": "html"}]}
        from services.sofia.audio_correo import adjuntar_audio
        adjuntar_audio(payload, call_id, token)
        enviar = http_post if http_post is not None else requests.post
        envio = enviar(BASE + "/Cases/" + caso_id + "/actions/send_mail",
            headers={**h, "Content-Type": "application/json"}, json=payload,
            timeout=20, allow_redirects=False)
        if envio.status_code not in (200, 201, 202):
            return {"estado": "resultado_incierto", "motivo": "envio_no_confirmado"}
        body = envio.json()
        datos = body.get("data") if isinstance(body, dict) else None
        if isinstance(datos, list) and len(datos) == 1 and isinstance(datos[0], dict) and datos[0].get("code") == "SUCCESS" and datos[0].get("status") == "success":
            return {"estado": "enviado"}
        return {"estado": "resultado_incierto", "motivo": "envio_no_confirmado"}
    except Exception:
        return {"estado": "resultado_incierto", "motivo": "error_envio"}

"""Piloto comercial independiente. Sin BD nueva y sin efectos por defecto.

Una sola conversación/chat, plan explícito e inmutable durante el piloto.
No se invoca desde el flujo telefónico. Las altas y correos son opt-in.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from threading import Lock
from html import escape

import requests

from services.retell_chat_client import RetellChatClient
from services.sofia_whatsapp_analysis import AGENTE
from services import sofia_whatsapp_numeracion as numeracion
from services.sofia_whatsapp_crm import preparar_borradores_crm
from services.sofia.crm_produccion import obtener_conexion_produccion
from services.sofia.escritura_clientes_produccion import resolver_clientes_cotizacion_comercial
from services.sofia.metadatos_comerciales import diagnosticar_campos_comerciales, _unico
from services.sofia.casos_comerciales import _responsable_caso
from services.sofia.registro_negocios_comerciales import _configuracion
from services.sofia.destinatarios_comerciales import destinatarios_reales, EMAIL
from services.sofia.sincronizacion_creator_produccion import sincronizar_licitacion_sofia, _enlace_creator
from services.sofia.formato_final import LUIS_ID
from services.retell_validadores import validar_rut_chileno

BASE = "https://www.zohoapis.com/crm/v8"
KEYS = {"Deals": "Retell_Call_ID", "Cases": "ID_de_llamada_Retell"}
FIELDS = {
    "Deals": "id,Retell_Call_ID,Type,Lead_Source,Description,Deal_Name,Account_Name,Contact_Name,Owner,Asignado_a,Registro_de_prueba_Sof_a",
    "Cases": "id,ID_de_llamada_Retell,Case_Origin,Subject,Description,Owner,Registro_de_prueba_Sof_a",
}
_LOCK = Lock()
_INTENTOS = set()  # Solo memoria; tras reinicio se exige revisión humana antes de otra alta.


def activo(s):
    return os.getenv(s, "").strip().lower() == "true"


def estado(motivo, valor="bloqueado"):
    return {"estado": valor, "motivo": motivo}


def ident(v):
    return isinstance(v, str) and v.isascii() and v.isdecimal()


def _headers(token):
    return {"Authorization": "Zoho-oauthtoken " + token}


def _get(conn, token, path, params):
    return conn["http_get"](BASE + path, headers=_headers(token),
                            params=params, timeout=20, allow_redirects=False)


def _registro(conn, token, modulo, rid):
    campos = FIELDS[modulo]
    if numeracion.activo():
        ref = numeracion.campo_referencia(modulo)
        if not ref:
            return None
        campos = ",".join(dict.fromkeys(campos.split(",") + [ref]))
    r = _get(conn, token, "/" + modulo + "/" + rid, {"fields": campos})
    if r.status_code != 200:
        return None
    filas = r.json().get("data")
    if not isinstance(filas, list) or len(filas) != 1:
        return None
    fila = filas[0]
    return fila if isinstance(fila, dict) and fila.get("id") == rid else None


def _buscar(conn, token, modulo, clave):
    r = _get(conn, token, "/" + modulo + "/search", {
        "criteria": "(" + KEYS[modulo] + ":equals:" + clave + ")",
        "fields": FIELDS[modulo], "per_page": 2,
    })
    if r.status_code == 204:
        return {"estado": "ausente"}
    if r.status_code != 200:
        return estado("busqueda_no_confirmada")
    body = r.json()
    filas = body.get("data")
    if (not isinstance(filas, list) or len(filas) != 1
            or (body.get("info") or {}).get("more_records") is not False):
        return estado("busqueda_ambigua")
    f = filas[0]
    if not isinstance(f, dict) or f.get(KEYS[modulo]) != clave or not ident(f.get("id")):
        return estado("clave_no_verificada")
    return {"estado": "encontrado", "id": f["id"]}


def _preflight(conn, token, modulo, payload):
    r = _get(conn, token, "/settings/fields", {"module": modulo})
    if r.status_code != 200:
        return False
    filas = r.json().get("fields")
    if not isinstance(filas, list) or not filas:
        return False
    campos = {f["api_name"]: f for f in filas}
    if len(campos) != len(filas):
        return False
    clave = KEYS[modulo]
    if clave not in campos or not _unico(campos[clave]):
        return False
    if any(n not in campos or (campos[n].get("operation_type") or {}).get("api_create") is not True
           for n in payload):
        return False
    if any(f.get("system_mandatory") is True and
           (f.get("operation_type") or {}).get("api_create") is True and n not in payload
           for n, f in campos.items()):
        return False
    for n in (("Type", "Lead_Source", "Stage") if modulo == "Deals" else ("Status", "Case_Origin")):
        opciones = campos[n].get("pick_list_values") or []
        if not any(o.get("actual_value") == payload[n] for o in opciones):
            return False
    return True


def _post(post, token, path, payload, *, correo=False):
    r = post(BASE + path, headers={**_headers(token), "Content-Type": "application/json"},
             json={"data": [payload], **({} if correo else {"trigger": []})},
             timeout=20, allow_redirects=False)
    if r.status_code not in (200, 201, 202):
        return None
    filas = r.json().get("data")
    if (not isinstance(filas, list) or len(filas) != 1 or
            filas[0].get("code") != "SUCCESS" or filas[0].get("status") != "success"):
        return None
    return filas[0]


def _verificar(fila, item, esperado=None, *, conn=None, token=None):
    modulo = item["modulo"]
    if not fila or fila.get(KEYS[modulo]) != item["clave_solicitud"]:
        return False
    if fila.get("Registro_de_prueba_Sof_a") is not item["prueba"]:
        return False
    if modulo == "Deals":
        if fila.get("Type") != "Whatsapp" or fila.get("Lead_Source") != "Chat Whatsapp":
            return False
        if any(not ident((fila.get(n) or {}).get("id")) for n in ("Account_Name", "Contact_Name")):
            return False
    elif fila.get("Case_Origin") != "WhatsApp":
        return False
    elif not numeracion.activo() and fila.get("Subject") != item["campos"]["Subject"]:
        return False
    if numeracion.activo():
        if not conn or not numeracion.verificar(item["tipo"], fila, conn, token):
            return False
        titulo = "Deal_Name" if modulo == "Deals" else "Subject"
        if esperado and (fila.get(titulo) != esperado.get(titulo) or
                str(fila.get(numeracion.campo_referencia(modulo))) != str(esperado.get(numeracion.campo_referencia(modulo)))):
            return False
    if esperado:
        for n in ("Owner", "Asignado_a", "Account_Name", "Contact_Name"):
            if n in esperado and (fila.get(n) or {}).get("id") != esperado[n]["id"]:
                return False
    return True


def _destinos(item):
    if item["prueba"]:
        return [{"email": "ederth@selec.cl", "user_name": "Prueba Sofia"}]
    if not activo("SOFIA_WHATSAPP_REAL_MAIL_APPROVED"):
        return None
    return destinatarios_reales(item["tipo"])


def _correo(item, fila, token, post, creator):
    if not activo("SOFIA_WHATSAPP_MAIL_ENABLED") or not activo("SOFIA_WHATSAPP_MAIL_APPROVED"):
        return {"estado": "desactivado"}
    destinos = _destinos(item)
    remitente = os.getenv("SOFIA_WHATSAPP_MAIL_FROM", "").strip()
    if not destinos or not EMAIL.fullmatch(remitente):
        return estado("correo_configuracion_incompleta")
    modulo, rid = item["modulo"], fila["id"]
    enlace = "https://crm.zoho.com/crm/org706345205/tab/" + modulo + "/" + rid
    detalle = ("<p>Solicitud de Sofia por WhatsApp.</p><p>Chat ID: " +
               escape(item["chat_id"]) + '</p><p><a href="' + enlace + '">Abrir CRM</a></p>')
    if creator and ident(creator.get("creator_id")) and creator.get("estado") == "sincronizado":
        detalle += '<p><a href="' + escape(_enlace_creator(creator["creator_id"]), quote=True) + '">Abrir Creator</a></p>'
    detalle += "<pre>" + escape(str(fila.get("Description") or "")[:15000]) + "</pre>"
    payload = {"from": {"email": remitente, "user_name": "Sofia - SELEC"},
               "to": destinos[:1], "subject": ("[PRUEBA] " if item["prueba"] else "") +
               "[SOFIA WHATSAPP] " + (fila.get("Deal_Name" if modulo == "Deals" else "Subject")
                   if numeracion.activo() else item["tipo"]), "content": detalle, "mail_format": "html"}
    if not item["prueba"] and destinos[1:]:
        payload["cc"] = destinos[1:]
    try:
        r = _post(post, token, "/" + modulo + "/" + rid + "/actions/send_mail", payload, correo=True)
        return {"estado": "enviado"} if r else estado("envio_no_confirmado", "resultado_incierto")
    except Exception:
        return estado("envio_no_confirmado", "resultado_incierto")


def _creator(item, rid, token, conn, *, recuperar):
    if item["modulo"] != "Deals":
        return None
    if not activo("SOFIA_WHATSAPP_CREATOR_ENABLED") or not activo("SOFIA_WHATSAPP_CREATOR_APPROVED"):
        return {"estado": "desactivado"}
    if item["prueba"]:
        return {"estado": "omitido_prueba"}
    if not all(os.getenv(n, "").strip() for n in (
        "SOFIA_WHATSAPP_CREATOR_PORTAL", "SOFIA_WHATSAPP_CREATOR_FUENTE",
    )):
        return estado("opciones_creator_sin_confirmar")
    return sincronizar_licitacion_sofia(
        deal_id=rid, call_id=item["clave_solicitud"], borrador=item["borrador"],
        crm_token=token, conexion=conn, canal="whatsapp", solo_recuperar=recuperar,
    )


def _procesar_item(item, conn, token, post, *, crear):
    modulo, clave = item["modulo"], item["clave_solicitud"]
    if not re.fullmatch(r"wa_[0-9a-f]{64}", clave):
        return estado("clave_invalida")
    # Una cotización completa e incompleta comparten clave. Revisar ambos módulos.
    encontrados = {}
    for m in KEYS:
        b = _buscar(conn, token, m, clave)
        if b["estado"] == "encontrado":
            encontrados[m] = b["id"]
        elif b["estado"] != "ausente":
            return b
    if encontrados:
        if set(encontrados) != {modulo}:
            return estado("conflicto_entre_modulos")
        rid = encontrados[modulo]
        fila = _registro(conn, token, modulo, rid)
        if not _verificar(fila, item, conn=conn, token=token):
            return estado("registro_existente_no_verificado")
        return {"estado": "ya_registrado", "id": rid,
                "creator": _creator(item, rid, token, conn, recuperar=True),
                "correo": estado("no_reenviar_existente", "revision")}
    if not crear:
        return estado("ausente_sin_autorizacion_de_alta", "revision")
    if clave in _INTENTOS:
        return estado("alta_ya_intentada_revision_manual", "revision")
    if not item["prueba"] and not numeracion.activo():
        return estado("numeracion_whatsapp_no_habilitada")

    def numerar(payload):
        if not numeracion.activo():
            return True
        campos = numeracion.siguiente(item["tipo"], conn, token, payload)
        if not campos:
            return False
        payload.update(campos)
        return True

    if modulo == "Deals":
        cfg = _configuracion()
        if cfg.get("estado") != "autorizado":
            return estado("configuracion_comercial_no_autorizada")
        if not validar_rut_chileno(item["borrador"]["cuenta"]["rut"]):
            return estado("rut_invalido")
        if diagnosticar_campos_comerciales(conexion=conn).get("estado") != "listo":
            return estado("metadatos_clientes_no_listos")
        patricio = os.getenv("SOFIA_PROD_COMMERCIAL_PATRICIO_ID", "").strip()
        if patricio != "4358923000098163001":
            return estado("patricio_no_verificado")
        # Verificar todos los campos antes de crear cuentas o contactos.
        payload = dict(item["campos"]["negocio"], Owner={"id": LUIS_ID},
                       Asignado_a={"id": patricio}, Account_Name={"id": "0"},
                       Contact_Name={"id": "0"}, Closing_Date=(
                           datetime.now(timezone.utc) + timedelta(days=cfg["dias"])
                       ).date().isoformat(), Fecha_hora_1=(
                           datetime.now(timezone.utc) + timedelta(hours=24)
                       ).isoformat(timespec="seconds"))
        if item["prueba"]:
            payload["Deal_Name"] = "[PRUEBA] " + payload["Deal_Name"]
        if not numerar(payload):
            return estado("numeracion_whatsapp_no_disponible")
        if not _preflight(conn, token, modulo, payload):
            return estado("metadatos_whatsapp_no_listos")

        def post_clientes(url, **kwargs):
            # En prueba nunca se crean cuentas/contactos sin marca de prueba.
            if item["prueba"]:
                raise RuntimeError("alta_de_cliente_en_prueba_no_autorizada")
            kwargs["json"] = dict(kwargs["json"], trigger=[])
            return post(url, **kwargs)

        _INTENTOS.add(clave)
        clientes = resolver_clientes_cotizacion_comercial(
            item["borrador"], autorizar=True, conexion=conn, http_post=post_clientes)
        if clientes.get("estado") != "resueltos":
            return estado("clientes_no_resueltos", clientes.get("estado", "bloqueado"))
        for n, k in (("Account_Name", "account_id"), ("Contact_Name", "contact_id")):
            if not ident(clientes.get(k)):
                return estado("vinculos_invalidos")
            payload[n] = {"id": clientes[k]}
    else:
        if not all(activo(n) for n in ("SOFIA_PROD_REAL_CASES_ENABLED", "SOFIA_PROD_REAL_CASES_WRITES_ENABLED")):
            return estado("escritura_casos_no_autorizada")
        owner = _responsable_caso(item["tipo"])
        if not ident(owner):
            return estado("responsable_no_configurado")
        payload = dict(item["campos"], Owner={"id": owner})
        if not numerar(payload):
            return estado("numeracion_whatsapp_no_disponible")
        if not _preflight(conn, token, modulo, payload):
            return estado("metadatos_whatsapp_no_listos")

    # No ejecutar workflows telefónicos; segundo control antes del POST.
    if any(_buscar(conn, token, m, clave)["estado"] != "ausente" for m in KEYS):
        return estado("cambio_concurrente")
    _INTENTOS.add(clave)
    try:
        alta = _post(post, token, "/" + modulo, payload)
        rid = (alta.get("details") or {}).get("id") if alta else None
        if not ident(rid):
            return estado("alta_no_confirmada", "resultado_incierto")
        fila = _registro(conn, token, modulo, rid)
        if not _verificar(fila, item, payload, conn=conn, token=token):
            return estado("alta_no_verificada", "resultado_incierto")
    except Exception:
        return estado("alta_no_confirmada", "resultado_incierto")
    creator = _creator(item, rid, token, conn, recuperar=False)
    if creator and creator["estado"] not in ("sincronizado", "desactivado", "omitido_prueba"):
        correo = estado("creator_pendiente_no_enviar", "revision")
    else:
        correo = _correo(item, fila, token, post, creator)
    return {"estado": "creado", "id": rid, "creator": creator, "correo": correo}


def procesar_whatsapp(*, autorizar=False, permitir_alta=False, cliente=None, conexion=None, http_post=None):
    """Read-only por defecto incluso cuando el cron está encendido.
    Crear exige aprobación separada, chat exacto, cutoff y plan congelado.
    """
    if autorizar is not True or not activo("SOFIA_WHATSAPP_CRM_ENABLED"):
        return estado("whatsapp_crm_desactivado", "desactivado")
    cid = os.getenv("SOFIA_WHATSAPP_CRM_ALLOWED_CHAT_ID", "").strip()
    conv = os.getenv("SOFIA_WHATSAPP_PILOT_CONVERSATION_ID", "").strip()
    corte = os.getenv("SOFIA_WHATSAPP_CRM_START_MS", "").strip()
    if not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", cid) or not conv or not re.fullmatch(r"[0-9]{13}", corte):
        return estado("piloto_no_configurado")
    crear = (permitir_alta is True and activo("SOFIA_WHATSAPP_CRM_WRITES_ENABLED")
             and activo("SOFIA_WHATSAPP_CRM_WRITES_APPROVED"))
    if crear and any(activo(n) for n in ("SOFIA_PROD_CRON_AUTO_ENABLED",
            "SOFIA_PROD_CRON_PILOT_ENABLED", "SOFIA_PROD_CASES_WRITES_ENABLED",
            "SOFIA_SANDBOX_CASES_WRITES_ENABLED", "SOFIA_SANDBOX_DEALS_WRITES_ENABLED",
            "SOFIA_PROD_DEALS_WRITES_ENABLED")):
        return estado("modo_antiguo_incompatible")
    if not _LOCK.acquire(blocking=False):
        return estado("ejecucion_en_curso")
    try:
        chat = (cliente or RetellChatClient()).get_chat(cid)
        if chat.get("chat_id") != cid or chat.get("agent_id") != AGENTE:
            return estado("chat_no_autorizado")
        ts = chat.get("start_timestamp")
        ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
        if type(ts) is not int or not int(corte) <= ts <= ahora:
            return estado("chat_fuera_de_ventana")
        plan = preparar_borradores_crm(chat)
        if plan.get("estado") != "simulacion":
            return estado(plan.get("motivo", "analisis_pendiente"), "revision")
        if plan["salesiq_conversation_id"] != conv:
            return estado("conversacion_no_autorizada")
        items = [i for i in plan["registros"] if i["estado"] == "preparado"]
        # El piloto es de prueba por defecto aunque el ID SalesIQ sea real.
        # No convertir un chat marcado de prueba en una solicitud comercial real.
        if os.getenv("SOFIA_WHATSAPP_CRM_TEST_ONLY", "true").strip().lower() != "false":
            for i in items:
                i["prueba"] = True
                campos = i["campos"]["negocio"] if i["modulo"] == "Deals" else i["campos"]
                campos["Registro_de_prueba_Sof_a"] = True
                if not campos["Description"].startswith("[PRUEBA"):
                    campos["Description"] = "[PRUEBA SOFIA WHATSAPP]\n" + campos["Description"]
        # Congelar categorías (incluida completa/incompleta) antes de cualquier alta.
        tipos = ",".join(sorted(i["tipo"] for i in items))
        if not tipos or tipos != os.getenv("SOFIA_WHATSAPP_CRM_APPROVED_PLAN", "").strip():
            return estado("plan_no_aprobado", "revision")
        if any(not i["prueba"] for i in items) and crear and not activo("SOFIA_WHATSAPP_CRM_REAL_APPROVED"):
            return estado("produccion_real_no_aprobada")
        conn = conexion or obtener_conexion_produccion()
        if conn.get("base") != "https://www.zohoapis.com":
            return estado("conexion_invalida")
        token = conn["obtener_token"]()
        if not isinstance(token, str) or not token:
            return estado("token_no_disponible")
        conn = dict(conn, obtener_token=lambda: token)
        resultados = []
        for item in items:
            r = _procesar_item(item, conn, token, http_post or requests.post, crear=crear)
            resultados.append({"tipo": item["tipo"], **r})
            if r["estado"] == "resultado_incierto" or any(
                isinstance(r.get(k), dict) and r[k].get("estado") == "resultado_incierto"
                for k in ("creator", "correo")
            ):
                break
        return {"estado": "procesado", "resultados": resultados,
                "revisiones": len(plan["registros"]) - len(items)}
    except Exception:
        return estado("operacion_no_confirmada", "resultado_incierto")
    finally:
        _LOCK.release()

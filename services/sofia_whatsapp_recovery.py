"""Recuperación programable del piloto WhatsApp. Exclusivamente lectura comercial.

No termina chats ni autoriza altas/reenvíos. Retell conserva la identidad;
no hace falta una base de datos ni un cursor local persistente.
"""
import os
import re
from datetime import datetime, timezone
from threading import Lock

from services.retell_chat_client import RetellChatClient
from services.sofia_whatsapp_analysis import AGENTE
from services.sofia_whatsapp_identity import validar_conversation_id, corresponde_conversacion
from services.sofia_whatsapp_sessions import RetellChatSearch, WhatsAppSessionManager
from services.sofia_whatsapp_crm import preparar_borradores_crm
from services.sofia_whatsapp_produccion import procesar_whatsapp

_LOCK = Lock()


def recuperar_whatsapp(*, autorizar=False, cliente=None, buscar=None, verificar=None):
    def resultado(estado, motivo, **extra):
        return {"estado": estado, "motivo": motivo, "modo": "solo_lectura", **extra}

    if autorizar is not True or os.getenv("SOFIA_WHATSAPP_RECOVERY_ENABLED", "").strip().lower() != "true":
        return resultado("desactivado", "recuperacion_desactivada")

    conv = os.getenv("SOFIA_WHATSAPP_PILOT_CONVERSATION_ID", "")
    corte = os.getenv("SOFIA_WHATSAPP_CRM_START_MS", "").strip()
    fijado = os.getenv("SOFIA_WHATSAPP_CRM_ALLOWED_CHAT_ID", "").strip()
    try:
        conv = validar_conversation_id(conv)
    except ValueError:
        return resultado("bloqueado", "piloto_no_configurado")
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    if (not re.fullmatch(r"[0-9]{13}", corte) or int(corte) > ahora
            or (fijado and not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", fijado))):
        return resultado("bloqueado", "piloto_no_configurado")

    if not _LOCK.acquire(blocking=False):
        return resultado("pendiente", "ejecucion_en_curso")
    try:
        client = cliente if cliente is not None else RetellChatClient()
        manager = WhatsAppSessionManager(
            client, AGENTE, buscar if buscar is not None else RetellChatSearch(client, AGENTE))
        listado = manager.recuperar(conv)
        if listado is None:
            return resultado("pendiente", "chat_no_encontrado")
        cid = listado["chat_id"]
        if not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", cid) or (fijado and cid != fijado):
            return resultado("bloqueado", "chat_no_autorizado")
        chat = client.get_chat(cid)
        if not corresponde_conversacion(chat, conv, AGENTE) or chat.get("chat_id") != cid:
            return resultado("bloqueado", "identidad_no_verificada")
        ts = chat.get("start_timestamp")
        if type(ts) is not int or not int(corte) <= ts <= ahora:
            return resultado("bloqueado", "chat_fuera_de_ventana")
        if chat.get("chat_status") == "ongoing":
            return resultado("pendiente", "chat_en_curso", chat_id=cid)
        if chat.get("chat_status") != "ended":
            return resultado("revision", "estado_chat_no_procesable", chat_id=cid)

        plan = preparar_borradores_crm(chat)
        if plan.get("estado") != "simulacion":
            motivo = plan.get("motivo", "analisis_no_disponible")
            if motivo == "analisis_pendiente" or motivo == "clasificacion_incompleta":
                return resultado("pendiente", motivo, chat_id=cid)
            return resultado(plan.get("estado", "revision"), motivo, chat_id=cid)
        preparados = [i for i in plan["registros"] if i["estado"] == "preparado"]
        tipos = ",".join(sorted(i["tipo"] for i in preparados))
        detalle = {"chat_id": cid, "plan_propuesto": tipos,
                   "preparados": len(preparados), "revisiones": len(plan["registros"]) - len(preparados)}
        if not tipos:
            return resultado("revision", "sin_registros_preparados", **detalle)
        # No fijar ni aprobar automáticamente un chat descubierto.
        if not fijado or tipos != os.getenv("SOFIA_WHATSAPP_CRM_APPROVED_PLAN", "").strip():
            return resultado("revision", "requiere_aprobacion_chat_y_plan", **detalle)

        # La ruta programada JAMÁS concede altas, incluso si están activados
        # los interruptores comerciales. El escritor solo recupera existentes.
        comprobar = verificar if verificar is not None else procesar_whatsapp
        crm = comprobar(autorizar=True, permitir_alta=False, cliente=client)
        if crm.get("estado") != "procesado":
            return resultado(crm.get("estado", "revision"), crm.get("motivo", "crm_no_confirmado"), **detalle)
        # No exponer textos, contactos, tokens ni cuerpos de respuestas.
        estados = [{"tipo": i["tipo"], "estado": i["estado"],
                    **({"motivo": i["motivo"]} if "motivo" in i else {}),
                    **{k: v.get("estado") for k in ("creator", "correo")
                       if isinstance((v := i.get(k)), dict)}}
                   for i in crm["resultados"]]
        return resultado("procesado", "verificacion_comercial", resultados=estados, **detalle)
    except Exception:
        return resultado("bloqueado", "recuperacion_no_confirmada")
    finally:
        _LOCK.release()

"""Prepara datos CRM de WhatsApp. No realiza conexiones ni escrituras."""
from copy import deepcopy
from services.sofia_whatsapp_analysis import clasificar_chat
from services.sofia.cotizaciones_sandbox import preparar_registros_cotizacion_sandbox

RESPONSABLES = {
    "cotizacion": "PATRICIO",
    "cotizacion_incompleta": "PATRICIO",
    "postventa": "DEIVYS",
    "consulta": "LUIS",
}


def preparar_borradores_crm(chat):
    resultado = clasificar_chat(chat)
    if resultado.get("estado") != "simulacion":
        return dict(resultado, registros=[], escrituras=0)
    registros = []
    for s in resultado["solicitudes"]:
        tipo = s["tipo"]
        clave = s["clave_solicitud"]
        cid = s["chat_id"]
        item = {
            "tipo": tipo, "clave_solicitud": clave,
            "chat_id": cid, "canal": "WhatsApp",
            "responsable": RESPONSABLES[tipo],
            "prueba": resultado["prueba"],
        }
        if s["estado"] == "cotizacion_validada":
            c = s["cotizacion"]
            b = {
                "estado": "borrador_preparado", "canal": "WhatsApp",
                "chat_id": cid, "clave_solicitud": clave,
                "start_timestamp": resultado["start_timestamp"],
                "cuenta": {"empresa": c["empresa"], "rut": c["rut"]},
                "contacto": {"nombre": c["contacto"], "correo": c["correo"],
                             "telefono": c["telefono"]},
                "negocio": {"etapa": "Pendiente por cotizar",
                            "tipo": "Whatsapp", "origen": "Chat Whatsapp",
                            "direccion_entrega": c["direccion_entrega"]},
                "productos": deepcopy(c["productos"]),
                "cantidad_productos": len(c["productos"]),
            }
            pre = preparar_registros_cotizacion_sandbox(b)
            if pre.get("estado") != "registros_preparados":
                registros.append(dict(item, estado="revision", motivo=pre.get("motivo")))
                continue
            pre["negocio"]["Registro_de_prueba_Sof_a"] = resultado["prueba"]
            registros.append(dict(item, estado="preparado", modulo="Deals",
                                  borrador=b, campos=pre))
        elif s["estado"] == "seguimiento_propuesto":
            etiquetas = {
                "postventa": "Postventa WhatsApp",
                "consulta": "Consulta general WhatsApp",
                "cotizacion_incompleta": "Cotizacion incompleta WhatsApp",
            }
            datos = s.get("contacto", {})
            lineas = [
                "Solicitud atendida por Sofia mediante WhatsApp.",
                "Chat ID: " + cid,
                "Tipo de solicitud: " + tipo,
            ]
            if s.get("faltantes"):
                lineas.append("Datos pendientes: " + ", ".join(s["faltantes"]))
            if s.get("resumen"):
                lineas.append("Resumen del chat: " + s["resumen"])
            for campo, valor in datos.items():
                lineas.append(campo + ": " + valor[:3000])
            if resultado["prueba"]:
                lineas.insert(0, "[PRUEBA SOFIA WHATSAPP]")
            campos = {
                "Subject": etiquetas[tipo] + " - " + clave[-12:],
                "Status": "New",
                "Case_Origin": "WhatsApp",
                "ID_de_llamada_Retell": clave,
                "Description": "\n".join(lineas),
                "Registro_de_prueba_Sof_a": resultado["prueba"],
            }
            registros.append(dict(item, estado="preparado", modulo="Cases", campos=campos))
        else:
            registros.append(dict(item, estado="revision"))
    return {
        "estado": "simulacion", "chat_id": resultado["chat_id"],
        "salesiq_conversation_id": resultado["salesiq_conversation_id"],
        "registros": registros, "escrituras": 0,
    }

"""Casos de seguimiento para cotizaciones interrumpidas.

No modifica ni crea Negocios; solo prepara datos confirmados por Retell.
La escritura sigue bajo los controles del cron de Casos comerciales.
"""
import hashlib
import re

from services.retell_validadores import validar_email_retell, validar_telefono_retell

CALL_ID = re.compile(r"call_[A-Za-z0-9_-]{1,123}\Z")


def _dato(datos, campo, limite=200):
    valor = datos.get(campo)
    if not isinstance(valor, str):
        return None
    valor = " ".join(valor.split())
    return valor if valor and len(valor) <= limite else None


def clasificar_cotizacion_interrumpida(llamada, agente, faltantes):
    """Cotizaciones incompletas finalizadas por cliente o agente.

    Nunca deduce el tipo desde un transcript ni inventa un dato obligatorio.
    """
    revision = {"estado": "revision"}
    if (not isinstance(llamada, dict) or llamada.get("agent_id") != agente
            or llamada.get("call_type") != "phone_call"
            or llamada.get("call_status") != "ended"
            or llamada.get("disconnection_reason") not in ("user_hangup", "agent_hangup")):
        return revision
    call_id = llamada.get("call_id")
    fecha = llamada.get("start_timestamp")
    if (not isinstance(call_id, str) or CALL_ID.fullmatch(call_id) is None
            or type(fecha) is not int or not isinstance(faltantes, list)
            or not faltantes or len(faltantes) > 25):
        return revision
    analisis = llamada.get("call_analysis")
    datos = analisis.get("custom_analysis_data") if isinstance(analisis, dict) else None
    if not isinstance(datos, dict):
        return revision
    tipo = _dato(datos, "tipo_solicitud", 30)
    if not tipo or tipo.lower() != "cotizacion":
        return revision
    telefono = _dato(datos, "telefono_cliente")
    correo = _dato(datos, "email_cliente")
    telefono = telefono if validar_telefono_retell(telefono) else None
    telefono_desde_llamada = False
    if not telefono and llamada.get("direction") == "inbound":
        entrante = llamada.get("from_number")
        if validar_telefono_retell(entrante):
            telefono = entrante.strip()
            telefono_desde_llamada = True
    correo = correo if validar_email_retell(correo) else None
    contacto = {
        "telefono_cliente": telefono,
        "email_cliente": correo,
        "nombre_cliente": _dato(datos, "nombre_cliente"),
        "empresa": _dato(datos, "empresa"),
        "rut_cliente": _dato(datos, "rut_cliente"),
        "direccion_entrega": _dato(datos, "direccion_entrega", 500),
        "productos_solicitados": _dato(datos, "productos_solicitados", 3000),
    }
    resumen = analisis.get("call_summary")
    if not isinstance(resumen, str) or not resumen.strip():
        resumen = (
            "El cliente corto antes de completar la cotizacion."
            if llamada["disconnection_reason"] == "user_hangup"
            else "La llamada termino con datos pendientes para cotizar."
        )
    else:
        resumen = resumen.strip()[:4000]
    from services.sofia.datos_relevantes import tiene_dato_relevante
    if not tiene_dato_relevante(contacto, "cotizacion_incompleta"):
        return revision
    return {
        "estado": "candidata_caso",
        "tipo": "cotizacion_incompleta",
        "tipo_solicitud": "cotizacion_incompleta",
        "call_id": call_id,
        "start_timestamp": fecha,
        "tipo_interlocutor": "cliente",
        "resultado_atencion": "incompleto",
        "finalizacion_anticipada": llamada["disconnection_reason"] == "user_hangup",
        "resumen": resumen,
        "contacto": contacto,
        **({"telefono_desde_llamada": True} if telefono_desde_llamada else {}),
        "faltantes": [str(f)[:100] for f in faltantes if isinstance(f, str) and f.strip()][:25],
    }


def preparar_borrador_caso_cotizacion_interrumpida(clasificacion):
    """Convierte la clasificación en un Caso de seguimiento, nunca en un Negocio."""
    if (not isinstance(clasificacion, dict)
            or clasificacion.get("estado") != "candidata_caso"
            or clasificacion.get("tipo_solicitud") != "cotizacion_incompleta"
            or clasificacion.get("tipo") != "cotizacion_incompleta"
            or type(clasificacion.get("finalizacion_anticipada")) is not bool):
        raise ValueError("clasificacion_invalida")
    from services.sofia.datos_relevantes import tiene_dato_relevante
    call_id = clasificacion.get("call_id")
    contacto = clasificacion.get("contacto")
    faltantes = clasificacion.get("faltantes")
    if (not isinstance(call_id, str) or CALL_ID.fullmatch(call_id) is None
            or not isinstance(contacto, dict)
            or not isinstance(faltantes, list) or not faltantes
            or not tiene_dato_relevante(contacto, "cotizacion_incompleta")):
        raise ValueError("datos_insuficientes")
    huella = hashlib.sha256(call_id.encode("utf-8")).hexdigest()[:24].upper()
    asunto = "SOFIA_COTIZACION_INCOMPLETA_" + huella
    partes = [
        "SOLICITUD DE COTIZACION INCOMPLETA - REQUIERE SEGUIMIENTO.",
        ("El cliente corto antes de completar la solicitud. NO es una cotizacion valida."
         if clasificacion["finalizacion_anticipada"]
         else "La llamada termino con datos pendientes. NO es una cotizacion valida."),
        "Call ID: " + call_id,
        "Datos pendientes: " + ", ".join(str(x)[:100] for x in faltantes),
    ]
    for etiqueta, clave in (
        ("Nombre", "nombre_cliente"), ("Empresa", "empresa"),
        ("RUT declarado (sin asumir validez)", "rut_cliente"),
        ("Telefono", "telefono_cliente"), ("Correo", "email_cliente"),
        ("Direccion de entrega", "direccion_entrega"),
        ("Productos declarados (sin validar)", "productos_solicitados"),
    ):
        dato = contacto.get(clave)
        if isinstance(dato, str) and dato.strip():
            if clave == "telefono_cliente" and clasificacion.get("telefono_desde_llamada"):
                etiqueta = "Telefono entrante (sin confirmar)"
            partes.append(etiqueta + ": " + dato.strip()[:3000])
    resumen = clasificacion.get("resumen")
    if isinstance(resumen, str) and resumen.strip():
        partes.append("Resumen: " + resumen.strip()[:4000])
    partes.append("Registrar seguimiento comercial para completar la solicitud.")
    return {
        "modulo": "Cases", "call_id": call_id,
        "tipo_solicitud": "cotizacion_incompleta", "asunto_control": asunto,
        "campos_propuestos": {
            "Subject": asunto, "Status": "New", "Case_Origin": "Phone",
            "ID_de_llamada_Retell": call_id,
            "Description": "\n".join(partes),
        },
        "escritura_realizada": False,
    }

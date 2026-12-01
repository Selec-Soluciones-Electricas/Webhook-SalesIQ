"""Proyecta una llamada por solicitud sin alterar el objeto original de Retell."""
import hashlib
import os

TIPOS = ("cotizacion", "postventa", "consulta")
TIPOS_CASO = ("postventa", "consulta", "cotizacion_incompleta")


def activa():
    return os.getenv("SOFIA_PROD_MULTI_REQUEST_ENABLED", "false").strip().lower() == "true"


def separar(llamada):
    if not activa() or not isinstance(llamada, dict):
        return [llamada]
    analisis = llamada.get("call_analysis")
    datos = analisis.get("custom_analysis_data") if isinstance(analisis, dict) else None
    if not isinstance(datos, dict):
        return [llamada]
    indicadores = {t: datos.get("solicita_" + t) for t in TIPOS}
    # Solo usar la clasificación nueva cuando los tres indicadores son booleanos.
    # Las llamadas antiguas y análisis parciales conservan el flujo anterior.
    if not all(type(v) is bool for v in indicadores.values()):
        return [llamada]
    tipos = [t for t in TIPOS if indicadores[t]]
    if len(tipos) == 1 and datos.get("tipo_solicitud") == tipos[0]:
        return [llamada]
    salida = []
    for tipo in tipos:
        copia = dict(datos, tipo_solicitud=tipo)
        if len(tipos) > 1:
            if tipo != "cotizacion":
                copia.pop("productos_solicitados", None)
                copia.pop("direccion_entrega", None)
            if tipo == "consulta" and "postventa" in tipos:
                for k in ("descripcion_problema", "numero_factura", "numero_oc", "orden_compra"):
                    copia.pop(k, None)
            if tipo == "postventa" and "consulta" in tipos:
                copia.pop("motivo_contacto", None)
        salida.append(dict(llamada, call_analysis=dict(analisis, custom_analysis_data=copia)))
    return salida


def clave_secundaria(call_id, tipo):
    """Clave CRM para un segundo Caso; nunca se utiliza como ID de Retell."""
    if tipo not in TIPOS_CASO:
        raise ValueError("tipo_caso_invalido")
    return "call_sofia_multi_" + hashlib.sha256((call_id + "|" + tipo).encode()).hexdigest()[:32]


def tipo_asunto(asunto):
    from services.sofia.numeracion_nombres import numero_visible
    if not isinstance(asunto, str):
        return None
    for tipo in TIPOS_CASO:
        if asunto.startswith("SOFIA_" + tipo.upper() + "_") or numero_visible(tipo, asunto) is not None:
            return tipo
    return None

"""Lectura segura de encuesta en Retell. No realiza escrituras.

La encuesta es requerida en el prompt, pero un usuario puede colgar antes de
responder. La ausencia de respuesta nunca impide registrar un Caso con contacto.
"""


def _texto(datos, nombres, maximo=350):
    for nombre in nombres:
        valor = datos.get(nombre)
        if isinstance(valor, str):
            valor = " ".join(valor.split())
            if 0 < len(valor) <= maximo:
                return valor
    return None


def extraer_encuesta_llamada(llamada):
    if not isinstance(llamada, dict):
        return {"estado": "sin_respuesta"}
    analisis = llamada.get("call_analysis")
    datos = analisis.get("custom_analysis_data") if isinstance(analisis, dict) else None
    if not isinstance(datos, dict):
        return {"estado": "sin_respuesta"}

    raw = next((datos.get(n) for n in (
        "calificacion_atencion", "nota_atencion", "encuesta_calificacion"
    ) if datos.get(n) is not None), None)
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, int) and 1 <= raw <= 10:
        nota = raw
    elif isinstance(raw, float) and raw.is_integer() and 1 <= raw <= 10:
        nota = int(raw)
    elif isinstance(raw, str) and raw.strip().isdecimal() and 1 <= int(raw.strip()) <= 10:
        nota = int(raw.strip())
    else:
        return {"estado": "sin_respuesta"}

    motivo = _texto(datos, ("motivo_nota_baja", "encuesta_motivo_baja")) if nota < 7 else None
    comentario = _texto(datos, ("comentario_atencion", "encuesta_comentario"))
    retorno = {"estado": "respondida", "calificacion": nota}
    if nota < 7:
        retorno["motivo_nota_baja"] = motivo
        if not motivo:
            retorno["estado"] = "motivo_pendiente"
    if comentario:
        retorno["comentario"] = comentario
    return retorno


def descripcion_encuesta(encuesta):
    if not isinstance(encuesta, dict) or encuesta.get("estado") == "sin_respuesta":
        return "Encuesta de atención: sin respuesta (puede haberse interrumpido la llamada)."
    nota = encuesta.get("calificacion")
    if type(nota) is not int or not 1 <= nota <= 10:
        return "Encuesta de atención: datos no confirmados."
    lineas = [f"Encuesta de atención: {nota}/10"]
    if nota < 7:
        lineas.append("Motivo de nota baja: " + str(encuesta.get("motivo_nota_baja") or "No informado"))
    if encuesta.get("comentario"):
        lineas.append("Comentario: " + str(encuesta["comentario"]))
    return "\n".join(lineas)

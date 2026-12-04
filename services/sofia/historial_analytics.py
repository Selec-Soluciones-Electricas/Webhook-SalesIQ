"""Extraccion de metricas de Sofia para Zoho Analytics."""

import os
import requests

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from services.sofia.encuesta_llamada import extraer_encuesta_llamada


def recuperar_historial(limite=1000):

    agente = os.environ["RETELL_SOFIA_AGENT_ID"]
    api_key = os.environ["RETELL_API_KEY"]

    llamadas = {}
    ids_revisados = set()
    skip = 0
    total_esperado = None

    for pagina in range(100):

        respuesta = requests.post(
            "https://api.retellai.com/v3/list-calls",
            headers={
                "Authorization": "Bearer " + api_key
            },
            json={
                "limit": limite,
                "sort_order": "descending",
                "skip": skip,
                "include_total": True
            },
            timeout=40,
            allow_redirects=False
        )

        respuesta.raise_for_status()
        datos = respuesta.json()

        items = datos.get("items")
        total = datos.get("total")
        hay_mas = datos.get("has_more")

        if not isinstance(items, list):
            raise RuntimeError("Historial invalido")

        if type(total) is not int or type(hay_mas) is not bool:
            raise RuntimeError("Paginacion invalida")

        if total_esperado is None:
            total_esperado = total

        if total != total_esperado:
            raise RuntimeError("Historial cambio durante la consulta")

        for llamada in items:

            ident = llamada.get("call_id")

            if not isinstance(ident, str) or not ident.strip():
                raise RuntimeError("Call ID invalido")

            if ident in ids_revisados:
                raise RuntimeError("Call ID repetido")

            ids_revisados.add(ident)

            if llamada.get("agent_id") == agente:
                llamadas[ident] = llamada

        skip += len(items)

        if hay_mas is False:

            if len(ids_revisados) != total_esperado:
                raise RuntimeError("Historial incompleto")

            return list(llamadas.values())

        if not items or skip >= total_esperado:
            raise RuntimeError("Paginacion inconsistente")

    raise RuntimeError("Limite de paginacion alcanzado")


def preparar_fila(llamada):

    fecha = datetime.fromtimestamp(
        llamada["start_timestamp"] / 1000,
        tz=timezone.utc
    ).astimezone(ZoneInfo("America/Santiago"))

    telefonica = llamada.get("call_type") == "phone_call"
    direccion = llamada.get("direction") or ""
    estado = llamada.get("call_status") or ""
    motivo = llamada.get("disconnection_reason") or ""

    telefono = ""

    if telefonica:
        if direccion == "inbound":
            telefono = llamada.get("from_number") or ""
        elif direccion == "outbound":
            telefono = llamada.get("to_number") or ""

    error = (
        estado == "error"
        or motivo.startswith("error_")
        or motivo in (
            "credit_exhausted",
            "telephony_provider_permission_denied"
        )
    )

    duracion = llamada.get("duration_ms")

    segundos = (
        duracion / 1000
        if duracion is not None
        else None
    )

    costo = (llamada.get("call_cost") or {}).get(
        "combined_cost"
    )

    costo_usd = (
        Decimal(str(costo)) / Decimal("100")
        if costo is not None
        else ""
    )

    encuesta = extraer_encuesta_llamada(llamada)
    nota = encuesta.get("calificacion")

    exitosa = (llamada.get("call_analysis") or {}).get(
        "call_successful"
    )

    resultado = (
        "Exitosa" if exitosa is True
        else "No exitosa" if exitosa is False
        else "Sin analisis"
    )

    return {
        "Call_ID": llamada["call_id"],
        "Fecha": fecha.strftime("%Y-%m-%d"),
        "Hora": fecha.strftime("%H:%M:%S"),
        "Tipo_interaccion": "Telefonica" if telefonica else "Web",
        "Telefono": telefono,
        "Direccion": direccion,
        "Version_agente": llamada.get("agent_version"),
        "Estado_llamada": estado,
        "Motivo_desconexion": motivo,
        "Error_tecnico": int(error),
        "Duracion_segundos": segundos if segundos is not None else "",
        "Duracion_minutos": round(segundos / 60, 6) if segundos is not None else "",
        "Costo_USD": costo_usd,
        "Nota": nota if nota is not None else "",
        "Encuesta_Respondida": int(nota is not None),
        "Nota_Superior_7": int(nota > 7) if nota is not None else "",
        "Estado_encuesta": encuesta["estado"],
        "Motivo_nota_baja": encuesta.get("motivo_nota_baja") or "",
        "Comentario": encuesta.get("comentario") or "",
        "Resultado_Retell": resultado,
        "Cantidad": 1
    }


def obtener_filas_historial(limite=1000):

    llamadas = recuperar_historial(limite)

    return [
        preparar_fila(llamada)
        for llamada in llamadas
        if llamada.get("call_status") in (
            "ended", "error", "not_connected"
        )
    ]

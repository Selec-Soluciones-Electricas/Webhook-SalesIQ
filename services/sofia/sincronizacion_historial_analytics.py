"""Sincronizacion independiente del historial de Sofia."""

import csv
import io
import json

from decimal import Decimal

from services.sofia.sincronizacion_analytics import (
    sesion_analytics,
)

from services.sofia.historial_analytics import (
    obtener_filas_historial,
)


WORKSPACE = "2611904000000269050"
VIEW = "2611904000007093077"

URL = (
    "https://analyticsapi.zoho.com/restapi/v2"
    f"/workspaces/{WORKSPACE}/views/{VIEW}/data"
)

CAMPOS = [
    "Call_ID",
    "Fecha",
    "Hora",
    "Tipo_interaccion",
    "Telefono",
    "Direccion",
    "Version_agente",
    "Estado_llamada",
    "Motivo_desconexion",
    "Error_tecnico",
    "Duracion_segundos",
    "Duracion_minutos",
    "Costo_USD",
    "Nota",
    "Encuesta_Respondida",
    "Nota_Superior_7",
    "Estado_encuesta",
    "Motivo_nota_baja",
    "Comentario",
    "Resultado_Retell",
    "Cantidad",
]

NUMERICOS = {
    "Version_agente",
    "Error_tecnico",
    "Duracion_segundos",
    "Duracion_minutos",
    "Costo_USD",
    "Nota",
    "Encuesta_Respondida",
    "Nota_Superior_7",
    "Cantidad",
}


def exigir(condicion, mensaje):
    if not condicion:
        raise RuntimeError(mensaje)


def normalizar(campo, valor):

    if valor is None or valor == "":
        return ""

    if campo in NUMERICOS:
        numero = Decimal(str(valor))
        exigir(numero.is_finite(), "numero_invalido")
        return numero

    return str(valor)


def iguales(a, b):

    return all(
        normalizar(campo, a.get(campo))
        == normalizar(campo, b.get(campo))
        for campo in CAMPOS
    )


def indexar(filas):

    tabla = {}

    for fila in filas:

        exigir(
            set(fila) == set(CAMPOS),
            "historial_columnas_invalidas"
        )

        ident = fila.get("Call_ID")

        exigir(
            isinstance(ident, str) and bool(ident.strip()),
            "historial_call_id_invalido"
        )

        exigir(
            ident not in tabla,
            "historial_duplicado"
        )

        tabla[ident] = fila

    return tabla


def planificar_historial(tabla, filas):

    origen = indexar(filas)

    nuevas = []
    actualizaciones = []

    for ident, fila in origen.items():

        if ident not in tabla:
            nuevas.append(fila)

        elif not iguales(tabla[ident], fila):
            actualizaciones.append(fila)

    return nuevas, actualizaciones


def leer_historial_analytics(sesion):

    respuesta = sesion.get(
        URL,
        params={
            "CONFIG": json.dumps({
                "responseFormat": "csv",
                "includeHeader": True,
                "delimiter": 0,
                "quoted": 1,
            })
        },
        timeout=40,
        allow_redirects=False,
    )

    exigir(
        respuesta.status_code == 200,
        "historial_analytics_lectura_http"
    )

    lector = csv.DictReader(
        io.StringIO(
            respuesta.content.decode("utf-8-sig")
        )
    )

    exigir(
        set(lector.fieldnames or []) == set(CAMPOS),
        "historial_analytics_columnas"
    )

    filas = list(lector)

    exigir(bool(filas), "historial_analytics_vacio")

    return indexar(filas)


def importar_historial(sesion, filas):

    if not filas:
        return

    buffer = io.StringIO(newline="")

    escritor = csv.DictWriter(
        buffer,
        fieldnames=CAMPOS
    )

    escritor.writeheader()
    escritor.writerows(filas)

    config = {
        "importType": "updateadd",
        "fileType": "csv",
        "autoIdentify": True,
        "onError": "abort",
        "matchingColumns": ["Call_ID"],
        "dateFormat": "yyyy-MM-dd",
    }

    respuesta = sesion.post(
        URL,
        params={
            "CONFIG": json.dumps(config)
        },
        files={
            "FILE": (
                "Sofia_Historial_Automatico.csv",
                buffer.getvalue().encode("utf-8"),
                "text/csv",
            )
        },
        timeout=60,
        allow_redirects=False,
    )

    exigir(
        respuesta.status_code == 200,
        "historial_importacion_http"
    )

    exigir(
        respuesta.json().get("status") == "success",
        "historial_importacion_no_confirmada"
    )


def sincronizar_historial_analytics(*, escribir=False):

    with sesion_analytics() as sesion:

        tabla = leer_historial_analytics(sesion)
        filas = obtener_filas_historial()

        exigir(bool(filas), "historial_retell_vacio")

        nuevas, actualizaciones = planificar_historial(
            tabla, filas
        )

        cambios = nuevas + actualizaciones

        resumen = {
            "estado": "simulacion" if not escribir else "ok",
            "filas_antes": len(tabla),
            "llamadas_retell": len(filas),
            "nuevas": len(nuevas),
            "actualizaciones": len(actualizaciones),
            "escrituras_analytics": 0,
        }

        if not escribir or not cambios:
            return resumen

        importar_historial(sesion, cambios)

        final = leer_historial_analytics(sesion)

        esperadas = set(tabla) | {
            fila["Call_ID"] for fila in cambios
        }

        exigir(
            set(final) == esperadas,
            "historial_claves_no_coinciden"
        )

        for fila in cambios:

            exigir(
                iguales(final[fila["Call_ID"]], fila),
                "historial_actualizacion_no_verificada"
            )

        resumen["filas_despues"] = len(final)
        resumen["escrituras_analytics"] = len(cambios)

        return resumen


# Control independiente de sincronizacion automatica.
import os
import time
import logging
import threading

LOG = logging.getLogger(__name__)
LOCK = threading.Lock()
ULTIMA_EJECUCION = None


def procesar_cron_historial_analytics():

    global ULTIMA_EJECUCION

    habilitado = os.getenv(
        "SOFIA_HISTORIAL_ANALYTICS_ENABLED", "false"
    ).strip().lower() == "true"

    if not habilitado:
        return {"estado": "desactivado"}

    if not LOCK.acquire(blocking=False):
        return {"estado": "en_ejecucion"}

    try:

        ahora = time.monotonic()

        if (
            ULTIMA_EJECUCION is not None
            and ahora - ULTIMA_EJECUCION < 300
        ):
            return {"estado": "intervalo"}

        ULTIMA_EJECUCION = ahora

        escribir = os.getenv(
            "SOFIA_HISTORIAL_ANALYTICS_WRITES_ENABLED",
            "false"
        ).strip().lower() == "true"

        resultado = sincronizar_historial_analytics(
            escribir=escribir
        )

        LOG.warning("[SOFIA HISTORIAL ANALYTICS] %s", resultado)

        return resultado

    except Exception as exc:

        LOG.warning(
            "[SOFIA HISTORIAL ANALYTICS] Fallo aislado tipo=%s",
            type(exc).__name__,
        )

        return {"estado": "error_historial_analytics"}

    finally:
        LOCK.release()

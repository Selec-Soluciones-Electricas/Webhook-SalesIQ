"""Sincronizacion independiente de estadisticas Sofia."""

import csv
import io
import json
import os
import re
import time
import logging
import threading

from collections import defaultdict, Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from services.sofia.crm_produccion import obtener_conexion_produccion
from services.sofia.solicitudes_multiples import clave_secundaria, tipo_asunto
from services.sofia.cotizaciones_sandbox import preparar_borrador_cotizacion_sandbox
from services.retell_postventas import clasificar_postventa_sofia
from services.retell_consultas import clasificar_consulta_sofia


LOG = logging.getLogger(__name__)

ORG = "788424741"
WORKSPACE = "2611904000000269050"
VIEW = "2611904000007068003"

URL = (
    "https://analyticsapi.zoho.com/restapi/v2"
    f"/workspaces/{WORKSPACE}/views/{VIEW}/data"
)

CRM = "https://www.zohoapis.com/crm/v8"

TIPOS = {
    "cotizacion": "Cotizacion",
    "postventa": "Postventa",
    "consulta": "Consulta general",
}

CAMPOS = [
    "Call_ID",
    "Fecha",
    "Categoria",
    "Resultado",
    "Tipo_interaccion",
    "Motivo_desconexion",
    "ID_CRM",
    "Cantidad",
]

GENERADA = "Registro generado en CRM"
INCOMPLETA = "Datos incompletos - sin Caso en CRM"
SEGUIMIENTO = "Incompleta con caso de seguimiento"
ANTERIOR = "Prueba anterior al periodo automatico vigente"

INICIO_SYNC = int(
    datetime.fromisoformat(
        "2026-12-03T00:00:00-03:00"
    ).timestamp() * 1000
)

LOCK = threading.Lock()
ULTIMA_EJECUCION = None


def clave(fila):
    return fila["Call_ID"], fila["Categoria"]


def exigir(condicion, mensaje):
    if not condicion:
        raise RuntimeError(mensaje)


def sesion_analytics():

    r = requests.post(
        "https://accounts.zoho.com/oauth/v2/token",
        data={
            "grant_type": "refresh_token",
            "client_id": os.environ["SOFIA_ANALYTICS_CLIENT_ID"],
            "client_secret": os.environ["SOFIA_ANALYTICS_CLIENT_SECRET"],
            "refresh_token": os.environ["SOFIA_ANALYTICS_REFRESH_TOKEN"],
        },
        timeout=20,
        allow_redirects=False,
    )

    exigir(r.status_code == 200, "analytics_oauth_http")

    token = r.json().get("access_token")
    exigir(bool(token), "analytics_oauth_token")

    sesion = requests.Session()

    sesion.headers.update({
        "Authorization": "Zoho-oauthtoken " + token,
        "ZANALYTICS-ORGID": ORG,
    })

    return sesion


def leer_tabla(sesion):

    r = sesion.get(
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

    exigir(r.status_code == 200, "analytics_lectura_http")

    lector = csv.DictReader(
        io.StringIO(r.content.decode("utf-8-sig"))
    )

    exigir(
        set(CAMPOS).issubset(lector.fieldnames or []),
        "analytics_columnas_invalidas",
    )

    filas = {}

    for fila in lector:

        k = clave(fila)

        exigir(k not in filas, "analytics_duplicados")

        filas[k] = fila

    exigir(bool(filas), "analytics_tabla_vacia")

    return filas


def recuperar_llamadas():

    agente = os.environ["RETELL_SOFIA_AGENT_ID"]

    r = requests.post(
        "https://api.retellai.com/v3/list-calls",
        headers={
            "Authorization":
                "Bearer " + os.environ["RETELL_API_KEY"]
        },
        json={
            "limit": 1000,
            "sort_order": "descending",
            "skip": 0,
            "include_total": True,
        },
        timeout=40,
        allow_redirects=False,
    )

    exigir(r.status_code == 200, "retell_historial_http")

    cuerpo = r.json()

    exigir(
        cuerpo.get("has_more") is False,
        "retell_historial_incompleto",
    )

    llamadas = {}

    for llamada in cuerpo["items"]:

        if llamada.get("agent_id") != agente:
            continue

        if llamada.get("call_type") != "phone_call":
            continue

        if llamada.get("call_status") not in (
            "ended", "error", "not_connected"
        ):
            continue

        fecha = llamada.get("start_timestamp")

        if type(fecha) is not int or fecha < INICIO_SYNC:
            continue

        ident = llamada.get("call_id", "")

        exigir(
            re.fullmatch(r"call_[A-Za-z0-9_-]+", ident),
            "retell_identificador_invalido",
        )

        exigir(
            ident not in llamadas,
            "retell_llamada_duplicada",
        )

        llamadas[ident] = llamada

    return llamadas


def datos_llamada(llamada):

    analisis = llamada.get("call_analysis") or {}
    datos = analisis.get("custom_analysis_data") or {}

    return datos if isinstance(datos, dict) else {}


def solicitudes(llamada):

    datos = datos_llamada(llamada)

    indicadores = {
        tipo: datos.get("solicita_" + tipo)
        for tipo in TIPOS
    }

    if all(type(v) is bool for v in indicadores.values()):

        return {
            tipo for tipo, valor in indicadores.items()
            if valor
        }

    salida = {
        tipo for tipo, valor in indicadores.items()
        if valor is True
    }

    principal = str(
        datos.get("tipo_solicitud") or ""
    ).strip().lower()

    if principal in TIPOS:
        salida.add(principal)

    return salida


def consultar_crm(conexion, token, modulo, campo, claves, campos):

    encontrados = defaultdict(dict)

    claves = list(dict.fromkeys(claves))

    for i in range(0, len(claves), 10):

        lote = claves[i:i+10]

        criterios = [
            f"({campo}:equals:{ident})"
            for ident in lote
        ]

        criterio = criterios[0]

        for parte in criterios[1:]:
            criterio = f"({criterio}or{parte})"

        r = conexion["http_get"](
            CRM + "/" + modulo + "/search",
            headers={
                "Authorization": "Zoho-oauthtoken " + token
            },
            params={
                "criteria": criterio,
                "fields": campos,
                "per_page": 200,
            },
            timeout=20,
            allow_redirects=False,
        )

        if r.status_code == 204:
            continue

        exigir(
            r.status_code == 200,
            "crm_busqueda_http_" + modulo,
        )

        cuerpo = r.json()

        exigir(
            cuerpo["info"]["more_records"] is False,
            "crm_busqueda_incompleta",
        )

        coincidencias = 0

        for fila in cuerpo["data"]:

            ident = fila.get(campo)

            if ident in lote:

                encontrados[ident][fila["id"]] = fila

                coincidencias += 1

        exigir(
            coincidencias > 0,
            "crm_busqueda_sin_coincidencia_exacta",
        )

    return encontrados


def validar_solicitud(llamada, tipo):

    datos = dict(datos_llamada(llamada))

    datos["tipo_solicitud"] = tipo

    if len(solicitudes(llamada)) > 1:

        if tipo != "cotizacion":
            datos.pop("productos_solicitados", None)
            datos.pop("direccion_entrega", None)

        if tipo == "consulta" and "postventa" in solicitudes(llamada):
            for campo in (
                "descripcion_problema",
                "numero_factura",
                "numero_oc",
                "orden_compra",
            ):
                datos.pop(campo, None)

        if tipo == "postventa" and "consulta" in solicitudes(llamada):
            datos.pop("motivo_contacto", None)

    proyeccion = dict(
        llamada,
        call_analysis=dict(
            llamada.get("call_analysis") or {},
            custom_analysis_data=datos,
        ),
    )

    agente = os.environ["RETELL_SOFIA_AGENT_ID"]

    if tipo == "cotizacion":

        return preparar_borrador_cotizacion_sandbox(
            proyeccion,
            permitir_rut_ficticio=False,
        )

    if tipo == "postventa":

        return clasificar_postventa_sofia(
            proyeccion, agente
        )

    return clasificar_consulta_sofia(
        proyeccion, agente
    )


def resultado_sin_registro(llamada, tipo):

    motivo = str(llamada.get("disconnection_reason") or "")

    if (
        llamada.get("call_status") == "error"
        or motivo.startswith("error_")
        or motivo in (
            "credit_exhausted",
            "telephony_provider_permission_denied",
        )
    ):
        return "Error de llamada"

    validacion = validar_solicitud(llamada, tipo)

    faltantes = validacion.get("faltantes") or []

    if faltantes:

        return (
            "Datos incompletos - sin Negocio en CRM"
            if tipo == "cotizacion"
            else INCOMPLETA
        )

    if validacion.get("estado") in (
        "borrador_preparado", "candidata_caso"
    ):
        return "Solicitud validada - sin registro en CRM"

    return "Solicitud no apta segun validacion actual"


def planificar(tabla, llamadas):

    candidatas = {}

    for call_id, llamada in llamadas.items():

        tipos = solicitudes(llamada)

        for tipo, categoria in TIPOS.items():

            anterior = tabla.get((call_id, categoria))

            if anterior and anterior["Resultado"] not in (
                GENERADA, ANTERIOR
            ):
                tipos.add(tipo)

        pendientes = {
            tipo for tipo in tipos
            if tabla.get(
                (call_id, TIPOS[tipo]), {}
            ).get("Resultado") not in (
                GENERADA, ANTERIOR
            )
        }

        if pendientes:
            candidatas[call_id] = pendientes

    if not candidatas:
        return []

    conexion = obtener_conexion_produccion()

    exigir(
        conexion["base"] == "https://www.zohoapis.com",
        "crm_destino_invalido",
    )

    token = conexion["obtener_token"]()

    exigir(bool(token), "crm_token_invalido")

    ids = list(candidatas)

    negocios = consultar_crm(
        conexion,
        token,
        "Deals",
        "Retell_Call_ID",
        ids,
        "id,Deal_Name,Retell_Call_ID",
    )

    tipos_caso = (
        "postventa",
        "consulta",
        "cotizacion_incompleta",
    )

    claves_casos = list(ids)

    for call_id in ids:

        for tipo in tipos_caso:

            claves_casos.append(
                clave_secundaria(call_id, tipo)
            )

    casos = consultar_crm(
        conexion,
        token,
        "Cases",
        "ID_de_llamada_Retell",
        claves_casos,
        "id,Subject,ID_de_llamada_Retell",
    )

    cambios = []

    ahora = int(time.time() * 1000)

    for call_id, pendientes in candidatas.items():

        llamada = llamadas[call_id]

        relacionados = dict(casos.get(call_id, {}))

        for tipo in tipos_caso:

            relacionados.update(
                casos.get(
                    clave_secundaria(call_id, tipo), {}
                )
            )

        por_tipo = defaultdict(list)

        for caso in relacionados.values():

            tipo = tipo_asunto(caso.get("Subject"))

            exigir(bool(tipo), "crm_caso_tipo_desconocido")

            por_tipo[tipo].append(caso)

        deal = list(
            negocios.get(call_id, {}).values()
        )

        exigir(
            len(deal) <= 1,
            "crm_negocios_duplicados",
        )

        exigir(
            all(len(v) <= 1 for v in por_tipo.values()),
            "crm_casos_duplicados",
        )

        for tipo in pendientes:

            categoria = TIPOS[tipo]

            anterior = tabla.get(
                (call_id, categoria)
            )

            registros = (
                deal
                if tipo == "cotizacion"
                else por_tipo[tipo]
            )

            ident = ""

            if registros:

                resultado = GENERADA
                ident = str(registros[0]["id"])

            elif (
                tipo == "cotizacion"
                and por_tipo["cotizacion_incompleta"]
            ):

                resultado = SEGUIMIENTO

                ident = str(
                    por_tipo["cotizacion_incompleta"][0]["id"]
                )

            elif anterior:

                # Conservar el diagnostico existente mientras
                # no se confirme un registro nuevo.
                continue

            else:

                fin = llamada.get("end_timestamp")

                if type(fin) is not int:
                    fin = llamada["start_timestamp"]

                # Evitar declarar ausencia mientras el cron
                # comercial todavia puede estar procesando.
                if ahora - fin < 300000:
                    continue

                resultado = resultado_sin_registro(
                    llamada, tipo
                )

            if anterior and (
                anterior["Resultado"] == resultado
                and anterior["ID_CRM"] == ident
            ):
                continue

            fecha = datetime.fromtimestamp(
                llamada["start_timestamp"] / 1000,
                tz=timezone.utc,
            ).astimezone(
                ZoneInfo("America/Santiago")
            ).strftime("%Y-%m-%d")

            cambios.append({
                "Call_ID": call_id,
                "Fecha": fecha,
                "Categoria": categoria,
                "Resultado": resultado,
                "Tipo_interaccion": "Telefonica",
                "Motivo_desconexion":
                    llamada.get("disconnection_reason") or "",
                "ID_CRM": ident,
                "Cantidad": 1,
            })

    exigir(
        len({clave(x) for x in cambios}) == len(cambios),
        "analytics_plan_duplicado",
    )

    return cambios


def importar(sesion, cambios):

    buffer = io.StringIO(newline="")

    escritor = csv.DictWriter(
        buffer, fieldnames=CAMPOS
    )

    escritor.writeheader()
    escritor.writerows(cambios)

    config = {
        "importType": "updateadd",
        "fileType": "csv",
        "autoIdentify": True,
        "onError": "abort",
        "matchingColumns": [
            "Call_ID", "Categoria"
        ],
        "dateFormat": "yyyy-MM-dd",
    }

    r = sesion.post(
        URL,
        params={
            "CONFIG": json.dumps(config)
        },
        files={
            "FILE": (
                "Sofia_Automatico.csv",
                buffer.getvalue().encode("utf-8"),
                "text/csv",
            )
        },
        timeout=60,
        allow_redirects=False,
    )

    exigir(
        r.status_code == 200,
        "analytics_importacion_http",
    )

    exigir(
        r.json().get("status") == "success",
        "analytics_importacion_no_confirmada",
    )


def sincronizar_analytics(*, escribir=False):

    with sesion_analytics() as sesion:

        tabla = leer_tabla(sesion)

        llamadas = recuperar_llamadas()

        cambios = planificar(tabla, llamadas)

        nuevas = sum(
            clave(x) not in tabla
            for x in cambios
        )

        resumen = {
            "estado": "simulacion" if not escribir else "ok",
            "filas_antes": len(tabla),
            "llamadas_recientes": len(llamadas),
            "nuevas": nuevas,
            "actualizaciones": len(cambios) - nuevas,
            "resultados": dict(Counter(
                x["Resultado"] for x in cambios
            )),
            "escrituras_analytics": 0,
        }

        if not escribir or not cambios:

            return resumen

        importar(sesion, cambios)

        final = leer_tabla(sesion)

        esperadas = set(tabla) | {
            clave(x) for x in cambios
        }

        exigir(
            set(final) == esperadas,
            "analytics_claves_no_coinciden",
        )

        for fila in cambios:

            remota = final[clave(fila)]

            exigir(
                remota["Resultado"] == fila["Resultado"]
                and remota["ID_CRM"] == fila["ID_CRM"],
                "analytics_resultado_no_verificado",
            )

        resumen["filas_despues"] = len(final)

        resumen["escrituras_analytics"] = len(cambios)

        return resumen


def procesar_cron_analytics():

    global ULTIMA_EJECUCION

    if os.getenv(
        "SOFIA_ANALYTICS_ENABLED", "false"
    ).strip().lower() != "true":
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

        resultado = sincronizar_analytics(
            escribir=True
        )

        LOG.info(
            "[SOFIA ANALYTICS] %s", resultado
        )

        return resultado

    except Exception as exc:

        LOG.warning(
            "[SOFIA ANALYTICS] fallo aislado tipo=%s",
            type(exc).__name__,
        )

        return {"estado": "error_analytics"}

    finally:

        LOCK.release()

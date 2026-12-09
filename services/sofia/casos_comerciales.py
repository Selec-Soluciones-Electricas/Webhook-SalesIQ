"""Casos comerciales de Sofia. Opt-in, separados del piloto de PRUEBA.

No se escribe sin preflight de metadatos, clave única por Call ID y fecha.
No se reintenta un POST de resultado incierto. Nunca actualiza Casos existentes.
"""

import os
import re
from datetime import datetime, timezone

import requests

from services.sofia import numeracion_nombres

from services.sofia.crm_produccion import obtener_conexion_produccion
from services.retell_casos import preparar_borrador_caso_consulta

BASE = "https://www.zohoapis.com/crm/v8"
ID = re.compile(r"call_[A-Za-z0-9_-]{1,123}\Z")
NUM = re.compile(r"[0-9]+\Z")
CAMPO_UNICO = "ID_de_llamada_Retell"
CAMPO_REFERENCIA = "N_mero_de_Caso_Sof_a"
CAMPOS_REQUERIDOS = (
    "Subject", "Status", "Case_Origin", "Description",
    CAMPO_UNICO, "Owner",
)


def activo(nombre):
    return os.getenv(nombre, "false").strip().lower() == "true"


def _bloqueado(motivo, estado="bloqueado"):
    return {"estado": estado, "motivo": motivo}


def configuracion_casos_comerciales():
    if not all(activo(n) for n in (
        "SOFIA_PROD_REAL_CASES_ENABLED", "SOFIA_PROD_REAL_CASES_WRITES_ENABLED",
        "SOFIA_PROD_REAL_CASES_CRON_ENABLED",
    )):
        return {"estado": "desactivado"}
    # Los escritores antiguos de prueba son incompatibles; cotizaciones
    # comerciales sí pueden ejecutarse en paralelo en operación definitiva.
    if any(activo(n) for n in (
        "SOFIA_PROD_CRON_AUTO_ENABLED", "SOFIA_PROD_CRON_PILOT_ENABLED",
        "SOFIA_PROD_CASES_WRITES_ENABLED", "SOFIA_PROD_CASES_MAILS_ENABLED",
        "SOFIA_SANDBOX_CASES_WRITES_ENABLED", "SOFIA_SANDBOX_DEALS_WRITES_ENABLED",
        "SOFIA_PROD_DEALS_WRITES_ENABLED",
    )):
        return _bloqueado("piloto_incompatible")
    inicio = os.getenv("SOFIA_PROD_REAL_CASES_START_MS", "").strip()
    maximo = os.getenv("SOFIA_PROD_REAL_CASES_MAX_PER_RUN", "1").strip()
    if not re.fullmatch(r"[0-9]{13}", inicio) or not re.fullmatch(r"[1-5]", maximo):
        return _bloqueado("fecha_o_limite_invalido")
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    inicio_ms = int(inicio)
    if inicio_ms < 1795737600000 or inicio_ms > ahora + 300000:
        return _bloqueado("fecha_inicio_invalida")
    prueba = activo("SOFIA_PROD_REAL_CASES_TEST_ONLY")
    permitido = os.getenv("SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID", "").strip()
    if permitido and ID.fullmatch(permitido) is None:
        return _bloqueado("call_id_permitido_invalido")
    demo_auto = activo("SOFIA_PROD_REAL_CASES_DEMO_AUTO_ENABLED")
    if demo_auto:
        vencimiento = os.getenv(
            "SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS", ""
        ).strip()
        if not (
            prueba
            and not permitido
            and maximo == "1"
            and activo("SOFIA_PROD_REAL_CASES_MAILS_ENABLED")
            and not activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED")
            and not activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED")
            and os.getenv(
                "SOFIA_PROD_REAL_CASES_MAIL_TEST_TO", ""
            ).strip().lower() == "ederth@selec.cl"
        ):
            return _bloqueado("demo_configuracion_insegura")
        if (
            not re.fullmatch(r"[0-9]{13}", vencimiento)
            or not inicio_ms < ahora < int(vencimiento)
            or int(vencimiento) > ahora + 30 * 24 * 60 * 60 * 1000
        ):
            return _bloqueado("demo_ventana_invalida")
    elif prueba and not permitido:
        return _bloqueado("prueba_requiere_call_id")
    if not prueba and not permitido and not activo("SOFIA_PROD_REAL_CASES_ALL_CALLS_APPROVED"):
        return _bloqueado("sin_aprobacion_produccion")
    if not prueba and not (
        activo("SOFIA_PROD_REAL_CASES_MAILS_ENABLED") and
        activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED") and
        activo("SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED")
    ):
        return _bloqueado("destinatarios_reales_no_autorizados")
    return {"estado": "autorizado", "inicio": inicio_ms, "ahora": ahora,
            "maximo": int(maximo), "prueba": prueba, "permitido": permitido}


def _conexion(conexion):
    c = conexion if conexion is not None else obtener_conexion_produccion()
    if not isinstance(c, dict) or c.get("base") != "https://www.zohoapis.com" or not (
        callable(c.get("obtener_token")) and callable(c.get("http_get"))
    ):
        raise ValueError("conexion")
    return c


def diagnosticar_campos_casos_comerciales(*, conexion=None):
    """Solo GET. Bloquea si el campo Call ID no es unico en Zoho CRM."""
    try:
        c = _conexion(conexion)
        token = c["obtener_token"]()
        if not isinstance(token, str) or not token:
            return _bloqueado("token_no_disponible")
        r = c["http_get"](BASE + "/settings/fields",
            headers={"Authorization": "Zoho-oauthtoken " + token},
            params={"module": "Cases"}, timeout=20, allow_redirects=False)
        if r.status_code != 200:
            return _bloqueado("metadatos_no_disponibles")
        datos = r.json()
        campos = datos.get("fields") if isinstance(datos, dict) else None
        if not isinstance(campos, list) or not campos:
            return _bloqueado("metadatos_invalidos")
        indices = {f["api_name"]: f for f in campos
                   if isinstance(f, dict) and isinstance(f.get("api_name"), str)}
        if len(indices) != len(campos):
            return _bloqueado("metadatos_invalidos")
        requeridos = CAMPOS_REQUERIDOS + (("Registro_de_prueba_Sof_a",) if activo("SOFIA_PROD_REAL_CASES_TEST_ONLY") else ())
        referencia_activa = activo("SOFIA_PROD_CASE_REFERENCE_ENABLED")
        if referencia_activa:
            requeridos += (CAMPO_REFERENCIA,)
        faltantes = [f for f in requeridos if f not in indices]
        no_creables = [f for f in requeridos if f in indices and
                       indices[f].get("operation_type", {}).get("api_create") is not True]
        adicionales = [nombre for nombre, valor in indices.items()
                       if valor.get("system_mandatory") is True and
                       valor.get("operation_type", {}).get("api_create") is True and
                       nombre not in requeridos]
        unico = indices.get(CAMPO_UNICO, {}).get("unique")
        falta_unicidad = not (unico is True or (isinstance(unico, dict) and bool(unico)))
        sin_unicidad = [CAMPO_UNICO] if falta_unicidad else []
        if referencia_activa:
            unico_ref = indices.get(CAMPO_REFERENCIA, {}).get("unique")
            if not (unico_ref is True or (isinstance(unico_ref, dict) and bool(unico_ref))):
                sin_unicidad.append(CAMPO_REFERENCIA)
        falta_unicidad = bool(sin_unicidad)
        opciones = {}
        for nombre in ("Status", "Case_Origin", "Priority"):
            valores = indices.get(nombre, {}).get("pick_list_values")
            if not isinstance(valores, list):
                opciones[nombre] = []
                continue
            opciones[nombre] = [
                {"visible": v.get("display_value"),
                 "interno": v.get("actual_value")}
                for v in valores
                if isinstance(v, dict) and v.get("type") != "unused"
            ]
        return {
            "estado": "listo" if not (faltantes or no_creables or adicionales or falta_unicidad) else "bloqueado",
            "faltantes": faltantes, "no_creables": no_creables,
            "obligatorios_extra": sorted(adicionales),
            "sin_unicidad": sin_unicidad,
            "opciones": opciones,
        }
    except Exception as exc:
        import logging

        marco = exc.__traceback__
        while marco is not None and marco.tb_next is not None:
            marco = marco.tb_next

        logging.getLogger(__name__).error(
            "[SOFIA DIAG CASOS] tipo=%s funcion=%s linea=%s",
            type(exc).__name__,
            marco.tb_frame.f_code.co_name if marco else "desconocida",
            marco.tb_lineno if marco else 0,
        )
        return _bloqueado("metadatos_inconclusos")


def _ajustar_prioridad_caso(campos, preflight):
    """Usa exclusivamente el valor API confirmado por Zoho.

    Priority es opcional: si sus opciones no están verificadas, la prioridad
    permanece en Description y se omite el campo para no bloquear el Caso.
    """
    valor = campos.get("Priority")
    if valor is None:
        return campos
    equivalencias = {
        "Alto": {"alto", "alta", "high"},
        "Medio": {"medio", "media", "medium"},
        "Bajo": {"bajo", "baja", "low"},
    }
    candidatos = equivalencias.get(valor, set())
    opciones = preflight.get("opciones", {}).get("Priority") if isinstance(preflight, dict) else None
    if isinstance(opciones, list) and candidatos:
        for opcion in opciones:
            if not isinstance(opcion, dict):
                continue
            interno = opcion.get("interno")
            visible = opcion.get("visible")
            if not isinstance(interno, str) or not interno.strip() or interno == "-None-":
                continue
            if (interno.casefold() in candidatos or
                    isinstance(visible, str) and visible.casefold() in candidatos):
                campos["Priority"] = interno
                return campos
    campos.pop("Priority", None)
    return campos


def _responsable_caso(tipo):
    # IDs del mismo CRM confirmados en el Deluge de SELEC.
    if tipo == "postventa":
        return "4358923000005305004"
    if tipo == "consulta":
        from services.sofia.formato_final import LUIS_ID
        return LUIS_ID
    if tipo == "cotizacion_incompleta":
        return "4358923000098163001"
    return None


def _buscar_caso_unico(c, token, call_id, *, incluir_asunto=False):
    """200 ambiguo jamás cuenta como ausencia; 204 significa ausencia."""
    try:
        r = c["http_get"](BASE + "/Cases/search",
            headers={"Authorization": "Zoho-oauthtoken " + token},
            params={"criteria": f"({CAMPO_UNICO}:equals:{call_id})",
                    "fields": f"id,{CAMPO_UNICO}" + (",Subject" if incluir_asunto else ""), "per_page": 200},
            timeout=20, allow_redirects=False)
        if r.status_code == 204:
            return {"estado": "no_encontrado"}
        if r.status_code != 200:
            return _bloqueado("consulta_casos_inconclusa")
        cuerpo = r.json()
        filas = cuerpo.get("data") if isinstance(cuerpo, dict) else None
        info = cuerpo.get("info") if isinstance(cuerpo, dict) else None
        if not isinstance(filas, list) or not filas or not isinstance(info, dict) or info.get("more_records") is not False:
            return _bloqueado("busqueda_casos_incompleta")
        coincidencias = set()
        asuntos = {}
        for fila in filas:
            if not isinstance(fila, dict):
                return _bloqueado("fila_casos_invalida")
            if fila.get(CAMPO_UNICO) != call_id:
                continue
            registro = str(fila.get("id") or "")
            if NUM.fullmatch(registro) is None:
                return _bloqueado("id_caso_invalido")
            coincidencias.add(registro)
            asuntos[registro] = fila.get("Subject")
        if len(coincidencias) == 1:
            ident = next(iter(coincidencias))
            return {"estado": "ya_registrado", "case_id": ident,
                    **({"asunto": asuntos[ident]} if incluir_asunto else {})}
        if len(coincidencias) > 1:
            return _bloqueado("casos_duplicados")
        return _bloqueado("busqueda_casos_sin_coincidencia_exacta")
    except Exception:
        return _bloqueado("busqueda_casos_inconclusa")


def _resolver_clave_caso(c, token, call_id, tipo):
    from services.sofia.solicitudes_multiples import activa, clave_secundaria, tipo_asunto
    if not activa():
        return _buscar_caso_unico(c, token, call_id), call_id
    secundaria = clave_secundaria(call_id, tipo)
    original = _buscar_caso_unico(c, token, call_id, incluir_asunto=True)
    if original["estado"] not in ("no_encontrado", "ya_registrado"):
        return original, call_id
    adicional = _buscar_caso_unico(c, token, secundaria, incluir_asunto=True)
    if adicional["estado"] not in ("no_encontrado", "ya_registrado"):
        return adicional, secundaria
    tipo_original = tipo_asunto(original.get("asunto"))
    if original["estado"] == "ya_registrado" and tipo_original is None:
        return _bloqueado("tipo_caso_existente_no_verificable"), call_id
    if adicional["estado"] == "ya_registrado":
        if tipo_asunto(adicional.get("asunto")) != tipo or tipo_original == tipo:
            return _bloqueado("casos_categoria_inconsistente"), secundaria
        return adicional, secundaria
    if original["estado"] == "ya_registrado":
        if tipo_original == tipo:
            return original, call_id
        return {"estado": "no_encontrado"}, secundaria
    return original, call_id


def _clasificacion_valida(clasificacion, config):
    if not isinstance(clasificacion, dict):
        return False
    call_id = clasificacion.get("call_id")
    fecha = clasificacion.get("start_timestamp")
    if not (isinstance(call_id, str) and ID.fullmatch(call_id)
            and type(fecha) is int and config["inicio"] <= fecha <= config["ahora"] + 300000):
        return False
    if config["permitido"] and call_id != config["permitido"]:
        return False
    if (clasificacion.get("estado") != "candidata_caso"
            or clasificacion.get("tipo_solicitud") not in (
                "postventa", "consulta", "cotizacion_incompleta",
            ) or clasificacion.get("tipo") != clasificacion.get("tipo_solicitud")):
        return False
    if clasificacion["tipo"] == "cotizacion_incompleta" and (
            type(clasificacion.get("finalizacion_anticipada")) is not bool
            or not isinstance(clasificacion.get("faltantes"), list)
            or not clasificacion["faltantes"]):
        return False
    contacto = clasificacion.get("contacto")
    from services.sofia.datos_relevantes import tiene_dato_relevante
    if not tiene_dato_relevante(contacto, clasificacion["tipo"]):
        return False
    return True


@numeracion_nombres.serializar
def registrar_caso_comercial(clasificacion, *, autorizar=False, conexion=None,
                            http_post=None, diagnosticar=None, configuracion=None):
    """Una sola creación con GET de verificación; nunca reintenta POST."""
    if autorizar is not True:
        return {"estado": "desactivado"}
    cfg = configuracion if configuracion is not None else configuracion_casos_comerciales()
    if cfg.get("estado") != "autorizado":
        return cfg
    if not _clasificacion_valida(clasificacion, cfg):
        return _bloqueado("clasificacion_no_autorizada")
    verificar = diagnosticar if diagnosticar is not None else diagnosticar_campos_casos_comerciales
    try:
        preflight = verificar()
        if not isinstance(preflight, dict) or preflight.get("estado") != "listo":
            return _bloqueado("metadatos_casos_no_listos")
        if clasificacion["tipo"] == "cotizacion_incompleta":
            from services.sofia.cotizaciones_interrumpidas import (
                preparar_borrador_caso_cotizacion_interrumpida,
            )
            borrador = preparar_borrador_caso_cotizacion_interrumpida(clasificacion)
        else:
            borrador = preparar_borrador_caso_consulta(clasificacion)
        campos = dict(borrador["campos_propuestos"])
        _ajustar_prioridad_caso(campos, preflight)
        call_id = clasificacion["call_id"]
        if campos.get(CAMPO_UNICO) != call_id:
            return _bloqueado("borrador_caso_inconsistente")
        if cfg["prueba"]:
            campos["Description"] = "[PRUEBA SOFIA]\n" + campos["Description"]
            campos["Registro_de_prueba_Sof_a"] = True
        c = _conexion(conexion)
        token = c["obtener_token"]()
        if not isinstance(token, str) or not token:
            return _bloqueado("token_no_disponible")
        previo, clave_caso = _resolver_clave_caso(c, token, call_id, clasificacion["tipo"])
        if previo["estado"] != "no_encontrado":
            return previo
        campos[CAMPO_UNICO] = clave_caso
        responsable = _responsable_caso(clasificacion["tipo"])
        if responsable is None:
            return _bloqueado("responsable_no_configurado")
        campos["Owner"] = {"id": responsable}
        from services.sofia.notificaciones_casos_comerciales import _url_retell
        enlace = _url_retell(call_id)
        if not enlace:
            return _bloqueado("enlace_retell_no_configurado")
        campos["Description"] += "\n\nEnlace de llamada Retell: " + enlace
        if numeracion_nombres.activa():
            nombre = numeracion_nombres.nombre_siguiente(clasificacion["tipo"], c, token)
            if nombre is None:
                return _bloqueado("numeracion_no_disponible")
            campos["Subject"] = nombre
        if activo("SOFIA_PROD_CASE_REFERENCE_ENABLED"):
            referencia = numeracion_nombres.numero_visible(
                clasificacion["tipo"], campos["Subject"]
            )
            if referencia is None:
                return _bloqueado("referencia_caso_no_disponible")
            campos[CAMPO_REFERENCIA] = referencia
        enviar = http_post if http_post is not None else requests.post
        r = enviar(BASE + "/Cases",
            headers={"Authorization": "Zoho-oauthtoken " + token,
                     "Content-Type": "application/json"},
            json={"data": [campos], "trigger": []}, timeout=20, allow_redirects=False)
        if r.status_code not in (200, 201, 202):
            return _bloqueado("post_caso_no_confirmado", "resultado_incierto")
        cuerpo = r.json()
        filas = cuerpo.get("data") if isinstance(cuerpo, dict) else None
        fila = filas[0] if isinstance(filas, list) and len(filas) == 1 and isinstance(filas[0], dict) else {}
        ident = str(fila.get("details", {}).get("id") or "") if isinstance(fila.get("details"), dict) else ""
        if fila.get("code") != "SUCCESS" or fila.get("status") != "success" or NUM.fullmatch(ident) is None:
            return _bloqueado("respuesta_caso_incierta", "resultado_incierto")
        v = c["http_get"](BASE + "/Cases/" + ident,
            headers={"Authorization": "Zoho-oauthtoken " + token},
            params={"fields": f"id,{CAMPO_UNICO},Subject,Description,Owner"
                    + ("," + CAMPO_REFERENCIA if CAMPO_REFERENCIA in campos else "")},
            timeout=20, allow_redirects=False)
        if v.status_code != 200:
            return _bloqueado("caso_creado_sin_verificacion", "resultado_incierto")
        comprobacion = v.json()
        registros = comprobacion.get("data") if isinstance(comprobacion, dict) else None
        if not isinstance(registros, list) or len(registros) != 1 or not isinstance(registros[0], dict):
            return _bloqueado("caso_creado_sin_verificacion", "resultado_incierto")
        caso = registros[0]
        if str(caso.get("id")) != ident or caso.get(CAMPO_UNICO) != clave_caso or caso.get("Subject") != campos["Subject"]:
            return _bloqueado("caso_creado_inconsistente", "resultado_incierto")
        if CAMPO_REFERENCIA in campos:
            if str(caso.get(CAMPO_REFERENCIA)) != str(campos[CAMPO_REFERENCIA]):
                return _bloqueado("referencia_caso_no_verificada", "resultado_incierto")
        propietario = caso.get("Owner")
        if not isinstance(propietario, dict) or str(propietario.get("id") or "") != responsable:
            return _bloqueado("responsable_caso_no_verificado", "resultado_incierto")
        from services.sofia.audio_registros import guardar_caso
        guardar_caso(
            call_id, ident, token, c["http_get"], enviar
        )

        return {"estado": "creado", "case_id": ident, "prueba": cfg["prueba"],
                **({"clave_caso": clave_caso} if clave_caso != call_id else {})}
    except Exception as exc:
        import logging
        marco = exc.__traceback__
        while marco and marco.tb_next:
            marco = marco.tb_next
        logging.getLogger(__name__).error(
            "[SOFIA ERROR CASO] tipo=%s funcion=%s linea=%s",
            type(exc).__name__,
            marco.tb_frame.f_code.co_name if marco else "desconocida",
            marco.tb_lineno if marco else 0,
        )
        return _bloqueado("caso_creacion_incierta", "resultado_incierto")

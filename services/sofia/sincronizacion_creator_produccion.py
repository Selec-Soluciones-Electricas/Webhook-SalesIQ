"""Sincronización aislada CRM -> Creator para cotizaciones telefónicas de Sofía.

No invoca workflows de CRM, no actualiza licitaciones existentes, no reintenta
POST de resultado incierto y no se conecta por sí sola a ningún cron.
El interruptor de ejecución está en registro_negocios_comerciales.py.
"""

from datetime import datetime
import os
from html import escape
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

import requests

CRM_BASE = "https://www.zohoapis.com/crm/v8"
CREATOR_BASE = "https://www.zohoapis.com/creator/v2.1/data/selecspa/selec"
LINK_BASE = "https://creatorapp.zoho.com/selecspa/selec"
PRODUCTO_GENERICO_ID = "4710567000001934003"  # ID del Deluge original
ID_RE = re.compile(r"[0-9]{10,25}\Z")


def _id(valor):
    valor = str(valor or "")
    return valor if ID_RE.fullmatch(valor) else None


def _estado(motivo, estado="bloqueado"):
    return {"estado": estado, "motivo": motivo}


def _json(respuesta):
    try:
        return respuesta.json()
    except Exception:
        return None



import time
import threading

_creator_token_lock = threading.Lock()
_creator_token_cache = None
_creator_token_expira = 0
_creator_token_reintento = 0


def _token_creator_sofia(http_post=None):
    global _creator_token_cache
    global _creator_token_expira
    global _creator_token_reintento

    if http_post is not None:
        return _solicitar_token_creator_sofia(http_post)

    with _creator_token_lock:
        ahora = time.monotonic()

        if _creator_token_cache and ahora < _creator_token_expira:
            return _creator_token_cache

        if ahora < _creator_token_reintento:
            return None

        token = _solicitar_token_creator_sofia()

        if not token:
            _creator_token_cache = None
            _creator_token_reintento = time.monotonic() + 660
            return None

        _creator_token_cache = token
        _creator_token_expira = time.monotonic() + 2700
        _creator_token_reintento = 0

        return token


def _solicitar_token_creator_sofia(http_post=None):
    """Renueva OAuth exclusivo de Sofía; nunca recurre al token web."""
    client_id = os.environ.get("SOFIA_CREATOR_CLIENT_ID", "").strip()
    client_secret = os.environ.get("SOFIA_CREATOR_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("SOFIA_CREATOR_REFRESH_TOKEN", "").strip()
    if not all((client_id, client_secret, refresh_token)):
        return None
    if http_post is None:
        http_post = requests.post
    try:
        respuesta = http_post(
            "https://accounts.zoho.com/oauth/v2/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=20,
            allow_redirects=False,
        )
        datos = _json(respuesta)
    except Exception:
        return None
    if respuesta.status_code != 200 or not isinstance(datos, dict):
        return None
    if datos.get("api_domain") not in (None, "https://www.zohoapis.com"):
        return None
    token = datos.get("access_token")
    return token if isinstance(token, str) and bool(token.strip()) else None


def _peticion(get, url, token, *, params=None):
    try:
        resp = get(
            url, headers={"Authorization": "Zoho-oauthtoken " + token},
            params=params, timeout=20, allow_redirects=False,
        )
    except Exception:
        return None, None
    return resp.status_code, _json(resp)


def _crm_registro(get, crm_token, modulo, registro_id, campos):
    codigo, cuerpo = _peticion(
        get, f"{CRM_BASE}/{modulo}/{registro_id}", crm_token,
        params={"fields": campos},
    )
    filas = cuerpo.get("data") if isinstance(cuerpo, dict) else None
    if codigo != 200 or not isinstance(filas, list) or len(filas) != 1:
        return None
    fila = filas[0]
    if not isinstance(fila, dict) or str(fila.get("id") or "") != registro_id:
        return None
    return fila


def _buscar_creator(get, creator_token, reporte, campo, ident):
    """Devuelve encontrado/ausente/incierto. Nunca confunde error con ausencia."""
    criterio = f'{campo} == "{ident}"'
    codigo, cuerpo = _peticion(
        get, f"{CREATOR_BASE}/report/{reporte}", creator_token,
        params={"criteria": criterio, "max_records": 200, "field_config": "all"},
    )
    if not isinstance(cuerpo, dict):
        return _estado("busqueda_creator_inconclusa")
    estado = cuerpo.get("code")
    filas = cuerpo.get("data")
    # La API REST v2.1 indica ausencia mediante HTTP 400/code 9280.
    # La tarea Deluge antigua suele usar code 3100 para ausencia.
    if ((codigo == 400 and estado == 9280)
            or (codigo == 200 and estado in (3100, 9220))):
        if filas is None or filas == []:
            return {"estado": "ausente"}
    if codigo != 200 or estado != 3000 or not isinstance(filas, list):
        return _estado("busqueda_creator_no_verificable")
    if not filas:
        return _estado("busqueda_creator_vacia")
    if (cuerpo.get("info") or {}).get("more_records") is True:
        return _estado("busqueda_creator_incompleta")
    # No basta con el primer resultado: una coincidencia duplicada se bloquea.
    if len(filas) != 1 or not isinstance(filas[0], dict):
        return _estado("duplicados_creator")
    fila = filas[0]
    if str(fila.get(campo) or "") != ident or not _id(fila.get("ID")):
        return _estado("vinculo_creator_inconsistente")
    return {"estado": "encontrado", "id": str(fila["ID"])}


def _creator_registro(get, creator_token, reporte, ident):
    codigo, cuerpo = _peticion(
        get, f"{CREATOR_BASE}/report/{reporte}/{ident}", creator_token,
        params={"field_config": "all"},
    )
    if codigo != 200 or not isinstance(cuerpo, dict) or cuerpo.get("code") != 3000:
        return None
    data = cuerpo.get("data")
    # Get Record by ID puede devolver un diccionario, no el array de Get Records.
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if not isinstance(data, dict) or str(data.get("ID") or "") != ident:
        return None
    return data


def _crear_creator(post, creator_token, formulario, datos):
    """Un solo POST; nunca se repite si su resultado no es concluyente."""
    try:
        resp = post(
            f"{CREATOR_BASE}/form/{formulario}",
            headers={"Authorization": "Zoho-oauthtoken " + creator_token,
                     "Content-Type": "application/json"},
            json={"data": datos}, timeout=25, allow_redirects=False,
        )
    except Exception:
        return _estado("alta_creator_incierta", "resultado_incierto")
    cuerpo = _json(resp)

    import logging
    codigo_zoho = cuerpo.get("code") if isinstance(cuerpo, dict) else None

    if (
        formulario == "Licitaci_n"
        and codigo_zoho != 3000
        and isinstance(cuerpo, dict)
        and os.getenv("SOFIA_PROD_COMMERCIAL_CREATOR_CALL_IDS")
        and datos.get("Nombre_de_Trato", "").startswith(("1000 - ", "1001 - "))
    ):
        detalle = {
            k: cuerpo[k]
            for k in ("code", "message", "error", "description", "details", "result")
            if k in cuerpo
        }

        logging.getLogger(__name__).warning(
            "[SOFIA CREATOR ERROR EXACTO] %s",
            repr(detalle)[:6000],
        )
    resultados = cuerpo.get("result") if isinstance(cuerpo, dict) else None

    codigos = [
        fila.get("code")
        for fila in resultados
        if isinstance(fila, dict)
    ] if isinstance(resultados, list) else []

    logging.getLogger(__name__).warning(
        "[SOFIA CREATOR ALTA] formulario=%s HTTP=%s codigo=%s resultados=%s",
        formulario, resp.status_code, codigo_zoho, codigos,
    )

    if resp.status_code in (200, 201) and isinstance(cuerpo, dict) and cuerpo.get("code") == 3000:

        directo = cuerpo.get("data")
        if isinstance(directo, dict) and not cuerpo.get("result"):
            ident = _id(directo.get("ID"))
            if ident:
                return {"estado": "creado", "id": ident}

        resultados = cuerpo.get("result")
        if isinstance(resultados, list) and len(resultados) == 1:
            fila = resultados[0]
            if isinstance(fila, dict) and fila.get("code") == 3000:
                ident = _id((fila.get("data") or {}).get("ID"))
                if ident:
                    return {"estado": "creado", "id": ident}
    if resp.status_code in (400, 401, 403, 422):
        return _estado("alta_creator_rechazada")
    return _estado("alta_creator_incierta", "resultado_incierto")


def _cliente_creator(crm_get, creator_get, creator_post, crm_token, creator_token, account_id):
    busqueda = _buscar_creator(
        creator_get, creator_token, "Clientes_Report", "ID_REGISTRO_CLIENTES", account_id,
    )
    if busqueda["estado"] == "encontrado":
        return busqueda
    if busqueda["estado"] != "ausente":
        return busqueda

    cuenta = _crm_registro(
        crm_get, crm_token, "Accounts", account_id,
        "id,Account_Name,Billing_Code,Phone,Industry,Region1,Ciudad_I,Website,Cliente_Selec,Owner",
    )
    if cuenta is None or not str(cuenta.get("Account_Name") or "").strip():
        return _estado("cuenta_crm_no_verificable")
    # El Deluge antiguo también busca por nombre. No vinculamos por nombre
    # sin ID: podría ser otra empresa. Bloqueamos para revisión sin duplicar.
    nombre = str(cuenta["Account_Name"]).strip()
    if '"' in nombre or "\\" in nombre:
        return _estado("nombre_cliente_no_consultable")
    mismo_nombre = _buscar_creator(
        creator_get, creator_token, "Clientes_Report", "Nombre_de_Cuenta", nombre,
    )
    if mismo_nombre["estado"] != "ausente":
        return _estado("cliente_creator_mismo_nombre_revisar")
    campos = {
        "Nombre_de_Cuenta": cuenta["Account_Name"],
        "ID_REGISTRO_CLIENTES": account_id,
    }
    mapa = {
        "Billing_Code": "C_digo_de_facturaci_n",
        "Phone": "Tel_fono",
        "Industry": "Sector",
        "Region1": "Region",
        "Ciudad_I": "Ciudad",
        "Website": "Sitio_web",
        "Cliente_Selec": "Cliente_SELEC",
    }
    for origen, destino in mapa.items():
        if cuenta.get(origen) is not None:
            campos[destino] = cuenta[origen]
    obligatorios = (
        "Nombre_de_Cuenta", "C_digo_de_facturaci_n",
        "Sector", "Region", "Ciudad", "Sitio_web",
        "Cliente_SELEC",
    )
    valor_cliente = campos.get("Cliente_SELEC")
    if isinstance(valor_cliente, bool):
        campos["Cliente_SELEC"] = "SI" if valor_cliente else "NO"
    elif isinstance(valor_cliente, str):
        campos["Cliente_SELEC"] = valor_cliente.strip().upper()

    if any(not str(campos.get(c) or "").strip() for c in obligatorios):
        return _estado("cliente_creator_campos_obligatorios_faltantes")
    if campos["Cliente_SELEC"] not in ("SI", "NO"):
        return _estado("cliente_creator_selec_invalido")
    alta = _crear_creator(creator_post, creator_token, "Clientes", campos)
    if alta["estado"] == "resultado_incierto":
        recuperado = _buscar_creator(
            creator_get, creator_token,
            "Clientes_Report", "ID_REGISTRO_CLIENTES", account_id,
        )
        if recuperado["estado"] != "encontrado":
            return alta
        alta = {"estado": "creado", "id": recuperado["id"]}

    if alta["estado"] != "creado":
        return alta
    fila = _creator_registro(creator_get, creator_token, "Clientes_Report", alta["id"])
    if fila is None or str(fila.get("ID_REGISTRO_CLIENTES") or "") != account_id:
        return _estado("cliente_creator_creado_no_verificable", "resultado_incierto")
    return {"estado": "encontrado", "id": alta["id"]}


def _formatear_fecha(valor):
    try:
        if not isinstance(valor, str):
            return None
        fecha = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        if fecha.tzinfo is None:
            return None
        return fecha.astimezone(ZoneInfo("America/Santiago"))
    except (ValueError, TypeError):
        return None


def _filas_productos(productos):
    if not isinstance(productos, list) or not productos:
        return None
    subform = []
    for prod in productos:
        if not isinstance(prod, dict):
            return None
        descripcion = str(prod.get("descripcion") or "").strip()
        marca = str(prod.get("marca") or "").strip()
        parte = str(prod.get("numero_parte") or "").strip()
        try:
            cantidad = Decimal(str(prod.get("cantidad") or ""))
        except InvalidOperation:
            return None
        if not descripcion or not marca or not cantidad.is_finite() or cantidad <= 0:
            return None
        if cantidad != cantidad.to_integral_value() or cantidad > 9999999999:
            return None
        if len(parte) > 255:
            return None
        texto = descripcion + (" | Numero de parte: " + parte if parte else "")
        fila = {
            "Codigo_Producto": PRODUCTO_GENERICO_ID,
            "Descripcion": texto,
            "Marca": marca,
            "Cantidadsub": str(int(cantidad)),
        }
        if parte:
            fila["Numero_de_parte"] = parte
        subform.append(fila)
    return subform


def _datos_licitacion(deal, borrador, account_id, contact_id, cliente_creator_id, *, canal="telefono"):
    subform = _filas_productos(borrador.get("productos"))
    if subform is None:
        return None
    fecha = _formatear_fecha(deal.get("Fecha_hora_1"))
    if fecha is None:
        return None
    fecha_cierre = str(deal.get("Closing_Date") or "")
    try:
        cierre = datetime.strptime(fecha_cierre, "%Y-%m-%d")
    except ValueError:
        return None
    asignado = deal.get("Asignado_a") or {}
    owner = deal.get("Owner") or {}

    if not isinstance(asignado, dict):
        return None
    if asignado.get("name") != "Patricio Cifuentes":
        return None
    try:
        valor_probabilidad = deal.get("Probability")
        if valor_probabilidad is None and deal.get("Stage") == "Pendiente por cotizar":
            valor_probabilidad = 10
        probabilidad = Decimal(str(valor_probabilidad))
    except InvalidOperation:
        return None
    if (
        not probabilidad.is_finite()
        or not 0 <= probabilidad <= 100
        or probabilidad != probabilidad.to_integral_value()
    ):
        return None

    lineas_notas = []

    for producto in borrador["productos"]:
        descripcion = " ".join(
            str(producto.get("descripcion") or "").split()
        )
        marca = " ".join(
            str(producto.get("marca") or "").split()
        )
        parte = " ".join(
            str(producto.get("numero_parte") or "").split()
        )
        cantidad = str(producto.get("cantidad"))

        elementos = [descripcion]

        if marca:
            elementos.append("Marca: " + marca)

        if parte:
            elementos.append("Nro. parte: " + parte)

        elementos.append("Cantidad: " + cantidad)

        lineas_notas.append(
            escape(" | ".join(elementos))
        )

    cabecera = {
        "Nombre_de_Trato": str(deal.get("Deal_Name") or ""),
        "Fuente_de_Posible_cliente": "Llamada entrante",
        "Portal": "Llamada telef\u00f3nica",
        "Fase": str(deal.get("Stage") or ""),
        "ID_Deals_CRM": str(deal["id"]),
        "CRM_Negocios": str(deal["id"]),
        "Clientes": cliente_creator_id,
        "ID_REGISTRO_CLIENTES": account_id,
        "Contactos_CRM": contact_id,
        "Fecha_de_Cierre": cierre.strftime("%d-%b-%Y"),
        "fecha_limite_oferta": fecha.strftime("%d-%b-%Y %H:%M:%S"),
        "Fecha_Limite_Oferta_Fecha1": fecha.strftime("%d-%b-%Y"),
        "Lugar_de_entrega": "Santiago",
        "Notas": "<br>".join(lineas_notas),
        "Licitacion_Trabajada": "NO",
        "Licitacion_Presentada": "NO",
        "Importe": 1,
        "Listado_de_productos": subform,
    }
    if canal == "whatsapp":
        cabecera["Fuente_de_Posible_cliente"] = os.getenv("SOFIA_WHATSAPP_CREATOR_FUENTE", "").strip()
        cabecera["Portal"] = os.getenv("SOFIA_WHATSAPP_CREATOR_PORTAL", "").strip()
        if not cabecera["Fuente_de_Posible_cliente"] or not cabecera["Portal"]:
            return None
        cabecera["Lugar_de_entrega"] = borrador.get("negocio", {}).get("direccion_entrega") or "Santiago"
    if isinstance(asignado, dict) and asignado.get("name"):
        cabecera["Asignado_a"] = asignado["name"]
        cabecera["Apoyado_por"] = asignado["name"]
    if (
        isinstance(owner, dict)
        and owner.get("name")
        and owner["name"] in ('Carolina Salazar', 'Agente IA', 'Joaquin Gonzalez', 'Maria Rengifo', 'Vivian Calero', 'Luis Hurtado', 'Patricio Cifuentes', 'Juan Puerta')
    ):
        cabecera["Propietario_de_negocio"] = owner["name"]
    from services.sofia import formato_final
    if formato_final.activo():
        if not isinstance(owner, dict):
            return None
        if str(owner.get("id") or "") != formato_final.LUIS_ID:
            return None
        cabecera["Propietario_de_negocio"] = formato_final.LUIS_NOMBRE
        if canal == "telefono":
            cabecera["Notas"] = formato_final.notas_creator(
                borrador, deal.get("Description")
            )

    cabecera["Probabilidad"] = int(probabilidad)
    return cabecera


def _verificar_productos(fila, productos):
    rows = fila.get("Listado_de_productos")
    esperados = _filas_productos(productos)
    if not isinstance(rows, list) or esperados is None or len(rows) != len(esperados):
        return False
    for actual, esperado in zip(rows, esperados):
        if not isinstance(actual, dict):
            return False
        for campo in ("Descripcion", "Marca"):
            if str(actual.get(campo) or "").strip() != esperado[campo]:
                return False
        if str(actual.get("Numero_de_parte") or "").strip() != esperado.get("Numero_de_parte", ""):
            return False
        for campo in ("Cantidadsub",):
            try:
                if Decimal(str(actual.get(campo))) != Decimal(esperado[campo]):
                    return False
            except InvalidOperation:
                return False
    return True


def _verificar_analisis_creator(fila, productos, get, token):
    rows = fila.get("Listado_de_productos")
    esperados = _filas_productos(productos)

    if not isinstance(rows, list) or not esperados:
        return False

    if len(rows) != len(esperados):
        return False

    vistos = set()
    analisis_vistos = set()

    for row, esperado in zip(rows, esperados):
        if not isinstance(row, dict):
            return False

        # No ocultar discrepancias en campos que si devuelve el reporte.
        if any(c in row for c in ("Descripcion", "Marca", "Cantidadsub")):
            return False

        fila_id = _id(row.get("ID"))

        if not fila_id or fila_id in vistos:
            return False

        vistos.add(fila_id)

        enlace = row.get("Enlace_Clic_Producto")

        if not isinstance(enlace, str):
            return False

        patron = (
            re.escape(LINK_BASE)
            + r"#Form:Analisis_de_Productos"
            + re.escape("?recLinkID=") + r"([0-9]{10,25})"
            + r"&viewLinkName=Cotizaciones_Report"
        )

        coincidencias = re.findall(patron, enlace)

        if len(coincidencias) != 1:
            return False

        ident = coincidencias[0]

        if ident in analisis_vistos:
            return False

        analisis_vistos.add(ident)

        analisis = _creator_registro(
            get, token, "Cotizaciones_Report", ident
        )

        if not analisis:
            return False

        padre = analisis.get("Asignar_numero_de_licitacion") or {}
        producto = analisis.get("Productos") or {}

        if not isinstance(padre, dict) or not isinstance(producto, dict):
            return False

        if str(padre.get("ID")) != str(fila.get("ID")):
            return False

        if str(analisis.get("ID_Fila_Listado_Producto_Seleccionada")) != fila_id:
            return False

        if str(producto.get("ID")) != PRODUCTO_GENERICO_ID:
            return False

        for campo in ("Descripcion", "Marca"):
            if str(analisis.get(campo) or "").strip() != esperado[campo]:
                return False

    return True


def _id_enlace(enlace):
    if not isinstance(enlace, str):
        return None
    match = re.search(r"(?:[?&])recLinkID=([0-9]{10,25})(?:&|$)", enlace)
    return match.group(1) if match else None


def _enlace_creator(creator_id):
    return (
        f"{LINK_BASE}#Form:Licitaci_n?recLinkID={creator_id}"
        "&viewLinkName=Licitaci_n_Report"
    )


def sincronizar_licitacion_sofia(
    *, deal_id, call_id, borrador, crm_token, conexion,
    creator_token=None, creator_get=None, creator_post=None, crm_put=None,
    canal="telefono", solo_recuperar=False,
):
    """Sincroniza por ID de Deal. La función que llama debe autorizarla.

    En caso de resultado incierto, la recuperación solo debe leer y revisar
    por ID_Deals_CRM antes de intentar otra alta. Sin clave única en Creator,
    una búsqueda previa NO elimina por completo el riesgo de carreras.
    """
    deal_id = _id(deal_id)
    if (not deal_id or not isinstance(call_id, str)
            or not isinstance(borrador, dict)
            or not isinstance(conexion, dict)
            or conexion.get("base") != "https://www.zohoapis.com"
            or not callable(conexion.get("http_get"))
            or not isinstance(crm_token, str) or not crm_token):
        return _estado("parametros_invalidos")
    if creator_get is None:
        creator_get = requests.get
    if creator_post is None:
        creator_post = requests.post
    if crm_put is None:
        crm_put = requests.put
    if not all(callable(f) for f in (creator_get, creator_post, crm_put)):
        return _estado("transporte_invalido")
    if creator_token is None:
        # OAuth separado. No tocar las credenciales de los formularios.
        creator_token = _token_creator_sofia()
    if not isinstance(creator_token, str) or not creator_token:
        return _estado("token_creator_no_disponible")

    crm_get = conexion["http_get"]
    deal = _crm_registro(
        crm_get, crm_token, "Deals", deal_id,
        "id,Retell_Call_ID,Account_Name,Contact_Name,Deal_Name,Lead_Source,Type,Stage,"
        "Closing_Date,Fecha_hora_1,Description,Asignado_a,Owner,Probability,Zoho_One_Negocio",
    )
    if deal is None or deal.get("Retell_Call_ID") != call_id:
        return _estado("deal_crm_no_verificable")
    if canal == "whatsapp":
        import hashlib
        import re
        chat_id = borrador.get("chat_id")
        if (borrador.get("canal") != "WhatsApp" or not isinstance(chat_id, str)
                or not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", chat_id)
                or call_id != "wa_" + hashlib.sha256((chat_id + "|cotizacion").encode()).hexdigest()
                or borrador.get("clave_solicitud") != call_id
                or deal.get("Type") != "Whatsapp"
                or deal.get("Lead_Source") != "Chat Whatsapp"):
            return _estado("deal_no_es_de_whatsapp")
    elif canal != "telefono":
        return _estado("canal_invalido")
    else:
        if (
            str(deal.get("Lead_Source") or "").strip().casefold()
            != "llamada entrante"
            or str(deal.get("Type") or "").strip().casefold()
            != "llamada telef\u00f3nica"
        ):
            return _estado("deal_no_es_de_sofia")
    account_id = _id((deal.get("Account_Name") or {}).get("id"))
    contact_id = _id((deal.get("Contact_Name") or {}).get("id"))
    if not account_id or not contact_id:
        return _estado("vinculos_crm_incompletos")

    # Consultar primero Creator, antes de crear Cliente o Licitación.
    existente = _buscar_creator(
        creator_get, creator_token, "Licitaci_n_Report", "ID_Deals_CRM", deal_id,
    )
    if existente["estado"] not in ("encontrado", "ausente"):
        return existente
    if existente["estado"] == "encontrado":
        creator_id = existente["id"]
    else:
        if solo_recuperar:
            return _estado("creator_ausente_revision_manual")
        if deal.get("Zoho_One_Negocio"):
            return _estado("enlace_crm_sin_licitacion_verificable")

        datos = _datos_licitacion(
            deal, borrador, account_id, contact_id, None, canal=canal,
        )
        if datos is None or not datos["Nombre_de_Trato"]:
            return _estado("licitacion_datos_incompletos")

        cliente = _cliente_creator(
            crm_get, creator_get, creator_post, crm_token, creator_token, account_id,
        )
        if cliente["estado"] != "encontrado":
            return cliente
        datos["Clientes"] = cliente["id"]
        # Segundo control justo antes del POST; no constituye bloqueo concurrente.
        segunda = _buscar_creator(
            creator_get, creator_token, "Licitaci_n_Report", "ID_Deals_CRM", deal_id,
        )
        if segunda["estado"] != "ausente":
            return _estado("licitacion_cambio_concurrente")
        alta = _crear_creator(creator_post, creator_token, "Licitaci_n", datos)
        if alta["estado"] == "resultado_incierto":
            recuperado = _buscar_creator(
                creator_get, creator_token,
                "Licitaci_n_Report", "ID_Deals_CRM", deal_id,
            )
            if recuperado["estado"] != "encontrado":
                return alta
            alta = {"estado": "creado", "id": recuperado["id"]}

        if alta["estado"] != "creado":
            return alta
        creator_id = alta["id"]

    fila = _creator_registro(creator_get, creator_token, "Licitaci_n_Report", creator_id)
    if fila is None or str(fila.get("ID_Deals_CRM") or "") != deal_id:
        return _estado("licitacion_no_verificable", "resultado_incierto")
    if canal == "whatsapp":
        if (fila.get("Portal") != os.getenv("SOFIA_WHATSAPP_CREATOR_PORTAL", "").strip()
                or fila.get("Fuente_de_Posible_cliente") != os.getenv("SOFIA_WHATSAPP_CREATOR_FUENTE", "").strip()):
            return _estado("canal_creator_no_verificado")
    productos_verificados = _verificar_productos(
        fila, borrador.get("productos")
    )

    if not productos_verificados:
        if not _verificar_analisis_creator(
            fila, borrador.get("productos"),
            creator_get, creator_token,
        ):
            return _estado("productos_creator_no_verificables")

    resultado_vinculo = {
        "estado": "sincronizado",
        "creator_id": creator_id,
        "deal_id": deal_id,
    }

    if not productos_verificados:
        resultado_vinculo["estado"] = "vinculado_pendiente_productos"
        resultado_vinculo["motivo"] = "cantidad_subformulario_no_visible"

    def _finalizar_vinculo():
        # Solo licitaciones dadas de alta en esta ejecucion.
        if existente["estado"] == "ausente" and canal == "telefono":
            from services.sofia.audio_registros import guardar_creator
            guardar_creator(
                call_id, creator_id, fila,
                creator_token, creator_post,
            )
        return resultado_vinculo

    enlace = _enlace_creator(creator_id)
    actual = deal.get("Zoho_One_Negocio")
    if actual:
        if _id_enlace(actual) != creator_id:
            return _estado("enlace_crm_diferente")
        return _finalizar_vinculo()

    if solo_recuperar:
        return dict(resultado_vinculo, estado="vinculo_pendiente_revision")

    # Puede haber sido actualizado por un flujo de Creator desde la lectura anterior.
    lectura = _crm_registro(crm_get, crm_token, "Deals", deal_id, "id,Zoho_One_Negocio")
    if lectura is None:
        return _estado("enlace_crm_no_verificable")
    actual = lectura.get("Zoho_One_Negocio")
    if actual:
        if _id_enlace(actual) != creator_id:
            return _estado("enlace_crm_diferente")
        return _finalizar_vinculo()

    try:
        respuesta = crm_put(
            f"{CRM_BASE}/Deals/{deal_id}",
            headers={"Authorization": "Zoho-oauthtoken " + crm_token,
                     "Content-Type": "application/json"},
            json={"data": [{"Zoho_One_Negocio": enlace}], "trigger": []},
            timeout=20, allow_redirects=False,
        )
    except Exception:
        return _estado("enlace_crm_actualizacion_incierta", "resultado_incierto")
    contenido = _json(respuesta)
    resultados = contenido.get("data") if isinstance(contenido, dict) else None
    if (respuesta.status_code not in (200, 201)
            or not isinstance(resultados, list) or len(resultados) != 1
            or resultados[0].get("code") != "SUCCESS"
            or resultados[0].get("status") != "success"):
        return _estado("enlace_crm_actualizacion_incierta", "resultado_incierto")
    lectura = _crm_registro(crm_get, crm_token, "Deals", deal_id, "id,Zoho_One_Negocio")
    if lectura is None or str(lectura.get("Zoho_One_Negocio") or "").strip() != enlace:
        return _estado("enlace_crm_no_confirmado", "resultado_incierto")
    return _finalizar_vinculo()

"""
Crea la Licitación en Zoho Creator a partir de un correo ya analizado.

Reglas (definidas con el equipo):
  - Solo invitaciones / solicitudes de cotización, del rubro de SELEC y vigentes.
  - Nombre de Trato y control de duplicados por tipo (ver "NOMBRE DE TRATO POR TIPO"):
      Codelco / Wherex / Senegocia -> "LIC-<número de licitación>" (ej. LIC-6001102591, LIC-4674)
      Industrias (Komatsu, ENAMI, TGN, Corrupac) -> lo que solicitan, breve (ej. "Cables y terminales"),
      sin Numero de Licitacion.
  - Cuenta: Codelco -> siempre el cliente CODELCO (CREATOR_CLIENTE_CODELCO).
  - Contacto: Codelco -> el comprador del "De:" del correo; Senegocia/Wherex -> "Cliente <portal>";
    Industrias -> la persona que firma. Si no se encuentra: "Por Definir".
  - Cliente: el que coincida en Creator; si no, el cliente "Por Definir".
  - Contacto CRM: portales → el contacto del portal si está configurado (ej. Wherex → "Cliente Wherex").
    Clientes directos (Komatsu, ENAMI, ...) → la persona que firma el correo: se busca por correo en
    CRM y, si no existe, se crea (CREAR_CONTACTOS_CRM=off lo evita). Si no, el contacto "Por Definir".
  - Cliente: el de Creator más parecido al nombre de la empresa (no el primero que coincida).
  - Numero de Licitacion: Wherex/Senegocia → número del ID de proceso (LIC-4674 → 4674).
    Codelco (SAP Ariba) → número del evento (6001102591_SA01_... → 6001102591), no el Doc.
    Si no existe en el formulario de números, se crea.
  - Notas: los productos solicitados, uno por línea, y al final el link que abre el proceso
    en la plataforma (el botón "Más detalles aquí" / "Click Here" del correo).
  - Propietario: LICITACION_PROPIETARIO (ej. "Agente IA").  Asignado a: por tipo de portal, con
    cupo diario de 60 productos por persona (ver "ASIGNACIÓN POR TIPO"); sin
    ASIGNACION_POR_TIPO=on queda LICITACION_ASIGNADO.  Cantidad: la del correo (1 si no viene).  Productos: GENERICO.
    (Así se activa la cadena: análisis → identificación de producto → proveedores.)

Variables de entorno:
  CREAR_LICITACIONES=on
  CREATOR_CLIENT_ID, CREATOR_CLIENT_SECRET, CREATOR_REFRESH_TOKEN
      (scopes: ZohoCreator.form.CREATE, ZohoCreator.report.READ, ZohoCreator.meta.form.READ)
  CREATOR_OWNER=selecspa  CREATOR_APP=selec
  CREATOR_FORM_LICITACION=Licitaci_n  CREATOR_REPORT_LICITACION=Licitaci_n_Report
  CREATOR_REPORT_CLIENTES=Clientes_Report
  CLIENTES_POR_DOMINIO="tgn.cl=TERMINAL GRANELES DEL NORTE S.A."  (cliente fijo según el dominio del correo)
  CREATOR_CLIENTE_POR_DEFINIR_ID (opcional) ID del cliente "Por Definir"; si no está, se busca por nombre
  CRM_CONTACTO_POR_DEFINIR_ID    ID del contacto "Por Definir" en Zoho CRM (por defecto 4358923000100932002)
  CRM_CONTACTO_WHEREX_ID         (opcional) ID del contacto "Cliente Wherex" en Zoho CRM.
      Sirve para cualquier portal: CRM_CONTACTO_SENEGOCIA_ID, CRM_CONTACTO_CODELCO_ID, etc.
  CREATOR_REPORT_NUMERO_LIC=Numeros_Licitaciones_report  (por defecto) reporte de los números
  CREATOR_FORM_NUMERO_LIC  (opcional) se deduce del reporte: Numeros_Licitaciones
  CREATOR_CAMPO_NUMERO_LIC (opcional) se detecta leyendo un registro del reporte
  CREATOR_LOOKUP_NUMERO_LIC      (opcional) link name del lookup en Licitación; si no está,
      se busca por la etiqueta "Numero de Licitacion".
  CORREO_ADJUNTAR_EML  remitentes cuyo correo se adjunta como .eml en el campo "Archivos" de la
      Licitación (por defecto global.komatsu,enami.cl,corrupac.cl,tgn.cl). Vacío = no adjunta.
  CREATOR_CAMPO_ARCHIVOS=Archivos   EML_MAX_MB=5
      Si el correo pesa más de EML_MAX_MB, se adjunta una versión sin los adjuntos; si aun así
      pesa más, no se adjunta. En ningún caso se deja de crear la licitación.
      Requiere el scope ZohoCreator.report.CREATE en el token de Creator. La subida usa
      skip_workflow=["form_workflow"]: sin eso, el "Al validar" de Licitación la rechaza.
  LICITACION_ASIGNADO=Luis Hurtado      (campo "Asignado a": quien trabaja la licitación)
  LICITACION_PROPIETARIO=Agente IA      (opcional, campo "Propietario de negocio": el alias del agente,
      para medir sus licitaciones. Tiene que existir como opción en Creator. Sin la variable,
      el propietario es el mismo que LICITACION_ASIGNADO)
  PROPIETARIO_POR_PORTAL="Industrias=Carolina Salazar"  (propietario fijo por tipo/portal; tiene prioridad
      sobre LICITACION_PROPIETARIO. Varios: "Industrias=Carolina Salazar,Codelco=Luis Hurtado". Vacío = desactivado)
  ASIGNACION_POR_TIPO=on  ASIGNACION_INICIALES  ASIGNACION_MAX=60  ASIGNACION_REGLAS (ver abajo)
  ASIGNACION_MUCHOS_PRODUCTOS=15  ASIGNADO_MUCHOS_PRODUCTOS=Luis Hurtado
      (licitaciones con 15 productos o más se asignan a esa persona, en cualquier portal; 0 = desactivado)
  LUGAR_ENTREGA_DEFECTO=Santiago
  FECHA_INDUSTRIAS=on  (ENAMI/Komatsu/Corrupac/TGN: si el correo o el PDF trae fecha límite se usa esa;
      si no, llegada del correo + PLAZO_INDUSTRIAS_HORAS (24) h hábiles; off = solo la fecha del correo)
  FECHA_DEL_CORREO_REMITENTES=coupahost.com  (Industrias que sí usan la fecha del correo, ej. Glencore por Coupa)
  MODIFICAR_DESDE_INVITACION=on  (si llega otra vez una invitación con otra fecha de cierre, se actualiza;
      ver "MODIFICACIONES DE UNA LICITACIÓN YA CREADA". Requiere el scope ZohoCreator.report.UPDATE)
  GEN_ID=4710567000001934003
"""

import html
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from urllib.parse import quote


from agente.correo import CHILE_TZ, _pedir, log

TIPOS_QUE_CREAN = {"invitacion_licitacion", "solicitud_cotizacion"}

# Plataforma detectada -> opción de "Tipo Cliente" (Portal) en Creator
PORTALES = {"wherex": "Wherex", "senegocia": "Senegocia", "ariba": "Codelco", "codelco": "Codelco"}

MESES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SUFIJOS = r"\b(ltda|limitada|spa|s\.?a\.?|s\.?p\.?a\.?|eirl|y cia|cia|chile)\b"

_token = {"valor": None, "expira": 0.0}


# =========================================================
# CREATOR
# =========================================================

def _env(nombre, defecto=None):
    valor = os.getenv(nombre, defecto)
    if valor in (None, ""):
        raise RuntimeError(f"Falta la variable {nombre}")
    return valor


def _access_token():
    if _token["valor"] and time.time() < _token["expira"] - 60:
        return _token["valor"]
    resp = _pedir(
        "POST",
        "https://accounts.zoho.com/oauth/v2/token",
        params={
            "grant_type": "refresh_token",
            "client_id": _env("CREATOR_CLIENT_ID"),
            "client_secret": _env("CREATOR_CLIENT_SECRET"),
            "refresh_token": _env("CREATOR_REFRESH_TOKEN"),
        },
    )
    datos = resp.json()
    if "access_token" not in datos:
        raise RuntimeError(f"Zoho OAuth (Creator): {datos.get('error', resp.status_code)}")
    _token["valor"] = datos["access_token"]
    _token["expira"] = time.time() + int(datos.get("expires_in", 3600))
    return _token["valor"]


def _creator(metodo, ruta, params=None, json=None):
    url = (f"https://www.zohoapis.com/creator/v2.1/data/"
           f"{os.getenv('CREATOR_OWNER', 'selecspa')}/{os.getenv('CREATOR_APP', 'selec')}/{ruta}")
    if metodo == "GET":
        if ruta.rstrip("/").split("/")[-1].isdigit():
            # Un registro por ID (report/X/123): Creator rechaza max_records con 401 / code 1060
            params = {"field_config": "all", **{k: v for k, v in (params or {}).items() if k != "max_records"}}
        else:
            params = {"field_config": "all", "max_records": 200, **(params or {})}
    resp = _pedir(metodo, url, headers={"Authorization": f"Zoho-oauthtoken {_access_token()}"},
                  params=params, json=json)
    try:
        cuerpo = resp.json()
    except ValueError:
        cuerpo = {"raw": resp.text[:300]}
    return resp.status_code, cuerpo


def _esc(v):
    return v.replace("\\", "\\\\").replace('"', '\\"')


# =========================================================
# UTILIDADES
# =========================================================

def _normalizar(nombre):
    n = unicodedata.normalize("NFKD", nombre or "")
    n = "".join(c for c in n if not unicodedata.combining(c)).lower()
    n = re.sub(SUFIJOS, " ", n)
    return re.sub(r"[^a-z0-9]", "", n)


def _portal(plataforma, remitente):
    texto = f"{plataforma} {remitente}".lower()
    for clave, valor in PORTALES.items():
        if clave in texto:
            return valor
    return "Industrias"


def _fecha_creator(fecha_txt):
    """'27-10-2026 16:00' -> datetime. None si no se puede leer."""
    m = re.search(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})(?:\s+(\d{1,2}):(\d{2}))?", fecha_txt or "")
    if not m:
        return None
    dia, mes, anio = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hora, minuto = int(m.group(4) or 0), int(m.group(5) or 0)
    try:
        dt = datetime(anio, mes, dia, hora, minuto)
    except ValueError:
        return None
    return dt


def _texto_fecha(dt):
    return f"{dt.day:02d}-{MESES[dt.month - 1]}-{dt.year} {dt.hour:02d}:{dt.minute:02d}"


_campos = {"lista": None}


def campos_licitacion():
    """Campos del formulario Licitación (API de metadatos), leídos una sola vez."""
    if _campos["lista"] is None:
        url = (f"https://www.zohoapis.com/creator/v2.1/meta/"
               f"{os.getenv('CREATOR_OWNER', 'selecspa')}/{os.getenv('CREATOR_APP', 'selec')}"
               f"/form/{os.getenv('CREATOR_FORM_LICITACION', 'Licitaci_n')}/fields")
        resp = _pedir("GET", url, headers={"Authorization": f"Zoho-oauthtoken {_access_token()}"})
        if resp.status_code == 200:
            _campos["lista"] = resp.json().get("fields", [])
        else:
            log(f"No se pudieron leer los campos de Licitación: {resp.status_code} {resp.text[:200]}")
            return []
    return _campos["lista"]


def opciones_lugar_entrega():
    for campo in campos_licitacion():
        if campo.get("link_name") == "Lugar_de_entrega":
            return [c.get("value") for c in campo.get("choices") or [] if c.get("value")]
    return []


def elegir_lugar(lugar_correo):
    """Devuelve (opción válida, ¿se usó el valor por defecto?)."""
    defecto = os.getenv("LUGAR_ENTREGA_DEFECTO", "Santiago")
    buscado = _normalizar(lugar_correo)
    if buscado:
        for opcion in opciones_lugar_entrega():
            normal = _normalizar(opcion)
            if normal and (normal == buscado or normal in buscado or buscado in normal):
                return opcion, False
    return defecto, True


# =========================================================
# BÚSQUEDAS
# =========================================================

def licitacion_existente(id_proceso):
    """
    ID de la licitación que ya tiene este ID de proceso en el Nombre de Trato, o None.

    El reporte Licitaci_n_Report no devuelve el campo Nombre_de_Trato por la API,
    así que la coincidencia exacta se resuelve en el criterio: el ID seguido de un
    espacio o un guion ("LIC-4681 - Walmart..."), para no confundir LIC-4681 con LIC-46810.

    Si Creator responde con error, se lanza la excepción: es mejor no crear (y avisar)
    que crear una licitación duplicada por no haber podido revisar.
    """
    id_esc = _esc(id_proceso)
    criterio = (f'(Nombre_de_Trato.contains("{id_esc} ") || Nombre_de_Trato.contains("{id_esc}-")'
                f' || Nombre_de_Trato == "{id_esc}")')
    status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}",
                             params={"criteria": criterio})
    if datos.get("code") in (3100, 9280):  # "No records found": no hay coincidencias
        return None
    if status != 200 or datos.get("code") not in (None, 3000):
        raise RuntimeError(f"no se pudo revisar duplicados en Creator ({status}): {str(datos)[:300]}")
    for f in datos.get("data") or []:
        nombre = f.get("Nombre_de_Trato")
        # Si el reporte llegara a incluir el campo, se valida además el ID completo
        if nombre is None or re.search(rf"(^|\s){re.escape(id_proceso)}(\s|$|-)", nombre):
            return f.get("ID")
    return None


def diagnostico_busqueda(id_proceso):
    """Resultado de la búsqueda de duplicados para un ID de proceso (para revisar el control)."""
    reporte = os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')
    try:
        encontrado = licitacion_existente(id_proceso)
        return {"reporte": reporte, "id_proceso": id_proceso,
                "existe": bool(encontrado), "id_licitacion": encontrado}
    except Exception as e:
        return {"reporte": reporte, "id_proceso": id_proceso, "error": str(e)[:400]}


def _parecido(a, b):
    """0 a 1: 1 si son iguales; si uno contiene al otro, largo del menor / largo del mayor."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return min(len(a), len(b)) / max(len(a), len(b))
    return 0.0


DOMINIOS_GENERICOS = {"gmail", "hotmail", "outlook", "yahoo", "live", "icloud", "selec", "ariba",
                      "ansmtp", "wherex", "senegocia", "global", "mail", "correo", "com", "cl"}


def pistas_cliente(empresa, *correos):
    """
    Nombres cortos que suelen ser el cliente en Creator:
      - siglas entre paréntesis: "Empresa Nacional de Minería (ENAMI) - Planta Vallenar" -> ENAMI
      - el dominio del correo: fmilla@enami.cl -> ENAMI; x@global.komatsu -> KOMATSU
    """
    pistas = re.findall(r"\(([A-Za-zÁÉÍÓÚÑ0-9&.\- ]{2,20})\)", empresa or "")
    for correo in correos:
        dominio = (correo or "").split("@")[-1].lower() if "@" in (correo or "") else ""
        for parte in dominio.split("."):
            if len(parte) >= 3 and parte not in DOMINIOS_GENERICOS:
                pistas.append(parte)
    return list(dict.fromkeys(p.strip() for p in pistas if p.strip()))


def buscar_cliente(empresa, pistas=()):
    """
    Cliente de Creator más parecido al nombre de la empresa compradora.
    Antes se tomaba el primero que contuviera el nombre: "Komatsu Cummins Chile Ltda."
    quedaba como "KOMATSU CHILE S.A" aunque existiera "Komatsu Cummins". Ahora se comparan
    todos los candidatos y gana el más parecido (igual > más largo en común).
    """
    clave = _normalizar(empresa)
    palabras = [w for w in re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñ0-9]{3,}", empresa or "")
                if not re.fullmatch(SUFIJOS, w.lower())]
    pistas = [p for p in (pistas or []) if p]
    if clave and (palabras or pistas):
        candidatos = {}
        # Primero las pistas (siglas y dominio), luego las 2 primeras palabras: "Komatsu", "Cummins"
        for palabra in list(dict.fromkeys(pistas + palabras[:2])):
            status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_CLIENTES', 'Clientes_Report')}",
                                     params={"criteria": f'(Nombre_de_Cuenta.contains("{_esc(palabra)}"))'})
            if status == 200:
                for f in datos.get("data") or []:
                    candidatos[f["ID"]] = f.get("Nombre_de_Cuenta") or ""
        claves_pista = {_normalizar(p) for p in pistas}

        def puntaje(nombre):
            n = _normalizar(nombre)
            # El cliente se llama igual que la sigla o el dominio (ej. "ENAMI"): coincidencia fuerte
            if n in claves_pista:
                return 0.95
            return _parecido(clave, n)
        puntajes = sorted(((puntaje(n), n, i) for i, n in candidatos.items()), reverse=True)
        if puntajes and puntajes[0][0] > 0:
            mejor = puntajes[0]
            if len(puntajes) > 1:
                log(f"cliente '{empresa}': " + ", ".join(f"{n} ({p:.2f})" for p, n, _ in puntajes[:4]))
            return mejor[2], mejor[1]
    return cliente_por_definir(), "Por Definir"


def normalizar_rut(texto):
    """'96.843.140-4' / '96843140-4' / '968431404' -> '96843140-4' ('' si no parece RUT)."""
    t = re.sub(r"[^0-9kK]", "", str(texto or "")).upper()
    if len(t) < 7 or not t[:-1].isdigit():
        return ""
    return f"{t[:-1]}-{t[-1]}"


PATRON_RUT = re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b")


def buscar_cliente_por_rut(rut):
    """
    (id, nombre) del cliente de Creator con ese RUT en "Código de facturación", o None.
    El RUT puede estar guardado con o sin puntos: se busca por el número y se valida completo.
    """
    rut_n = normalizar_rut(rut)
    if not rut_n:
        return None
    campo = os.getenv("CREATOR_CAMPO_RUT_CLIENTE", "C_digo_de_facturaci_n")
    cuerpo = rut_n.split("-")[0]
    con_puntos = f"{int(cuerpo):,}".replace(",", ".")
    criterio = f'({campo}.contains("{cuerpo}") || {campo}.contains("{con_puntos}"))'
    try:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_CLIENTES', 'Clientes_Report')}",
                                 params={"criteria": criterio})
    except Exception as e:
        log(f"no se pudo buscar el cliente por RUT {rut_n}: {e}")
        return None
    if status != 200 or datos.get("code") not in (None, 3000):
        if datos.get("code") not in (3100, 9280):
            log(f"no se pudo buscar el cliente por RUT {rut_n} ({status}): {str(datos)[:200]}")
        return None
    for f in datos.get("data") or []:
        if normalizar_rut(_valor(f.get(campo))) == rut_n:
            return f.get("ID"), f.get("Nombre_de_Cuenta") or rut_n
    return None


def cliente_a_cotizar(analisis, m):
    """
    Cuando el comprador pide cotizar a OTRA razón social (ej. Komatsu -> "Distribuidora Cummins Chile S.A.
    RUT 96.843.140-4"): (id, nombre, aviso). Se busca primero por RUT y luego por nombre.
    (None, None, "") si el correo no pide otra razón social.
    """
    empresa = (analisis.get("empresa_a_cotizar") or "").strip()
    rut = normalizar_rut(analisis.get("rut_a_cotizar"))
    if not rut and empresa:
        # Respaldo: un RUT escrito cerca del nombre de la empresa en el cuerpo
        cuerpo = m.get("cuerpo") or ""
        pos = cuerpo.lower().find(empresa.lower()[:20])
        zona = cuerpo[pos:pos + 200] if pos >= 0 else ""
        encontrado = PATRON_RUT.search(zona)
        rut = normalizar_rut(encontrado.group(0)) if encontrado else ""
    if not empresa and not rut:
        return None, None, ""
    if rut:
        por_rut = buscar_cliente_por_rut(rut)
        if por_rut:
            return por_rut[0], por_rut[1], ""
    if empresa:
        cid, nombre = buscar_cliente(empresa)
        if nombre != "Por Definir" and _parecido(_normalizar(empresa), _normalizar(nombre)) >= 0.8:
            return cid, nombre, (f"se pide cotizar a '{empresa}' (RUT {rut}): el RUT no está en Creator, "
                                 f"se usó el cliente '{nombre}' por nombre" if rut else "")
    return None, None, (f"se pide cotizar a '{empresa or 'otra empresa'}' (RUT {rut or 'no indicado'}), "
                        f"pero no existe en Clientes de Creator: créalo y cambia la cuenta")


# Clientes fijos por dominio del correo: si el remitente (o el contacto del correo reenviado)
# es de ese dominio, la cuenta es siempre ese cliente, sin buscar por parecido.
# CLIENTES_POR_DOMINIO="tgn.cl=TERMINAL GRANELES DEL NORTE S.A.;otro.cl=OTRO CLIENTE" reemplaza la lista.
CLIENTES_POR_DOMINIO_DEFECTO = "tgn.cl=TERMINAL GRANELES DEL NORTE S.A."
_clientes_dominio_cache = {}


def _clientes_por_dominio():
    texto = os.getenv("CLIENTES_POR_DOMINIO") or CLIENTES_POR_DOMINIO_DEFECTO
    return {d.strip().lower().lstrip("@"): n.strip() for d, n in
            (par.split("=", 1) for par in texto.split(";") if "=" in par) if d.strip() and n.strip()}


def cliente_por_dominio(*correos):
    """(id, nombre) del cliente fijo para el dominio de alguno de los correos, o None."""
    mapa = _clientes_por_dominio()
    for correo in correos:
        correo = (correo or "").lower()
        if "@" not in correo:
            continue
        dominio = correo.rsplit("@", 1)[-1].strip(" >")
        for dom, nombre in mapa.items():
            if dominio == dom or dominio.endswith("." + dom):
                if nombre not in _clientes_dominio_cache:
                    status, datos = _creator(
                        "GET", f"report/{os.getenv('CREATOR_REPORT_CLIENTES', 'Clientes_Report')}",
                        params={"criteria": f'(Nombre_de_Cuenta == "{_esc(nombre)}")'})
                    filas = (datos.get("data") or []) if status == 200 else []
                    if filas:
                        _clientes_dominio_cache[nombre] = (filas[0]["ID"], filas[0].get("Nombre_de_Cuenta") or nombre)
                    else:
                        # Sin coincidencia exacta: el más parecido a ese nombre
                        cid, cnom = buscar_cliente(nombre)
                        if cnom == "Por Definir":
                            log(f"cliente fijo '{nombre}' (dominio {dom}) no existe en Creator")
                            return None
                        _clientes_dominio_cache[nombre] = (cid, cnom)
                return _clientes_dominio_cache[nombre]
    return None


_por_definir = {"id": None}


def cliente_por_definir():
    """ID del cliente "Por Definir": de la variable o buscándolo una vez por nombre."""
    if os.getenv("CREATOR_CLIENTE_POR_DEFINIR_ID"):
        return os.environ["CREATOR_CLIENTE_POR_DEFINIR_ID"]
    if not _por_definir["id"]:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_CLIENTES', 'Clientes_Report')}",
                                 params={"criteria": '(Nombre_de_Cuenta == "Por Definir")'})
        filas = (datos.get("data") or []) if status == 200 else []
        if not filas:
            raise RuntimeError('No se encontró el cliente "Por Definir" en Creator')
        _por_definir["id"] = filas[0]["ID"]
    return _por_definir["id"]


# =========================================================
# CONTACTO, NÚMERO DE LICITACIÓN Y NOTAS
# =========================================================

CONTACTO_POR_DEFINIR = "4358923000100932002"


def contacto_por_definir():
    """ID del contacto "Por Definir" en CRM (si no hay contacto, Creator rechaza el campo)."""
    return os.getenv("CRM_CONTACTO_POR_DEFINIR_ID") or CONTACTO_POR_DEFINIR


def contacto_crm(portal):
    """Contacto del portal (CRM_CONTACTO_WHEREX_ID, ...) o, si no hay, el contacto "Por Definir"."""
    clave = re.sub(r"[^A-Z0-9]", "_", (portal or "").upper())
    return os.getenv(f"CRM_CONTACTO_{clave}_ID") or contacto_por_definir()


def _crm(metodo, ruta, **kwargs):
    """Llamada a Zoho CRM con las credenciales del proyecto (ZOHO_CLIENT_ID / ZOHO_REFRESH_TOKEN)."""
    from services.zoho_service import get_access_token
    token = get_access_token()
    if not token:
        raise RuntimeError("sin token de Zoho CRM")
    resp = _pedir(metodo, f"https://www.zohoapis.com/crm/v8/{ruta}",
                  headers={"Authorization": f"Zoho-oauthtoken {token}"}, **kwargs)
    if resp.status_code == 204:
        return 204, {}
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"raw": resp.text[:200]}


def _cuenta_crm(empresa):
    """ID de la cuenta de CRM más parecida al nombre de la empresa, o None."""
    clave = _normalizar(empresa)
    palabra = next((w for w in re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñ0-9]{3,}", empresa or "")
                    if not re.fullmatch(SUFIJOS, w.lower())), "")
    if not palabra:
        return None
    status, datos = _crm("GET", "Accounts/search", params={"word": palabra, "per_page": 50})
    puntajes = sorted(((_parecido(clave, _normalizar(a.get("Account_Name"))), a["id"])
                       for a in (datos.get("data") or []) if a.get("id")), reverse=True) if status == 200 else []
    return puntajes[0][1] if puntajes and puntajes[0][0] > 0 else None


def contacto_comprador(analisis, remitente, empresa):
    """
    Contacto de CRM de la persona que firma el correo (clientes directos: Komatsu, ENAMI, ...).
    Lo busca por correo en CRM; si no existe, lo crea (con su cuenta si se encuentra).
    Devuelve (id, nombre) o (None, motivo).
    """
    correo = (analisis.get("contacto_correo") or remitente or "").strip().lower()
    if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", correo):
        return None, "sin correo del comprador"
    nombre = " ".join((analisis.get("contacto_nombre") or "").split())
    if not nombre:  # v.gonzalez@... -> "V Gonzalez"
        nombre = " ".join(p.capitalize() for p in re.split(r"[._-]+", correo.split("@")[0]) if p)

    status, datos = _crm("GET", "Contacts/search", params={"email": correo})
    if status == 200 and (datos.get("data") or []):
        c = datos["data"][0]
        return c["id"], (c.get("Full_Name") or nombre)
    if status not in (200, 204):
        return None, f"no se pudo buscar el contacto en CRM ({status}): {str(datos)[:150]}"
    if os.getenv("CREAR_CONTACTOS_CRM", "on").lower() == "off":
        return None, f"el contacto {correo} no existe en CRM"

    # Nombres chilenos: los 2 últimos son apellidos ("Vanessa Esther | Gonzalez Leon")
    partes = nombre.split()
    corte = len(partes) - 2 if len(partes) >= 4 else 1  # 3 palabras: "Vanessa | Gonzalez Leon"
    registro = {
        "First_Name": " ".join(partes[:corte])[:40] if len(partes) > 1 else "",
        "Last_Name": (" ".join(partes[corte:]) if len(partes) > 1 else (partes[0] if partes else correo.split("@")[0]))[:80],
        "Email": correo,
        "Description": "Creado por el agente de correos (licitaciones).",
    }
    telefono = str(analisis.get("contacto_telefono") or "").strip()
    if telefono and "000000" not in re.sub(r"\D", "", telefono):  # firmas con "+56 2 0000 0000"
        registro["Phone"] = telefono[:30]
    if analisis.get("contacto_cargo"):
        registro["Title"] = str(analisis["contacto_cargo"])[:100]
    try:
        cuenta = _cuenta_crm(empresa)
        if cuenta:
            registro["Account_Name"] = {"id": cuenta}
    except Exception as e:
        log(f"no se pudo buscar la cuenta '{empresa}' en CRM: {e}")
    status, resp = _crm("POST", "Contacts", json={"data": [registro]})
    fila = (resp.get("data") or [{}])[0] if isinstance(resp.get("data"), list) else {}
    if status in (200, 201) and fila.get("code") == "SUCCESS":
        log(f"contacto creado en CRM: {nombre} <{correo}>")
        return fila["details"]["id"], nombre
    return None, f"no se pudo crear el contacto {correo} en CRM ({status}): {str(resp)[:150]}"


def campo_lookup_numero():
    """Link name del lookup "Numero de Licitacion" en el formulario Licitación."""
    if os.getenv("CREATOR_LOOKUP_NUMERO_LIC"):
        return os.environ["CREATOR_LOOKUP_NUMERO_LIC"]
    campos = campos_licitacion()
    # La API de metadatos devuelve la etiqueta como "display_name" (según versión, "display_label")
    for campo in campos:
        etiqueta = campo.get("display_name") or campo.get("display_label") or ""
        if _normalizar(etiqueta) == "numerodelicitacion":
            return campo.get("link_name")
    # Respaldo: por el link name (ej. Numero_de_Licitacion, N_mero_de_Licitaci_n)
    for campo in campos:
        nombre = _normalizar(campo.get("link_name"))
        if nombre.startswith("n") and "licit" in nombre and "mero" in nombre:
            return campo.get("link_name")
    log("campos de Licitación: " + ", ".join(
        f"{c.get('link_name')}={c.get('display_name') or c.get('display_label')}" for c in campos))
    return None


_numeros = {"campo": None}


def config_numeros():
    """(formulario, reporte, campo) donde se guardan los números de licitación."""
    report = os.getenv("CREATOR_REPORT_NUMERO_LIC", "Numeros_Licitaciones_report")
    form = os.getenv("CREATOR_FORM_NUMERO_LIC") or re.sub(r"_[Rr]eport$", "", report)
    campo = os.getenv("CREATOR_CAMPO_NUMERO_LIC") or _numeros["campo"]
    if not campo:
        # El formulario tiene un solo campo: se toma el nombre desde un registro existente
        status, datos = _creator("GET", f"report/{report}")
        filas = (datos.get("data") or []) if status == 200 else []
        if filas:
            campo = next((k for k in filas[0] if k != "ID"), None)
        if not campo:
            raise RuntimeError(f"no se pudo detectar el campo del reporte {report}: {str(datos)[:200]}")
        _numeros["campo"] = campo
        log(f"campo de números de licitación detectado: {form}.{campo}")
    return form, report, campo


PATRON_EVENTO_ARIBA = re.compile(r"(?<!\d)(\d{8,})_[A-Za-z]{2}\d{2}")


def extraer_numero(id_proceso, portal="", textos=()):
    """
    Número que va en "Numero de Licitacion".
      Codelco (SAP Ariba): número del evento, ej. "6001102591_SA01_SUM MTTO..." -> 6001102591
                           (el id_proceso suele ser el Doc2453266452, que no sirve aquí).
      Otros portales:      dígitos del ID de proceso, ej. LIC-4674 -> 4674.
    """
    if portal == "Codelco":
        for texto in textos:
            encontrado = PATRON_EVENTO_ARIBA.search(texto or "")
            if encontrado:
                return encontrado.group(1)
    encontrado = re.search(r"\d+", id_proceso or "")
    return encontrado.group() if encontrado else None


# ENAMI: el "N.º de petición de Oferta" es el número de licitación. Algunos empiezan con M (se conserva).
PATRON_PETICION_ENAMI = re.compile(
    r"petici[oó]n\s+(?:de\s+)?oferta\s*(?:n\s*[°º.o]*\s*)?[:#\-]?\s*(M?\d{5,})", re.I)


def numero_enami(analisis, m):
    """N.º de petición de Oferta de un correo de ENAMI (ej. "10028359" o "M10028359"), o None."""
    correos = " ".join(str(x or "") for x in (m.get("remitente"), analisis.get("contacto_correo"),
                                                analisis.get("empresa_compradora"), m.get("cuerpo", "")[:5000]))
    if "enami" not in correos.lower():
        return None
    candidato = (analisis.get("id_proceso") or "").strip().upper()
    if re.fullmatch(r"M?\d{5,}", candidato):
        return candidato
    for texto in (m.get("subject"), analisis.get("nombre_proceso"), m.get("cuerpo")):
        encontrado = PATRON_PETICION_ENAMI.search(texto or "")
        if encontrado:
            return encontrado.group(1).upper()
    return None


def numero_licitacion(id_proceso, portal="", textos=(), numero=None):
    """
    Devuelve (campo_lookup, ID del registro con el número) o (None, motivo).
    Si el número no existe en Numeros_Licitaciones, se crea.
    numero: si ya se sabe (ej. ENAMI "M10028359"), se usa tal cual.
    """
    lookup = campo_lookup_numero()
    if not lookup:
        return None, "no se encontró el campo 'Numero de Licitacion' en el formulario"

    numero = numero or extraer_numero(id_proceso, portal, textos)
    if not numero:
        return None, f"el ID '{id_proceso}' no tiene número"

    form, report, campo = config_numeros()

    # El campo puede ser numérico o de texto: se prueba con y sin comillas
    for criterio in (f"({campo} == {numero})", f'({campo} == "{numero}")'):
        status, datos = _creator("GET", f"report/{report}", params={"criteria": criterio})
        if status == 200 and datos.get("data"):
            return lookup, datos["data"][0]["ID"]

    status, resp = _creator("POST", f"form/{form}", json={"data": {campo: numero}})
    if status in (200, 201) and resp.get("code") == 3000:
        log(f"número de licitación {numero} creado en {form}")
        return lookup, (resp.get("data") or {}).get("ID")
    return None, f"no se pudo crear el número {numero}: {str(resp)[:300]}"


def notas_productos(items, link=""):
    """
    Productos solicitados, uno por línea, y al final el link del proceso.
    El campo Notas es texto enriquecido: salto = <br>, link = <a>.
    """
    lineas = []
    for i, it in enumerate(items or [], 1):
        partes = [it.get("descripcion") or "Sin descripción"]
        if it.get("marca"):
            partes.append(f"Marca: {it['marca']}")
        if it.get("numero_parte"):
            partes.append(f"N° parte: {it['numero_parte']}")
        if it.get("codigo"):
            partes.append(f"SKU: {it['codigo']}")
        cantidad = " ".join(x for x in (it.get("cantidad"), it.get("unidad")) if x)
        if cantidad:
            partes.append(f"Cantidad: {cantidad}")
        lineas.append(html.escape(f"{i}. " + " | ".join(partes)))
    salto = os.getenv("NOTAS_SALTO_LINEA", "<br>")
    texto = salto.join(lineas)
    if link:
        # Creator descarta el href si trae caracteres como "*" (ej. el hash de Senegocia):
        # en el href van codificados (%2A); el texto visible queda igual.
        href = html.escape(quote(link, safe=":/?#[]@!$&'()+,;=%-._~"), quote=True)
        texto += f'{salto}{salto}Link del proceso: <a href="{href}" target="_blank">{html.escape(link)}</a>'
    return texto


# =========================================================
# CORREO ORIGINAL ADJUNTO (.eml) PARA CLIENTES DIRECTOS
# =========================================================

EML_DEFECTO = "global.komatsu,enami.cl,corrupac.cl,tgn.cl"


def adjunta_eml(remitente: str) -> bool:
    """¿Este remitente está en CORREO_ADJUNTAR_EML (Komatsu, ENAMI, Corrupac, TGN)?"""
    dominio = (remitente or "").lower().split("@")[-1]
    for regla in os.getenv("CORREO_ADJUNTAR_EML", EML_DEFECTO).lower().split(","):
        regla = regla.strip().lstrip("@")
        if regla and ("@" in regla and remitente.lower() == regla
                      or dominio == regla or dominio.endswith("." + regla)):
            return True
    return False


def eml_sin_adjuntos(mime: bytes) -> bytes:
    """Versión liviana del correo: mismos encabezados y texto, sin los archivos adjuntos."""
    original = BytesParser(policy=policy.default).parsebytes(mime)
    nombres = [p.get_filename() or "sin nombre" for p in original.iter_attachments()]
    liviano = EmailMessage()
    for encabezado in ("From", "To", "Cc", "Date", "Subject", "Message-ID"):
        if original[encabezado]:
            liviano[encabezado] = str(original[encabezado])
    aviso = ("[Correo adjuntado sin sus archivos por superar el tamaño máximo. "
             f"Adjuntos originales: {', '.join(nombres) or 'ninguno'}]")
    texto = original.get_body(preferencelist=("plain",))
    html_cuerpo = original.get_body(preferencelist=("html",))
    liviano.set_content(aviso + "\n\n" + (texto.get_content() if texto else ""))
    if html_cuerpo:
        liviano.add_alternative(f"<p><i>{html.escape(aviso)}</i></p>" + html_cuerpo.get_content(), subtype="html")
    return liviano.as_bytes()


def _subir_archivo(lic_id, nombre: str, contenido: bytes, tipo: str):
    """Sube un archivo al campo "Archivos" de la Licitación. Devuelve (ok, detalle)."""
    url = (f"https://www.zohoapis.com/creator/v2.1/data/{os.getenv('CREATOR_OWNER', 'selecspa')}/"
           f"{os.getenv('CREATOR_APP', 'selec')}/report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}/"
           f"{lic_id}/{os.getenv('CREATOR_CAMPO_ARCHIVOS', 'Archivos')}/upload")
    # skip_workflow: la validación "Al validar" del formulario Licitación también se aplica a la
    # subida de archivos y responde error 3700 (aunque el archivo igual queda guardado).
    # Se salta solo para esta subida.
    resp = _pedir("POST", url, intentos=1, headers={"Authorization": f"Zoho-oauthtoken {_access_token()}"},
                  params={"skip_workflow": '["form_workflow"]'},
                  files={"file": (nombre, contenido, tipo)})
    try:
        cuerpo = resp.json()
    except ValueError:
        cuerpo = {"raw": resp.text[:200]}
    return resp.status_code == 200 and cuerpo.get("code") == 3000, f"Creator {resp.status_code} {str(cuerpo)[:200]}"


def adjuntar_correo(m: dict, lic_id, id_proceso: str) -> str:
    """
    Descarga el correo (.eml) y lo sube al campo "Archivos" de la Licitación.
    Un solo intento: si Creator responde error, el archivo puede haber quedado guardado igual
    (pasaba con la validación del formulario), así que reintentar lo duplicaría.
    Devuelve un texto con el resultado; nunca lanza excepción (la licitación ya está creada).
    """
    from agente.correo import leer_mime

    maximo = float(os.getenv("EML_MAX_MB", "5")) * 1024 * 1024
    try:
        mime = leer_mime(m["buzon"], m["id"])
        nombre = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{id_proceso or 'correo'}").strip("_")[:80] + ".eml"
        if len(mime) > maximo:
            mime = eml_sin_adjuntos(mime)
            nombre = nombre[:-4] + "_sin_adjuntos.eml"
            if len(mime) > maximo:
                return f"correo .eml no adjuntado: pesa {len(mime) / 1048576:.1f} MB aun sin adjuntos"
        ok, detalle = _subir_archivo(lic_id, nombre, mime, "message/rfc822")
        if ok:
            return f"correo adjuntado como {nombre} ({len(mime) / 1048576:.2f} MB)"
        return f"correo .eml no adjuntado (revisar si quedó en Archivos): {detalle}"
    except Exception as e:
        return f"correo .eml no adjuntado: {type(e).__name__}: {str(e)[:200]}"


# =========================================================
# NOMBRE DE TRATO POR TIPO
# =========================================================

PORTALES_CON_NUMERO = ("Codelco", "Wherex", "Senegocia")
REF_NOTAS = "Ref. correo"


# =========================================================
# AVISO POR CORREO AL ASIGNADO (particulares)
# =========================================================
# AVISO_ASIGNADO="Joaquin Gonzalez=joaquin@selec.cl"  (varias personas separadas por coma)
# AVISO_ASIGNADO_PORTALES="Industrias"                 (tipos que avisan)
# Solo lo envía el agente al crear la licitación: los cambios manuales en Creator no avisan.

def _destinos_aviso() -> dict:
    destinos = {}
    for par in os.getenv("AVISO_ASIGNADO", "Joaquin Gonzalez=joaquin@selec.cl").split(","):
        if "=" in par:
            nombre, correo = par.split("=", 1)
            if nombre.strip() and correo.strip():
                destinos[_normalizar_nombre(nombre)] = correo.strip()
    return destinos


def _normalizar_nombre(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(texto.lower().split())


def avisar_asignado(m: dict, lic_id, datos: dict, items: list[dict], cliente: str, cierre) -> str:
    """
    Envía un correo al asignado (si está en AVISO_ASIGNADO y el tipo está en AVISO_ASIGNADO_PORTALES)
    con los datos de la licitación y el correo original adjunto.
    Devuelve un texto con el resultado; nunca lanza excepción (la licitación ya está creada).
    """
    import base64
    from agente.correo import _graph, leer_mime

    portales = {p.strip().lower() for p in os.getenv("AVISO_ASIGNADO_PORTALES", "Industrias").split(",") if p.strip()}
    if (datos.get("Portal") or "").lower() not in portales:
        return ""
    destino = _destinos_aviso().get(_normalizar_nombre(datos.get("Asignado_a")))
    if not destino:
        return ""

    try:
        nombre = datos.get("Nombre_de_Trato") or "(sin nombre)"
        esc = html.escape
        filas = "".join(
            f"<li>{esc((it.get('descripcion') or 'Sin descripción')[:150])}"
            f"{' — Cant: ' + esc(str(it.get('cantidad'))) if it.get('cantidad') else ''}</li>"
            for it in items[:20])
        if len(items) > 20:
            filas += f"<li>… y {len(items) - 20} más</li>"
        url_creator = os.getenv("AVISO_URL_CREATOR",
                                "https://creatorapp.zoho.com/selecspa/selec#Form:Licitaci_n?recLinkID=")
        link_creator = f"{url_creator}{lic_id}&viewLinkName=Licitaci_n_Report" if lic_id else ""
        fila = "<tr><td style='padding:4px 12px 4px 0'><b>{}</b></td><td>{}</td></tr>"
        tabla = "".join(fila.format(k, esc(str(v))) for k, v in [
            ("Nombre", nombre),
            ("Cliente", cliente or "-"),
            ("Fecha límite oferta", cierre.strftime("%d-%m-%Y %H:%M") if cierre else "-"),
            ("Productos", len(items)),
            ("Correo de", m.get("remitente") or "-"),
            ("Asunto", m.get("subject") or "-"),
        ])
        cuerpo = (
            "<div style='font-family:Arial;font-size:13px'>"
            f"<p>Hola {esc(datos['Asignado_a'].split()[0])},</p>"
            "<p>El agente registró un particular y te lo asignó:</p>"
            f"<table style='border-collapse:collapse;font-size:13px'>{tabla}</table>"
            f"<ul>{filas}</ul>"
            + (f"<p><a href='{esc(link_creator)}'>Abrir la licitación en Creator</a></p>" if link_creator else "")
            + "<p>Se adjunta el correo original.</p></div>"
        )
        mensaje = {
            "subject": f"Nuevo particular asignado: {nombre}"[:250],
            "body": {"contentType": "HTML", "content": cuerpo},
            "toRecipients": [{"emailAddress": {"address": destino}}],
        }

        # Correo original adjunto (.eml); si pesa mucho, sin sus adjuntos; si aún pesa, no se adjunta
        nota_adjunto = ""
        try:
            maximo = float(os.getenv("AVISO_ADJUNTO_MAX_MB", "3")) * 1024 * 1024
            mime = leer_mime(m["buzon"], m["id"])
            if len(mime) > maximo:
                mime = eml_sin_adjuntos(mime)
            if len(mime) <= maximo:
                mensaje["attachments"] = [{
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": "correo_original.eml",
                    "contentType": "message/rfc822",
                    "contentBytes": base64.b64encode(mime).decode(),
                }]
            else:
                nota_adjunto = " (sin el correo adjunto: pesa demasiado)"
        except Exception as e:
            nota_adjunto = f" (sin el correo adjunto: {type(e).__name__})"

        remitente = os.getenv("AVISO_REMITENTE") or m["buzon"]
        _graph("POST", f"/users/{remitente}/sendMail",
               json={"message": mensaje, "saveToSentItems": True})
        return f"aviso enviado a {destino}{nota_adjunto}"
    except Exception as e:
        return f"aviso a {destino} no enviado: {type(e).__name__}: {str(e)[:200]}"


def resumen_productos(analisis, items):
    """Lo que solicitan, en pocas palabras (ej. "Cables y terminales"), para Industrias."""
    texto = " ".join((analisis.get("resumen_productos") or "").split()).strip(" .")
    if not texto:  # respaldo: las primeras palabras de los primeros productos
        texto = ", ".join(" ".join((it.get("descripcion") or "").split()[:3]) for it in items[:2]).strip(", ")
    texto = texto or "Solicitud de cotización"
    return (texto[0].upper() + texto[1:])[:120]


def nombre_trato(portal, id_proceso, analisis, items, m):
    """
    (nombre, claves para buscar duplicados).
      Codelco / Wherex / Senegocia: "LIC-<número de licitación>".
      Industrias: lo que solicitan (ej. "Cables y terminales").
    Las claves incluyen el formato anterior ("<ID> - Empresa") para no duplicar las ya creadas.
    """
    if portal in PORTALES_CON_NUMERO:
        numero = extraer_numero(id_proceso, portal, (analisis.get("nombre_proceso"), m.get("subject"), id_proceso))
        if numero:
            nombre = f"LIC-{numero}"
            return nombre, list(dict.fromkeys([nombre, id_proceso]))
        empresa = (analisis.get("empresa_compradora") or "").strip()
        return f"{id_proceso} - {empresa or 'Comprador por definir'}"[:250], [id_proceso]
    return resumen_productos(analisis, items), [id_proceso]


def industria_existente(id_proceso):
    """Industrias: el nombre no lleva el ID, se busca la referencia que queda al final de las Notas."""
    criterio = f'(Notas.contains("{_esc(REF_NOTAS)}: {_esc(id_proceso)}"))'
    try:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}",
                                 params={"criteria": criterio})
    except Exception as e:
        log(f"no se pudo revisar duplicados de {id_proceso} por Notas: {e}")
        return None
    if status == 200 and datos.get("code") in (None, 3000):
        filas = datos.get("data") or []
        return filas[0].get("ID") if filas else None
    if datos.get("code") not in (3100, 9280):
        log(f"no se pudo revisar duplicados de {id_proceso} por Notas ({status}): {str(datos)[:200]}")
    return None


def industrias_existentes(id_proceso):
    """Industrias: TODAS las licitaciones con esta referencia en las Notas (puede haber varias con el
    mismo número, ej. Komatsu pide distintas posiciones de una misma SP en correos separados)."""
    criterio = f'(Notas.contains("{_esc(REF_NOTAS)}: {_esc(id_proceso)}"))'
    try:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}",
                                 params={"criteria": criterio})
    except Exception as e:
        log(f"no se pudo revisar duplicados de {id_proceso} por Notas: {e}")
        return []
    if status == 200 and datos.get("code") in (None, 3000):
        return [f.get("ID") for f in (datos.get("data") or []) if f.get("ID")]
    if datos.get("code") not in (3100, 9280):
        log(f"no se pudo revisar duplicados de {id_proceso} por Notas ({status}): {str(datos)[:200]}")
    return []


_PALABRAS_VACIAS = {"de", "del", "la", "el", "los", "las", "para", "con", "en", "y", "sku", "comprador", "un", "una"}


def _tokens(texto):
    """Palabras normalizadas (sin tildes, minúsculas, solo letras/números) de 2 o más caracteres."""
    n = unicodedata.normalize("NFKD", str(texto or ""))
    n = "".join(c for c in n if not unicodedata.combining(c)).lower()
    return {t for t in re.findall(r"[a-z0-9]+", n) if len(t) >= 2 and t not in _PALABRAS_VACIAS}


def productos_de_licitacion(lic_id):
    """Lista de conjuntos de palabras (descripción + N° de parte) de cada producto, o None si no se pudo leer."""
    reporte = os.getenv("CREATOR_REPORT_LICITACION", "Licitaci_n_Report")
    try:
        status, datos = _creator("GET", f"report/{reporte}/{lic_id}")
    except Exception as e:
        log(f"no se pudieron leer los productos de la licitación {lic_id}: {e}")
        return None
    registro = datos.get("data") if status == 200 else None
    filas = registro.get("Listado_de_productos") if isinstance(registro, dict) else None
    if not isinstance(filas, list):
        return None
    productos = []
    for f in filas:
        if isinstance(f, dict):
            texto = " ".join(str(_valor(f.get(c)) or "") for c in ("Descripcion", "Numero_de_parte", "display_value"))
        else:
            texto = str(f)
        productos.append(_tokens(texto))
    return productos


def _codigos(tokens, ignorar=()):
    """Palabras con forma de código de producto (ej. lr9f5367, 3rv20214, 1234567): letras+números de 5 o más
    caracteres, o solo números de 6 o más. Se ignoran las que son el número de la solicitud."""
    ign = {str(i).lower() for i in ignorar if i}
    return {t for t in tokens
            if t not in ign and ((len(t) >= 5 and re.search(r"[a-z]", t) and re.search(r"\d", t))
                                 or (t.isdigit() and len(t) >= 6))}


def mismos_productos(existentes, items, ignorar=()):
    """
    ¿Los productos del correo son los de una licitación ya creada?
    Un ítem coincide con un producto existente si:
      - comparten un código de producto (N° de parte / modelo, ej. LR9F5367), aunque una descripción sea
        larga y la otra solo el código; o
      - comparten al menos el 60 % de sus palabras (descripción + N° de parte).
    Se considera la misma solicitud si coincide la mitad o más de los ítems.
    `ignorar`: números de la solicitud (no cuentan como código de producto).
    """
    if not items:
        return True
    if not existentes:
        return False
    umbral = float(os.getenv("DUPLICADO_SIMILITUD", "0.6"))
    ign = set()
    for i in ignorar:
        ign |= _tokens(i)
    coinciden = 0
    for it in items:
        nuevo = _tokens(f"{it.get('descripcion') or ''} {it.get('numero_parte') or ''} {it.get('codigo') or ''}")
        if not nuevo:
            continue
        cod_nuevo = _codigos(nuevo, ign)
        for ex in existentes:
            if not ex:
                continue
            if (cod_nuevo & _codigos(ex, ign)) or len(nuevo & ex) / len(nuevo | ex) >= umbral:
                coinciden += 1
                break
    return coinciden * 2 >= len(items)


def cliente_codelco():
    """Codelco: la cuenta es siempre CODELCO (el cliente de Creator más parecido a ese nombre)."""
    return buscar_cliente(os.getenv("CREATOR_CLIENTE_CODELCO", "CODELCO"))


CORREOS_GENERICOS = re.compile(r"(ariba\.com|no-?reply|noreply|notificacion|notification|mailer)", re.I)


def contacto_codelco(analisis, m):
    """
    Codelco: el comprador que aparece en el "De:" del correo (o el que detecta el análisis).
      1. Por correo (si no es un correo genérico de Ariba): se busca en CRM y, si no está, se crea.
      2. Si solo hay nombre: se busca por nombre en CRM.
    Devuelve (id, nombre) o (None, motivo) -> "Por Definir".
    """
    datos = dict(analisis)
    correo = (analisis.get("contacto_correo") or "").strip().lower()
    if not correo or CORREOS_GENERICOS.search(correo):
        remitente = (m.get("remitente") or "").lower()
        correo = "" if CORREOS_GENERICOS.search(remitente) else remitente
    datos["contacto_correo"] = correo
    nombre = " ".join((analisis.get("contacto_nombre") or m.get("remitente_nombre") or "").split())
    # "Codelco - Juan Pérez" / "Juan Pérez via SAP Business Network" -> "Juan Pérez"
    nombre = re.sub(r"(?i)\b(via|vía)\b.*$|^\s*codelco\b[\s\-–:|]*|\bsap\b.*$", "", nombre).strip(" -–|:")
    datos["contacto_nombre"] = nombre

    if correo:
        return contacto_comprador(datos, correo, "CODELCO")
    if len(nombre.split()) >= 2:
        status, resp = _crm("GET", "Contacts/search", params={"word": nombre, "per_page": 10})
        clave = _normalizar(nombre)
        for c in (resp.get("data") or []) if status == 200 else []:
            if _normalizar(c.get("Full_Name")) == clave:
                return c["id"], c.get("Full_Name")
        return None, f"el comprador '{nombre}' no está en CRM y el correo no trae su dirección"
    return None, "el correo no trae el nombre ni el correo del comprador"


_contactos_portal = {}


def contacto_portal(portal):
    """
    Contacto genérico del portal ("Cliente Senegocia", "Cliente Wherex"):
    CRM_CONTACTO_<PORTAL>_ID o, si no está, se busca una vez en CRM por el nombre
    (CRM_CONTACTO_<PORTAL>_NOMBRE, por defecto "Cliente <Portal>"). Si no: "Por Definir".
    """
    clave = re.sub(r"[^A-Z0-9]", "_", (portal or "").upper())
    if os.getenv(f"CRM_CONTACTO_{clave}_ID"):
        return os.environ[f"CRM_CONTACTO_{clave}_ID"], "variable"
    if portal not in _contactos_portal:
        nombre = os.getenv(f"CRM_CONTACTO_{clave}_NOMBRE", f"Cliente {portal}")
        encontrado = None
        try:
            status, resp = _crm("GET", "Contacts/search", params={"word": nombre, "per_page": 20})
            for c in (resp.get("data") or []) if status == 200 else []:
                if _normalizar(c.get("Full_Name")) == _normalizar(nombre):
                    encontrado = c["id"]
                    break
        except Exception as e:
            log(f"no se pudo buscar el contacto '{nombre}' en CRM: {e}")
            return contacto_por_definir(), f"error buscando '{nombre}'"
        _contactos_portal[portal] = encontrado
        log(f"contacto del portal {portal}: " + (f"'{nombre}' ({encontrado})" if encontrado else
                                                  f"'{nombre}' no existe en CRM, se usa 'Por Definir'"))
    return (_contactos_portal[portal] or contacto_por_definir()), "crm"


# =========================================================
# ASIGNACIÓN POR TIPO (Portal) CON CUPO DIARIO DE 60 PRODUCTOS
# =========================================================
#
# Regla definida con el equipo (pizarra). Cada licitación va COMPLETA a una sola persona:
#   Codelco    -> MR hasta 60 productos en el día; luego rotando por licitación: PC, JP, JG;
#                 si todos llegan a 60: CS
#   Wherex     -> JG; luego PC, JP, MR
#   Senegocia  -> PC; luego JP, JG, MR
#   Industrias -> MR; luego JG, JP, PC; si todos llegan a 60: CS   (Komatsu, TGN, Corrupac, ENAMI)
#
# - El cupo es por persona y por FECHA LÍMITE DE OFERTA, sumando todos los portales y todas las
#   licitaciones en Fase "Pendiente por cotizar" (las del agente y las ingresadas a mano): es el
#   gráfico "Productos Pendientes por Cotizar". Ej.: María tiene 56 para el 16-11 -> una licitación
#   que vence el 16-11 aún le llega; una que vence el 17-11 se compara con lo que tiene para el 17-11.
# - Una persona recibe licitaciones mientras lleve menos de 60 productos para esa fecha.
#   La licitación que la hace pasar de 60 igual se le asigna completa (ej. lleva 50 y llega
#   una de 20: queda con 70) y desde ahí ya no recibe más ese día.
# - "Rotando por licitación": entre los que tienen cupo, la recibe el que lleva menos
#   licitaciones hoy (empate: el orden de la regla), así queda PC, JP, JG, PC...
# - Productos por licitación: Numero_Productos o, si viene vacío, las filas de Listado de productos.
#
# Variables:
#   ASIGNACION_POR_TIPO=on   activa la regla (sin ella, todo va a LICITACION_ASIGNADO)
#   ASIGNACION_INICIALES     quién es cada inicial, ej. "MR=Maria Rengifo,PC=Patricio Cifuentes,..."
#                            (para pruebas: "MR=Maikel Meriño,PC=Deivys Almario,JP=Elian Barra,...")
#   ASIGNACION_MAX=60        productos pendientes por persona y por fecha límite de oferta
#   ASIGNACION_FASE_PENDIENTE="Pendiente por cotizar"  fase que se cuenta
#   ASIGNACION_REGLAS        (opcional) JSON para cambiar la regla sin tocar el código

INICIALES_DEFECTO = ("MR=Maria Rengifo,PC=Patricio Cifuentes,JP=Juan Puerta,"
                     "JG=Joaquin Gonzalez,CS=Carolina Salazar")
REGLAS_DEFECTO = {
    # modo "primero": el primero recibe hasta llenar los 60; después, turno uno a uno entre el resto.
    # modo "turno":   siempre uno a uno entre todos (primero y resto), saltando a los que llegaron a 60.
    # Juan Puerta (JP) fuera de la asignación desde el 30-11-2026 (pedido del equipo)
    "Codelco": {"modo": "primero", "primero": "MR", "resto": ["PC", "JG"], "respaldo": ["CS"]},
    "Wherex": {"modo": "turno", "primero": "JG", "resto": ["PC", "MR"], "respaldo": []},
    "Senegocia": {"modo": "turno", "primero": "PC", "resto": ["JG", "MR"], "respaldo": []},
    "Industrias": {"modo": "turno", "primero": "MR", "resto": ["JG", "PC"], "respaldo": ["CS"]},
}

# Respaldo en memoria por si Creator no responde: {fecha: {persona: {...}}}
_carga_memoria = {}


def _iniciales():
    texto = os.getenv("ASIGNACION_INICIALES") or INICIALES_DEFECTO
    return {k.strip().upper(): v.strip() for k, v in
            (par.split("=", 1) for par in texto.split(",") if "=" in par)}


def _reglas():
    if os.getenv("ASIGNACION_REGLAS"):
        import json
        try:
            return json.loads(os.environ["ASIGNACION_REGLAS"])
        except ValueError:
            log("ASIGNACION_REGLAS no es un JSON válido: se usa la regla por defecto")
    return REGLAS_DEFECTO


def _valor(campo):
    """Creator devuelve a veces el texto y a veces {"display_value": ...}."""
    if isinstance(campo, dict):
        return campo.get("display_value") or campo.get("zc_display_value") or ""
    return campo or ""


def _clave_persona(nombre):
    """'María  Rengifo' -> 'maria rengifo': para comparar nombres sin tildes, mayúsculas ni espacios extra."""
    n = unicodedata.normalize("NFKD", str(nombre or ""))
    return " ".join("".join(c for c in n if not unicodedata.combining(c)).lower().split())


# Productos por licitación ya contados (los productos de una licitación casi no cambian)
_productos_cache = {}


def _productos_de(fila):
    """
    (productos, cómo se contaron) de una licitación:
      1. el campo Numero_Productos (el del gráfico), si tiene valor;
      2. si no (licitaciones creadas por API), las filas de Listado de productos del reporte;
      3. si el reporte no trae el subformulario, se lee el registro completo (una vez por licitación),
         solo con ASIGNACION_LEER_REGISTRO=on (gasta llamadas a la API; por defecto apagado).
    """
    try:
        n = int(float(str(_valor(fila.get("Numero_Productos")) or "0").replace(",", ".")))
    except ValueError:
        n = 0
    if n > 0:
        return n, "Numero_Productos"
    if isinstance(fila.get("Listado_de_productos"), list) and fila["Listado_de_productos"]:
        return len(fila["Listado_de_productos"]), "Listado_de_productos"
    lic_id = fila.get("ID")
    if not lic_id:
        return 0, "sin dato"
    if lic_id in _productos_cache:
        return _productos_cache[lic_id], "conteo guardado"
    # Leer cada licitación una por una gastaba muchas llamadas a la API de Creator (se repetía
    # en cada reinicio). Queda apagado: las antiguas se rellenan una vez con el script Deluge
    # "rellenar_numero_productos" y las nuevas ya se crean con Numero_Productos.
    if os.getenv("ASIGNACION_LEER_REGISTRO", "off").lower() != "on":
        return 0, "sin dato (Numero_Productos vacío)"
    if lic_id not in _productos_cache:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}/{lic_id}")
        registro = datos.get("data") if status == 200 else None
        lista = registro.get("Listado_de_productos") if isinstance(registro, dict) else None
        if not isinstance(lista, list):
            return 0, "sin dato (el reporte no muestra los productos)"
        _productos_cache[lic_id] = len(lista)
    return _productos_cache[lic_id], "registro completo"


def carga_del_dia(portal=None, fecha=None, detalle=False):
    """
    Productos PENDIENTES POR COTIZAR por persona con FECHA LÍMITE DE OFERTA en `fecha`
    (datetime o date; por defecto hoy), de todas las licitaciones (agente y manuales):
    {"Maria Rengifo": {"productos": 56, "licitaciones": 7}, ...}, más la fuente usada.
    Es el mismo número del gráfico "Productos Pendientes por Cotizar" para esa fecha.
    (El parámetro portal se mantiene solo por compatibilidad: el cupo suma todos los portales.)
    detalle=True agrega, por persona, la lista de licitaciones contadas (para revisar el conteo).

    Se lee de Creator. Si Creator falla, se usa lo que este proceso lleva contado en memoria.
    """
    dia = fecha or datetime.now(CHILE_TZ)
    dia = dia.date() if hasattr(dia, "date") and callable(dia.date) else dia
    clave = dia.isoformat()
    texto_dia = f"{dia.day:02d}-{MESES[dia.month - 1]}-{dia.year}"
    fase = os.getenv("ASIGNACION_FASE_PENDIENTE", "Pendiente por cotizar")
    criterio = (f'(Fase == "{_esc(fase)}" && fecha_limite_oferta >= "{texto_dia} 00:00:00"'
                f' && fecha_limite_oferta <= "{texto_dia} 23:59:59")')
    try:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}",
                                 params={"criteria": criterio, "max_records": 1000})
        if datos.get("code") in (3100, 9280):
            return {}, "creator"
        if status != 200 or datos.get("code") not in (None, 3000):
            raise RuntimeError(f"Creator {status}: {str(datos)[:200]}")
        carga = {}
        for f in datos.get("data") or []:
            if "Asignado_a" not in f:
                raise RuntimeError("el reporte no trae el campo Asignado_a")
            persona = _valor(f.get("Asignado_a")) or "(sin asignar)"
            n, como = _productos_de(f)
            c = carga.setdefault(persona, {"productos": 0, "licitaciones": 0})
            c["productos"] += n
            c["licitaciones"] += 1
            if detalle:
                c.setdefault("detalle", []).append({
                    "id": f.get("ID"), "portal": _valor(f.get("Portal")),
                    "cierre": _valor(f.get("fecha_limite_oferta")), "productos": n, "conteo": como})
        return carga, "creator"
    except Exception as e:
        log(f"carga del {texto_dia} desde Creator falló, se usa la memoria: {str(e)[:200]}")
        return _carga_memoria.get(clave, {}), "memoria"


# Último asignado por portal (respaldo en memoria si Creator no responde)
_ultimo_memoria = {}


def ultimo_asignado(portal, grupo):
    """
    A quién se le asignó la última licitación de este portal entre las personas del grupo.
    Se mira la licitación más reciente (ID más alto) de los últimos días en Creator, así el turno
    sigue aunque cambien las fechas límite o se reinicie el servicio. None si no hay.
    """
    claves = {_clave_persona(p): p for p in grupo}
    desde = datetime.now(CHILE_TZ) - timedelta(days=int(os.getenv("ASIGNACION_TURNO_DIAS", "7")))
    criterio = f'(Portal == "{_esc(portal)}" && Added_Time >= "{_texto_fecha(desde)}:00")'
    try:
        status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}",
                                 params={"criteria": criterio, "max_records": 1000})
        if status == 200 and datos.get("code") in (None, 3000):
            mejor = None
            for f in datos.get("data") or []:
                persona = claves.get(_clave_persona(_valor(f.get("Asignado_a"))))
                if persona and str(f.get("ID") or "").isdigit():
                    if not mejor or int(f["ID"]) > mejor[0]:
                        mejor = (int(f["ID"]), persona)
            if mejor:
                return mejor[1]
        elif datos.get("code") not in (3100, 9280):
            raise RuntimeError(f"Creator {status}: {str(datos)[:150]}")
    except Exception as e:
        log(f"último asignado de {portal}: Creator falló, se usa la memoria: {str(e)[:150]}")
    return claves.get(_clave_persona(_ultimo_memoria.get(portal)))


def _sumar_carga(portal, persona, productos, fecha=None):
    dia = fecha or datetime.now(CHILE_TZ)
    dia = dia.date() if hasattr(dia, "date") and callable(dia.date) else dia
    clave = dia.isoformat()
    hoy = datetime.now(CHILE_TZ).date().isoformat()
    for k in list(_carga_memoria):
        if k < hoy:
            del _carga_memoria[k]  # fechas límite ya pasadas
    c = _carga_memoria.setdefault(clave, {}).setdefault(persona, {"productos": 0, "licitaciones": 0})
    c["productos"] += productos
    c["licitaciones"] += 1
    _ultimo_memoria[portal] = persona


def elegir_asignado(portal, carga=None, fecha=None):
    """
    A quién se asigna la próxima licitación de este portal (completa, sin dividir), según los
    productos pendientes que cada persona ya tiene para la misma fecha límite de oferta.
    Devuelve (persona, motivo).
    """
    defecto = os.getenv("LICITACION_ASIGNADO", "Luis Hurtado")
    if os.getenv("ASIGNACION_POR_TIPO", "off").lower() != "on":
        return defecto, "ASIGNACION_POR_TIPO desactivada"
    regla = _reglas().get(portal)
    if not regla:
        return defecto, f"sin regla para el portal {portal}"
    if carga is None:
        carga, _ = carga_del_dia(portal, fecha)

    nombres = _iniciales()
    def nombre(ini):
        return nombres.get(str(ini).upper(), ini)

    maximo = int(os.getenv("ASIGNACION_MAX", "60"))
    # Se compara sin tildes ni mayúsculas: "María Rengifo" en Creator = "Maria Rengifo" en la regla
    por_clave = {}
    for persona, c in (carga or {}).items():
        t = por_clave.setdefault(_clave_persona(persona), {"productos": 0, "licitaciones": 0})
        t["productos"] += c.get("productos", 0)
        t["licitaciones"] += c.get("licitaciones", 0)
    def productos(p):
        return por_clave.get(_clave_persona(p), {}).get("productos", 0)
    def licitaciones(p):
        return por_clave.get(_clave_persona(p), {}).get("licitaciones", 0)

    primero = nombre(regla["primero"])
    resto = list(dict.fromkeys(nombre(x) for x in regla.get("resto") or []))
    respaldo = list(dict.fromkeys(nombre(x) for x in regla.get("respaldo") or []))

    modo = regla.get("modo", "primero")

    turno = {}

    def rotar(grupo, con_cupo=None):
        """
        Uno y uno, en el orden de la regla: le toca al siguiente del último que recibió una
        licitación de este portal (saltando a los que llegaron a 60 en esa fecha límite).
        Antes se elegía al que tenía menos licitaciones en esa fecha límite: con fechas distintas
        todos tenían 0 y siempre ganaba el primero de la lista (ej. JG).
        """
        con_cupo = con_cupo or grupo
        clave = tuple(grupo)
        if clave not in turno:
            turno[clave] = ultimo_asignado(portal, grupo)
        ultimo = turno[clave]
        inicio = grupo.index(ultimo) + 1 if ultimo in grupo else 0
        for k in range(len(grupo)):
            p = grupo[(inicio + k) % len(grupo)]
            if p in con_cupo:
                return p
        return con_cupo[0]

    if modo == "turno":
        # Siempre uno a uno entre todos: MR, JG, JP, PC, MR... (salta a quien llegó a 60)
        todos = list(dict.fromkeys([primero] + resto))
        con_cupo = [p for p in todos if productos(p) < maximo]
        if con_cupo:
            p = rotar(todos, con_cupo)
            return p, f"turno uno a uno en {portal} ({productos(p)}/{maximo} para esa fecha límite)"
        resto = todos
    elif productos(primero) < maximo:
        return primero, f"primero de {portal} ({productos(primero)}/{maximo} para esa fecha límite)"

    con_cupo = [p for p in resto if productos(p) < maximo]
    if con_cupo:
        p = rotar(resto, con_cupo)
        return p, f"{primero} completó {maximo}: turno uno a uno ({productos(p)}/{maximo} para esa fecha límite)"
    con_cupo = [p for p in respaldo if productos(p) < maximo]
    if con_cupo:
        p = rotar(respaldo, con_cupo)
        return p, f"todos completaron {maximo}: respaldo ({productos(p)}/{maximo} para esa fecha límite)"
    # Todos llenos y sin respaldo con cupo: se sigue el turno entre los demás
    grupo = resto or [primero]
    p = rotar(grupo)
    return p, f"todos completaron {maximo} para esa fecha límite: se sigue el turno"



def resumen_carga(fecha=None, dias=1):
    """
    Productos pendientes por persona para cada fecha límite (desde `fecha`, `dias` días), y a quién
    iría la próxima licitación de cada portal. Es lo que se ve en /cron/correos/carga.
    """
    inicio = fecha or datetime.now(CHILE_TZ)
    inicio = inicio.date() if hasattr(inicio, "date") and callable(inicio.date) else inicio
    maximo = int(os.getenv("ASIGNACION_MAX", "60"))
    resultado = {"regla_activa": os.getenv("ASIGNACION_POR_TIPO", "off").lower() == "on",
                 "maximo": maximo, "fechas": []}
    for i in range(max(1, min(int(dias), 14))):
        dia = inicio + timedelta(days=i)
        carga, fuente = carga_del_dia(None, dia, detalle=True)
        personas = sorted(
            ({"persona": p, "productos": c["productos"], "licitaciones": c["licitaciones"],
              "estado": "LLENO" if c["productos"] >= maximo else f"le quedan {maximo - c['productos']}",
              "detalle": c.get("detalle", [])} for p, c in carga.items()),
            key=lambda x: -x["productos"])
        siguiente = {portal: elegir_asignado(portal, carga, dia)[0] for portal in _reglas()}
        resultado["fechas"].append({"fecha_limite": dia.strftime("%d-%m-%Y"), "fuente": fuente,
                                    "total_productos": sum(x["productos"] for x in personas),
                                    "personas": personas, "proximo_asignado": siguiente})
    return resultado

# =========================================================
# CREACIÓN
# =========================================================

# =========================================================
# ENVÍO AL CRM (workflow de Creator)
# =========================================================

def _id_deal(lic_id):
    """ID_Deals_CRM del registro, "" si no tiene, o None si el reporte no trae el campo."""
    status, datos = _creator("GET", f"report/{os.getenv('CREATOR_REPORT_LICITACION', 'Licitaci_n_Report')}/{lic_id}")
    fila = datos.get("data") if status == 200 else None
    if not isinstance(fila, dict) or "ID_Deals_CRM" not in fila:
        return None
    return str(fila.get("ID_Deals_CRM") or "").strip()


def reenviar_a_crm(lic_id, aplicar=False):
    """
    Revisa una licitación ya creada y, si no tiene Negocio en CRM (ID_Deals_CRM vacío o no
    visible en el reporte), la edita por API con su MISMA Fase para que el workflow
    "Integracion Licitacion a CRM" vuelva a correr. No cambia ningún dato y no duplica
    el Negocio (el workflow solo crea si ID_Deals_CRM está vacío).
    """
    reporte = os.getenv("CREATOR_REPORT_LICITACION", "Licitaci_n_Report")
    status, datos = _creator("GET", f"report/{reporte}/{lic_id}")
    fila = datos.get("data") if status == 200 else None
    if not isinstance(fila, dict):
        return {"id": lic_id, "estado": f"no encontrada en Creator ({status})"}
    nombre = fila.get("Nombre_de_Trato") or ""
    deal = str(fila.get("ID_Deals_CRM") or "").strip() if "ID_Deals_CRM" in fila else None
    fase = _valor(fila.get("Fase")) or "Pendiente por cotizar"
    if deal:
        return {"id": lic_id, "trato": nombre, "estado": f"ya tiene Negocio en CRM ({deal})"}
    if not aplicar:
        return {"id": lic_id, "trato": nombre, "fase": fase,
                "estado": "sin Negocio en CRM: se reenviaría" if deal == "" else
                          "no se ve ID_Deals_CRM en el reporte: se reenviaría"}
    status, resp = _creator("PATCH", f"report/{reporte}/{lic_id}", json={"data": {"Fase": fase}})
    if not (status == 200 and resp.get("code") == 3000):
        return {"id": lic_id, "trato": nombre, "estado": f"no se pudo reenviar (Creator {status}): {str(resp)[:150]}"}
    return {"id": lic_id, "trato": nombre, "estado": "reenviada al CRM"}


def sincronizar_crm(lic_id):
    """
    Asegura que la licitación quede como Negocio en CRM.
    Si después de crearla no tiene ID_Deals_CRM, se edita por API (Fase con el mismo valor) para que
    el workflow "Creado o editado" vuelva a correr, como cuando se guarda a mano. El workflow solo
    crea el Negocio si ID_Deals_CRM está vacío, así que no se duplica.
    CRM_SINCRONIZAR=off lo desactiva.  CRM_SINCRONIZAR_ESPERA=10 segundos antes de revisar (con menos, si el workflow
    se demoraba, se reenviaba mientras aún corría y el Negocio podía quedar duplicado).
    """
    if os.getenv("CRM_SINCRONIZAR", "on").lower() == "off":
        return "negocio en CRM: sincronización desactivada"
    espera = float(os.getenv("CRM_SINCRONIZAR_ESPERA", "10"))
    reporte = os.getenv("CREATOR_REPORT_LICITACION", "Licitaci_n_Report")
    try:
        time.sleep(espera)
        deal = _id_deal(lic_id)
        if deal:
            return f"negocio en CRM: {deal}"
        status, resp = _creator("PATCH", f"report/{reporte}/{lic_id}",
                                json={"data": {"Fase": "Pendiente por cotizar"}})
        if not (status == 200 and resp.get("code") == 3000):
            return f"no se pudo reenviar al CRM (Creator {status}): {str(resp)[:200]}"
        time.sleep(espera)
        deal = _id_deal(lic_id)
        if deal:
            return f"negocio en CRM: {deal} (al reenviar)"
        if deal is None:
            return "negocio en CRM: reenviado (el reporte no muestra ID_Deals_CRM para confirmarlo)"
        return ("la licitación no quedó en CRM ni al reenviarla: revisar el log del workflow "
                "'Integracion Licitacion a CRM' ([Deals] Error al crear)")
    except Exception as e:
        return f"no se pudo revisar el envío al CRM: {type(e).__name__}: {str(e)[:150]}"


def resincronizar_periodo(desde, hasta, aplicar=False, pausa=1.5):
    """
    Vuelve a enviar al CRM las licitaciones creadas o editadas entre `desde` y `hasta` (datetime,
    hora Chile). Sirve para corregir lo que el workflow mandó al CRM con otra zona horaria
    (ej. la cuenta estuvo en hora de Australia y las fechas límite llegaron corridas 14 horas).

    Por cada licitación se edita por API su MISMA Fase: no cambia ningún dato en Creator, solo
    hace que el workflow "Integracion Licitacion a CRM" vuelva a correr y actualice el Negocio
    (si ya tiene ID_Deals_CRM lo actualiza, no crea otro).
    aplicar=False: solo lista lo que haría (1 llamada a Creator).
    """
    reporte = os.getenv("CREATOR_REPORT_LICITACION", "Licitaci_n_Report")
    t1, t2 = _texto_fecha(desde) + ":00", _texto_fecha(hasta) + ":59"
    criterio = (f'((Added_Time >= "{t1}" && Added_Time <= "{t2}") || '
                f'(Modified_Time >= "{t1}" && Modified_Time <= "{t2}"))')
    status, datos = _creator("GET", f"report/{reporte}", params={"criteria": criterio, "max_records": 1000})
    if datos.get("code") in (3100, 9280):
        return {"encontradas": 0, "licitaciones": []}
    if status != 200 or datos.get("code") not in (None, 3000):
        raise RuntimeError(f"Creator {status}: {str(datos)[:300]}")
    filas = datos.get("data") or []
    lista = [{"id": f.get("ID"), "fase": _valor(f.get("Fase")), "asignado": _valor(f.get("Asignado_a")),
              "fecha_limite": _valor(f.get("fecha_limite_oferta")), "portal": _valor(f.get("Portal"))}
             for f in filas]
    resultado = {"desde": t1, "hasta": t2, "encontradas": len(lista), "aplicar": aplicar,
                 "licitaciones": lista}
    if not aplicar:
        return resultado
    ok, errores = 0, []
    for item in lista:
        if not item["id"] or not item["fase"]:
            errores.append({"id": item["id"], "error": "sin ID o sin Fase"})
            continue
        st, resp = _creator("PATCH", f"report/{reporte}/{item['id']}", json={"data": {"Fase": item["fase"]}})
        if st == 200 and resp.get("code") == 3000:
            ok += 1
        else:
            errores.append({"id": item["id"], "error": f"Creator {st}: {str(resp)[:150]}"})
        time.sleep(pausa)  # para no saturar Creator ni el workflow del CRM
    log(f"resincronización {t1} – {t2}: {ok} reenviadas, {len(errores)} con error")
    resultado.update({"reenviadas": ok, "errores": errores})
    return resultado


MARCAS_EXCEL_CHINA = (
    "ABB,ABMATIC,ADVANTECH,AECOSENSOR,AEMC,ALLENBRADLEY,ALTECH,AMERICANFIBERTEK,AMETEK,ARYAR,ATLASCOPCO,"
    "AUMA,BR,BALLUF,BANNER,BAOFENG,BATERIALITIO,BELDEN,BENDER,BENTLYNEVADA,BITZER,BOSCH,BRADY,BUSSMANN,"
    "CABLE,CALIBRATOR,CAMPBELL,CAREL,CARLOGAVAZZI,CELESCO,CHINT,CISCO,CONTROLTECHNIQUES,CUTLERHAMMER,"
    "DAHUA,DANFOSS,DARCOTEX,DELL,DELTA,DRAGER,DREXELBROOK,DUNGS,DWYER,DYNEX,EASTRON,EATON,EBROARMATUREN,"
    "ELOBAU,EMBPAPST,EMERSON,ENDRESS,EPEVER,EUPEC,FAN,FESTO,FINDER,FISHER,FLIR,FLUIDSUPPLY,FLUKE,FNIRSI,"
    "FOXBORO,FUJI,FUSE,GATES,GE,GENERALELECTRIC,GOULDSHAWMUT,GOYEN,GUNTNER,HACH,HANNA,HARVEST,"
    "HBCRADIOMATIC,HEIDENHAI,HENGSTLER,HICONICS,HIDGLOBAL,HIKVISION,HIOKI,HIRSCHMANN,HITACHI,HONEYWELL,HP,"
    "HYDROPA,IDEC,IEHC,IFM,IMPRES,IRISYS,ITALWEBER,JABRA,JIANGSUYAWEI,JUMPER,KENWOOD,KOINO,KSB,LAPP,LCOM,"
    "LEXO,LIEBERT,LOGITECH,LOVATO,LUTRON,MAGNETEK,MASTERLOCK,MEANWELL,MEGGER,MERLINGERIN,METSO,"
    "METTLERTOLEDO,MHCONNECTORS,MICROSONIC,MILLTRONICS,MILWAUKEE,MININOTIFIER,MITSUBISHI,MODICON,MOTOROLA,"
    "MOUJEN,MOXA,MURRELECTRONIK,NEXTION,NORDTECHNIK,NORGREN,NOTIFIER,NOYAFA,NTRON,NVIDIA,OMEGA,OMRON,"
    "OPTEX,OPTRONIC,PANASONIC,PARKER,PENTAIRGOYEN,PEPPERLFUCHS,PHOENIXCONTACT,PILZ,PIZZATO,PLANET,"
    "PLANTRONICS,PMV,PNEUMAX,POWERELECTRONICS,PROSOFT,PROSOFTMODICON,PYLONTECH,RADIOMATIC,RADWIN,RAMSEY,"
    "RITTAL,ROCKWELL,ROSEMOUNT,ROTORK,ROXTEC,SAACKE,SCHMERSAL,SCHNEIDER,SCHNEIDERELECTRIC,SCHRACK,"
    "SEMIKRON,SEW,SICK,SIEMENS,SIEMON,SIMATEK,SKF,SMC,SOLA,SONATAX,SPRINGERCONTROLS,SQUARED,STARRET,SUNON,"
    "TADIRAN,TAIHUA,TECNOMEMORY,TECSYSTEM,TELEMECANIQUE,TELERADIO,TESTO,TEXASINSTRUMENTS,"
    "THERMOFISHERSCIENTIFIC,TIME,TOKU,TRELECTRONIC,TSI,TURCK,UBIQUITI,UNIFY,UNIT,UNIVERSALFLOWMONITOR,"
    "VACON,VEGA,VISION,VOITHTURBO,WAGO,WEG,WEIDMULLER,WEINTEK,WENGLOR,WESCODE,WESTINGHOUSE,WIELAND,WIKA,"
    "XECRO,YASKAWA,ZEBRA,ZIEHLABEGG"
)


def _clave_marca(texto):
    """'Allen-Bradley' -> 'ALLENBRADLEY', 'B&R' -> 'BR', 'Pepperl+Fuchs' -> 'PEPPERLFUCHS', 'Dräger' -> 'DRAGER'."""
    import unicodedata
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", t.upper())


def es_marca_excel_china(marca):
    """
    True si la marca está en el listado de "Excel china" (variable EXCEL_CHINA_MARCAS para cambiarlo).
    Se compara sin espacios, guiones ni tildes. Las marcas de 6+ letras también coinciden si la marca
    del correo las contiene al inicio (ej. "Endress+Hauser" -> ENDRESS); las cortas (GE, HP, SEW...)
    solo si son exactas, para no marcar "GEWISS" como GE.
    """
    clave = _clave_marca(marca)
    if not clave:
        return False
    marcas = {_clave_marca(m) for m in (os.getenv("EXCEL_CHINA_MARCAS") or MARCAS_EXCEL_CHINA).split(",")}
    marcas.discard("")
    if clave in marcas:
        return True
    return any(len(m) >= 6 and clave.startswith(m) for m in marcas)


def cantidad_numero(texto):
    """
    Cantidad del correo -> número para el subformulario (Cantidadsub). Formato chileno:
    "7" -> 7, "1.000" -> 1000, "2,5" -> 2.5, "7 Unidad" -> 7. Sin cantidad o inválida -> 1.
    """
    t = re.search(r"\d[\d.,]*", str(texto or ""))
    if not t:
        return 1
    t = t.group(0).rstrip(".,")
    if "," in t:  # coma decimal: los puntos son miles
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):  # 1.000 / 12.500 -> miles
        t = t.replace(".", "")
    try:
        n = float(t)
    except ValueError:
        return 1
    if n <= 0:
        return 1
    return int(n) if n == int(n) else round(n, 2)


# =========================================================
# MODIFICACIONES DE UNA LICITACIÓN YA CREADA
# =========================================================
#
# Correos "modificacion_o_aclaracion" (cambio de fecha, aclaraciones, enmiendas):
#   - Se busca la licitación por el mismo control de duplicados (LIC-<número> o Ref. correo).
#   - Si la fecha de cierre del correo es distinta, se actualiza fecha_limite_oferta y la fecha
#     sin hora (el workflow "Creado o editado" lleva el cambio al Negocio del CRM).
#   - Se aplica en cualquier Fase (definido con el equipo).
#   - Siempre se agrega una nota al FINAL de las Notas, con la fecha del correo y qué cambió.
#   - Si la licitación no existe, se crea con los datos del correo (si es del rubro y trae productos).
# Además, si llega otra vez la invitación de una licitación que ya existe y trae otra fecha de cierre,
# se actualiza la fecha igual (MODIFICAR_DESDE_INVITACION=off lo desactiva).

TIPOS_QUE_MODIFICAN = {"modificacion_o_aclaracion"}


def _fecha_de_creator(valor):
    """'28-Nov-2026 16:00:00' (formato de Creator) -> datetime, o None."""
    m = re.search(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", _valor(valor) or "")
    if not m or m.group(2).title() not in MESES:
        return None
    try:
        return datetime(int(m.group(3)), MESES.index(m.group(2).title()) + 1, int(m.group(1)),
                        int(m.group(4) or 0), int(m.group(5) or 0))
    except ValueError:
        return None


def _fecha_legible(dt):
    return dt.strftime("%d-%m-%Y %H:%M") if dt else "sin fecha"


def _recibido_chile(m):
    """Fecha y hora (Chile) en que llegó el correo, para la nota."""
    texto = m.get("receivedDateTime") or ""
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00")).astimezone(CHILE_TZ)
    except ValueError:
        dt = datetime.now(CHILE_TZ)
    return dt.strftime("%d-%m-%Y %H:%M")


def buscar_licitacion(m, analisis):
    """ID de la licitación que corresponde a este correo (mismo control que los duplicados), o None."""
    id_proceso = (analisis.get("id_proceso") or "").strip()
    portal = _portal(analisis.get("plataforma") or "", m.get("remitente", ""))
    _, claves = nombre_trato(portal, id_proceso, analisis, analisis.get("items") or [], m)
    for clave in claves:
        existente = licitacion_existente(clave)
        if existente:
            return existente
    if portal == "Industrias":
        return industria_existente(id_proceso)
    return None


def aplicar_modificacion(lic_id, m, analisis, origen="Modificación recibida por correo",
                         solo_si_cambia_fecha=False):
    """
    Actualiza la fecha límite (si cambió) y agrega la nota con fecha al final de las Notas.
    solo_si_cambia_fecha=True: si la fecha es la misma no se toca nada (invitaciones repetidas).
    """
    import hashlib

    reporte = os.getenv("CREATOR_REPORT_LICITACION", "Licitaci_n_Report")
    status, datos = _creator("GET", f"report/{reporte}/{lic_id}")
    fila = datos.get("data") if status == 200 else None
    if not isinstance(fila, dict):
        raise RuntimeError(f"no se pudo leer la licitación {lic_id} en Creator ({status}): {str(datos)[:200]}")

    avisos, cambios_texto, cambios = [], [], {}
    antes = _fecha_de_creator(fila.get("fecha_limite_oferta"))
    nueva = _fecha_creator(analisis.get("fecha_cierre"))
    cambia_fecha = bool(nueva and (not antes or nueva != antes))

    if solo_si_cambia_fecha and not cambia_fecha:
        return {"omitida": "ya existe", "id": lic_id}

    if cambia_fecha:
        cambios["fecha_limite_oferta"] = _texto_fecha(nueva)
        cambios[os.getenv("CREATOR_CAMPO_FECHA_LIMITE_SOLO", "Fecha_Limite_Oferta_Fecha1")] = \
            f"{nueva.day:02d}-{MESES[nueva.month - 1]}-{nueva.year}"
        cambios_texto.append(f"Fecha límite oferta: {_fecha_legible(antes)} → {_fecha_legible(nueva)}")
    elif nueva:
        cambios_texto.append(f"Fecha límite oferta sin cambios ({_fecha_legible(nueva)})")

    # Nota al final de lo que ya está escrito. Si el reporte no trae Notas no se escribe,
    # para no reemplazar lo que hay.
    ref = hashlib.sha1((m.get("internetMessageId") or m.get("id") or "").encode()).hexdigest()[:8]
    if "Notas" not in fila:
        avisos.append("el reporte no devuelve el campo Notas: no se agregó la nota para no borrar lo escrito")
    elif f"[ref {ref}]" in (fila.get("Notas") or ""):
        avisos.append("la nota de este correo ya estaba (correo reprocesado)")
    else:
        salto = os.getenv("NOTAS_SALTO_LINEA", "<br>")
        detalle = " ".join((analisis.get("resumen") or "").split())
        partes = [f"{_recibido_chile(m)} · {origen}"]
        if detalle:
            partes.append(detalle)
        partes += cambios_texto
        nota = html.escape(". ".join(p.rstrip(". ") for p in partes) + ".") + f" [ref {ref}]"
        cambios["Notas"] = (fila.get("Notas") or "") + f"{salto}{salto}{nota}"

    if not cambios:
        return {"omitida": "sin cambios que aplicar", "id": lic_id, "avisos": avisos}

    status, resp = _creator("PATCH", f"report/{reporte}/{lic_id}", json={"data": cambios})
    if not (status == 200 and resp.get("code") == 3000):
        raise RuntimeError(f"Creator {status} al modificar {lic_id}: {str(resp)[:300]}")
    resumen = "; ".join(cambios_texto) or "nota agregada"
    log(f"licitación {lic_id} modificada: {resumen}")
    for aviso in avisos:
        log(f"⚠ {lic_id}: {aviso}")
    return {"modificada": True, "id": lic_id, "cambios": resumen, "avisos": avisos}


def modificar_licitacion(m: dict, analisis: dict) -> dict:
    """Correo de modificación o aclaración: modifica la licitación existente o, si no existe, la crea."""
    if not (analisis.get("id_proceso") or "").strip():
        return {"omitida": "modificación sin ID de proceso"}
    lic_id = buscar_licitacion(m, analisis)
    if lic_id:
        portal = _portal(analisis.get("plataforma") or "", m.get("remitente", ""))
        if _usa_plazo_industrias(portal, m) and not fecha_limite_del_correo(analisis):
            # Industrias sin fecha en el correo: se mantiene la fecha límite actual; el correo solo deja la nota
            return aplicar_modificacion(lic_id, m, {**analisis, "fecha_cierre": ""})
        return aplicar_modificacion(lic_id, m, analisis)
    resultado = crear_licitacion(m, {**analisis, "tipo": "invitacion_licitacion"})
    if resultado.get("creada"):
        resultado["avisos"] = ["se creó desde un correo de modificación (no existía)"] + (resultado.get("avisos") or [])
    return resultado


# =========================================================
# FECHA LÍMITE DE INDUSTRIAS (ENAMI, KOMATSU, CORRUPAC, TGN)
# =========================================================
# Si el correo o el PDF trae la fecha límite (ej. ENAMI "FECHA MAXIMA DE RECEPCION COTIZACIONES"),
# se usa esa. Si no la trae, o ya pasó, se calcula desde que llegó el correo: 24 h HÁBILES
# (sin sábados ni domingos). PLAZO_INDUSTRIAS_HORAS=escalonado vuelve a 24/48/72 h por productos.
# FECHA_INDUSTRIAS=off vuelve a usar la fecha del correo.

def _llegada_chile(m):
    texto = m.get("receivedDateTime") or ""
    try:
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).astimezone(CHILE_TZ).replace(tzinfo=None)
    except ValueError:
        return datetime.now(CHILE_TZ).replace(tzinfo=None)


def _sumar_dias_habiles(desde, dias):
    """Suma días de 24 h saltando sábados y domingos: viernes 10:00 + 1 = lunes 10:00."""
    fecha = desde
    while dias > 0:
        fecha += timedelta(days=1)
        if fecha.weekday() < 5:
            dias -= 1
    return fecha


def plazo_industrias(m, n_productos):
    """
    (fecha límite, horas) para Industrias cuando el correo NO trae fecha límite:
    24 h hábiles desde la llegada del correo (PLAZO_INDUSTRIAS_HORAS, por defecto 24).
    PLAZO_INDUSTRIAS_HORAS=escalonado vuelve a la regla anterior: 0-5 -> 24 h, 6-10 -> 48 h, 11+ -> 72 h.
    """
    config = os.getenv("PLAZO_INDUSTRIAS_HORAS", "24").strip().lower()
    if config == "escalonado":
        horas = 24 if n_productos <= 5 else 48 if n_productos <= 10 else 72
    else:
        try:
            horas = max(24, int(config) // 24 * 24)
        except ValueError:
            horas = 24
    return _sumar_dias_habiles(_llegada_chile(m), horas // 24).replace(second=0, microsecond=0), horas


def fecha_limite_del_correo(analisis):
    """
    Fecha límite que trae el correo o el PDF (campo fecha_cierre del análisis), o None.
    Si viene solo el día, sin hora, se usa HORA_CIERRE_SIN_HORA (por defecto 18:00).
    """
    texto = (analisis.get("fecha_cierre") or "").strip()
    fecha = _fecha_creator(texto)
    if fecha and not re.search(r"\d{1,2}:\d{2}", texto):
        hh, mm = (os.getenv("HORA_CIERRE_SIN_HORA", "18:00").split(":") + ["0"])[:2]
        fecha = fecha.replace(hour=int(hh), minute=int(mm))
    return fecha


# Remitentes de Industrias que traen su propia fecha de cierre (ej. Glencore por Coupa):
# para ellos se usa la fecha del correo, no la regla de 24/48/72 h.
# FECHA_DEL_CORREO_REMITENTES="coupahost.com,otro.cl" (dominios o correos, separados por coma)
FECHA_DEL_CORREO_DEFECTO = "coupahost.com"


def _fecha_del_correo(m):
    remitente = ((m or {}).get("remitente") or "").lower().strip(" <>")
    dominio = remitente.rsplit("@", 1)[-1]
    reglas = os.getenv("FECHA_DEL_CORREO_REMITENTES", FECHA_DEL_CORREO_DEFECTO)
    for regla in (r.strip().lower().lstrip("@") for r in reglas.split(",")):
        if regla and (remitente == regla or dominio == regla or dominio.endswith("." + regla)):
            return True
    return False


def _usa_plazo_industrias(portal, m=None):
    return (portal == "Industrias" and os.getenv("FECHA_INDUSTRIAS", "on").lower() == "on"
            and not _fecha_del_correo(m))


# Una creación (o modificación) a la vez: el servidor atiende varios correos en paralelo
# (8 hilos) y dos correos de la misma licitación (ej. el original y un reenvío) podían
# revisar "¿ya existe?" al mismo tiempo, no encontrarla y crearla los dos.
_candado_creacion = threading.RLock()


PATRON_PREFIJO_ASUNTO = re.compile(r"^\s*((re|rv|fw|fwd|reenviar|reenviado|respuesta)\s*:\s*)+", re.I)


def referencia_sin_numero(m: dict) -> str:
    """'SR-1a2b3c4d': referencia para correos de Industrias sin número (asunto sin RE:/RV: + remitente)."""
    import hashlib
    asunto = PATRON_PREFIJO_ASUNTO.sub("", m.get("subject") or "")
    asunto = " ".join(asunto.lower().split())
    remitente = (m.get("remitente") or "").lower().strip(" <>")
    base = f"{asunto}|{remitente}" if asunto else (m.get("internetMessageId") or m.get("id") or "")
    return "SR-" + hashlib.md5(base.encode("utf-8")).hexdigest()[:8].upper()


def crear_licitacion(m: dict, analisis: dict) -> dict:
    with _candado_creacion:
        return _crear_licitacion(m, analisis)


def _crear_licitacion(m: dict, analisis: dict) -> dict:
    tipo = analisis.get("tipo")
    id_proceso = (analisis.get("id_proceso") or "").strip()

    if tipo in TIPOS_QUE_MODIFICAN:
        return modificar_licitacion(m, analisis)

    if tipo not in TIPOS_QUE_CREAN:
        return {"omitida": f"tipo {tipo}"}
    if not analisis.get("relevante_selec"):
        return {"omitida": f"fuera del rubro: {analisis.get('motivo_relevancia', '')}"}
    if not id_proceso:
        # Correos sin número (ej. TGN directo): se arma una referencia estable con el asunto y el
        # remitente, así se registra igual y el original y sus reenvíos no se duplican.
        id_proceso = referencia_sin_numero(m)
        analisis["id_proceso"] = id_proceso
        log(f"sin ID de proceso: se usa la referencia {id_proceso}")

    cierre = _fecha_creator(analisis.get("fecha_cierre"))
    ahora = datetime.now(CHILE_TZ).replace(tzinfo=None)
    empresa = (analisis.get("empresa_compradora") or "").strip()
    portal = _portal(analisis.get("plataforma") or "", m.get("remitente", ""))
    if cierre and cierre < ahora and not _usa_plazo_industrias(portal, m):
        return {"omitida": f"cerrada el {analisis.get('fecha_cierre')}"}
    # Industrias: si el correo o el PDF trae fecha límite (y no está vencida), se usa esa
    fecha_correo = fecha_limite_del_correo(analisis) if _usa_plazo_industrias(portal, m) else None
    num_enami_id = None
    if portal == "Industrias":
        # ENAMI: el N.º de petición de Oferta es el ID (también para no duplicar por Ref. correo)
        num_enami_id = numero_enami(analisis, m)
        if num_enami_id:
            id_proceso = num_enami_id
            analisis["id_proceso"] = num_enami_id

    # Ítems que SELEC no cotiza (rodamientos, retenes, correas): no van a la licitación
    excluidos = set(analisis.get("items_excluidos") or [])
    items = [it for i, it in enumerate(analisis.get("items") or []) if i not in excluidos]

    # Industrias: fecha límite del correo/PDF si la trae; si no, 24 h hábiles desde la llegada del correo
    plazo_txt = ""
    if _usa_plazo_industrias(portal, m):
        if fecha_correo and fecha_correo >= ahora:
            cierre = fecha_correo
            plazo_txt = f"fecha límite tomada del correo/PDF: {cierre.strftime('%d-%m-%Y %H:%M')}"
        else:
            cierre, horas = plazo_industrias(m, len(items))
            plazo_txt = (f"el correo no indica fecha límite: se calcularon {horas} h hábiles desde la llegada "
                         f"({_llegada_chile(m).strftime('%d-%m-%Y %H:%M')})")
            if fecha_correo:
                plazo_txt = (f"la fecha límite del correo ({fecha_correo.strftime('%d-%m-%Y %H:%M')}) ya pasó: "
                             f"se calcularon {horas} h hábiles desde la llegada "
                             f"({_llegada_chile(m).strftime('%d-%m-%Y %H:%M')})")

    # Nombre de Trato según el tipo, y control de duplicados con ese nombre
    nombre, claves = nombre_trato(portal, id_proceso, analisis, items, m)
    existente = None
    for clave in claves:
        existente = licitacion_existente(clave)
        if existente:
            break
    if portal == "Industrias" and num_enami_id:
        # ENAMI: el N.º de petición de oferta identifica la solicitud (cada petición tiene su número).
        # Los recordatorios, copias y reenvíos traen el mismo número: es duplicado aunque la IA haya
        # descrito los productos distinto. Se busca con y sin la "M" (M13002838 / 13002838).
        digitos = num_enami_id.lstrip("Mm")
        if not existente:
            for variante in dict.fromkeys((num_enami_id, digitos, "M" + digitos)):
                encontrados = industrias_existentes(variante)
                if encontrados:
                    existente = encontrados[0]
                    break
    elif portal == "Industrias":
        # Industrias: el mismo número puede traer productos distintos (ej. Komatsu "SP 12363842 pos 10" y
        # luego "pos 20 y 30"). Solo es duplicado si alguna licitación con ese número tiene los mismos productos.
        candidatos = list(dict.fromkeys(([existente] if existente else []) + industrias_existentes(id_proceso)))
        existente = None
        for cand in candidatos:
            productos_ex = productos_de_licitacion(cand)
            if productos_ex is None:
                log(f"{id_proceso}: no se pudieron leer los productos de la licitación {cand}: se trata como duplicado")
            if productos_ex is None or mismos_productos(productos_ex, items, ignorar=(id_proceso,)):
                existente = cand  # mismos productos (o no se pudo comparar): se trata como duplicado
                break
        if candidatos and not existente:
            log(f"{id_proceso}: ya hay {len(candidatos)} licitación(es) con este número pero con otros productos: "
                f"se crea una nueva")
    if existente:
        # Invitación repetida con otra fecha de cierre: se actualiza la fecha (y queda la nota)
        if (os.getenv("MODIFICAR_DESDE_INVITACION", "on").lower() == "on" and analisis.get("fecha_cierre")
                and (not _usa_plazo_industrias(portal, m) or (fecha_correo and fecha_correo >= ahora))):
            return aplicar_modificacion(existente, m, analisis, origen="Invitación recibida nuevamente",
                                        solo_si_cambia_fecha=True)
        return {"omitida": "ya existe", "id": existente}

    fijo = cliente_por_dominio(m.get("remitente"), analisis.get("contacto_correo"),
                               *re.findall(r"[\w.+-]+@[\w.-]+", m.get("cuerpo") or "")[:20])
    otro_id, otro_nombre, aviso_otro = (None, None, "") if portal == "Codelco" else cliente_a_cotizar(analisis, m)
    if portal == "Codelco":
        cliente_id, cliente_nombre = cliente_codelco()
    elif otro_id:
        # El comprador pide cotizar a otra razón social (ej. Komatsu -> Distribuidora Cummins)
        cliente_id, cliente_nombre = otro_id, otro_nombre
        log(f"{id_proceso}: se cotiza a '{otro_nombre}' (pedido por {empresa or 'el comprador'})")
    elif fijo:
        cliente_id, cliente_nombre = fijo
    else:
        cliente_id, cliente_nombre = buscar_cliente(
            empresa, pistas_cliente(empresa, analisis.get("contacto_correo"), m.get("remitente")))

    avisos = []
    if aviso_otro:
        avisos.append(aviso_otro)
    if cliente_nombre == "Por Definir":
        avisos.append(f"cliente '{empresa}' no encontrado en Creator: se asignó 'Por Definir'")
    if plazo_txt:
        avisos.append(plazo_txt)
    if not cierre:
        cierre = (ahora + timedelta(days=3)).replace(hour=12, minute=0, second=0, microsecond=0)
        avisos.append("el correo no indica fecha de cierre: se puso una provisoria (+3 días)")

    if excluidos:
        avisos.append(f"{len(excluidos)} ítem(s) no se incluyeron (fuera del rubro: aseo, vestuario, guantes, "
                      f"rodamientos, etc.)")

    productos = []
    for it in items:
        descripcion = " ".join(x for x in [it.get("descripcion"), f"(SKU comprador {it['codigo']})" if it.get("codigo") else ""] if x)
        fila = {
            "Codigo_Producto": _env("GEN_ID", "4710567000001934003"),
            "Descripcion": descripcion[:1000] or "Sin descripción",
            "Cantidadsub": cantidad_numero(it.get("cantidad")),
        }
        if it.get("numero_parte"):
            fila["Numero_de_parte"] = it["numero_parte"][:250]
        if it.get("marca"):
            fila["Marca"] = it["marca"][:250]
        # Excel china: se marca si la marca de ESTA fila está en el listado (igual que el workflow
        # "Automatizacion Excel china", que por API no se ejecuta porque es de entrada de usuario)
        if es_marca_excel_china(it.get("marca")):
            fila[os.getenv("CREATOR_CAMPO_EXCEL_CHINA", "Excel_china")] = True
        productos.append(fila)
    if not productos:
        return {"omitida": "sin productos"}

    lugar, lugar_defecto = elegir_lugar(analisis.get("lugar_entrega"))
    if not m.get("link_proceso"):
        avisos.append("no se encontró el link del proceso en el correo")
    if lugar_defecto:
        avisos.append(f"lugar de entrega '{analisis.get('lugar_entrega') or 'no indicado'}' no está en la lista: "
                      f"se puso '{lugar}'")

    # Asignado a: licitaciones grandes (ASIGNACION_MUCHOS_PRODUCTOS o más) van a una persona fija;
    # el resto, por tipo de portal, con cupo diario de 60 productos por persona.
    # No cuentan para el turno: el turno solo mira a las personas de la regla del portal.
    limite_grandes = int(os.getenv("ASIGNACION_MUCHOS_PRODUCTOS", "15"))
    if limite_grandes > 0 and len(productos) >= limite_grandes:
        asignado = os.getenv("ASIGNADO_MUCHOS_PRODUCTOS", "Luis Hurtado")
        motivo_asignado = f"{limite_grandes} productos o más"
    else:
        asignado, motivo_asignado = elegir_asignado(portal, fecha=cierre)
    log(f"{id_proceso}: asignado a {asignado} ({len(productos)} productos; {motivo_asignado})")
    # Propietario: un alias del agente (ej. "Agente IA") para medir lo que crea el agente.
    # Sin la variable, queda la persona de LICITACION_ASIGNADO (comportamiento anterior).
    propietario = os.getenv("LICITACION_PROPIETARIO") or os.getenv("LICITACION_ASIGNADO", "Luis Hurtado")
    # Propietario fijo según el tipo/portal (ej. Industrias → Carolina Salazar).
    # PROPIETARIO_POR_PORTAL="Industrias=Carolina Salazar,Codelco=Luis Hurtado"  (vacío = desactivado)
    for par in os.getenv("PROPIETARIO_POR_PORTAL", "Industrias=Carolina Salazar").split(","):
        tipo, _, persona = par.partition("=")
        if tipo.strip() and persona.strip() and tipo.strip().lower() == (portal or "").strip().lower():
            propietario = persona.strip()
            log(f"{id_proceso}: propietario {propietario} (por ser {portal})")
            break

    datos = {
        "Propietario_de_negocio": propietario,
        "Asignado_a": asignado,
        "Portal": portal,
        "Nombre_de_Trato": nombre[:250],
        "Clientes": cliente_id,
        "Contactos_CRM": contacto_por_definir(),  # se reemplaza abajo según el tipo
        "fecha_limite_oferta": _texto_fecha(cierre),
        # Misma fecha, sin hora (campo de solo fecha)
        os.getenv("CREATOR_CAMPO_FECHA_LIMITE_SOLO", "Fecha_Limite_Oferta_Fecha1"):
            f"{cierre.day:02d}-{MESES[cierre.month - 1]}-{cierre.year}",
        "Fase": "Pendiente por cotizar",
        "Probabilidad": 10,
        "Importe": 1,
        "Fuente_de_Posible_cliente": "Portales",
        "Lugar_de_entrega": lugar,
        "Notas": notas_productos(items, m.get("link_proceso", "")),
        "Listado_de_productos": productos,
        # Numero_Productos lo llena un script "al ingresar" que no corre por API: se envía aquí,
        # en la misma creación (editarlo después volvía a disparar el workflow del CRM).
        os.getenv("CREATOR_CAMPO_NUMERO_PRODUCTOS", "Numero_Productos"): len(productos),
    }

    # Industrias: referencia del correo al final de las Notas (el nombre no lleva el ID)
    if portal == "Industrias":
        datos["Notas"] += f"{os.getenv('NOTAS_SALTO_LINEA', '<br>')}{REF_NOTAS}: {html.escape(id_proceso)}"

    # Contacto según el tipo
    if portal in ("Industrias", "Codelco"):
        try:
            if portal == "Codelco":
                contacto_id, contacto_nombre = contacto_codelco(analisis, m)
            else:  # la persona que firma el correo
                contacto_id, contacto_nombre = contacto_comprador(analisis, m.get("remitente", ""), empresa)
        except Exception as e:
            contacto_id, contacto_nombre = None, f"{type(e).__name__}: {str(e)[:150]}"
        if contacto_id:
            datos["Contactos_CRM"] = contacto_id
            log(f"{id_proceso}: contacto {contacto_nombre}")
        else:
            avisos.append(f"contacto 'Por Definir': {contacto_nombre}")
    else:  # Senegocia / Wherex: "Cliente Senegocia", "Cliente Wherex"
        datos["Contactos_CRM"], _ = contacto_portal(portal)

    # Numero de Licitacion: portales con número y ENAMI (N.º de petición de Oferta).
    # Las demás Industrias no tienen número. Si falla, se crea igual y queda el aviso.
    num_enami = numero_enami(analisis, m) if portal == "Industrias" else None
    if portal != "Industrias" or num_enami:
        try:
            lookup, valor = numero_licitacion(
                id_proceso, portal,
                (analisis.get("nombre_proceso"), m.get("subject"), id_proceso),
                numero=num_enami,
            )
            if lookup:
                datos[lookup] = valor
            else:
                avisos.append(f"Numero de Licitacion sin asignar: {valor}")
        except Exception as e:
            avisos.append(f"Numero de Licitacion sin asignar: {e}")

    status, resp = _creator("POST", f"form/{os.getenv('CREATOR_FORM_LICITACION', 'Licitaci_n')}",
                            json={"data": datos})
    if status in (200, 201) and resp.get("code") == 3000:
        lic_id = (resp.get("data") or {}).get("ID")
        _sumar_carga(portal, asignado, len(productos), cierre)
        if lic_id:
            _productos_cache[lic_id] = len(productos)
        log(f"licitación creada en Creator: {datos['Nombre_de_Trato']} (ID {lic_id}, cliente {cliente_nombre}, "
            f"asignado {asignado}, {len(productos)} productos)")
        # Clientes directos (Komatsu, ENAMI, Corrupac, TGN): se adjunta el correo original (.eml)
        if lic_id and adjunta_eml(m.get("remitente", "")):
            resultado_eml = adjuntar_correo(m, lic_id, id_proceso)
            if resultado_eml.startswith("correo adjuntado"):
                log(f"{id_proceso}: {resultado_eml}")
            else:
                avisos.append(resultado_eml)
        # Envío al CRM: el workflow "Integracion Licitacion a CRM" no deja el Negocio al crear por API;
        # se hace la misma edición que hoy se hace a mano para que vuelva a correr
        if lic_id:
            resultado_crm = sincronizar_crm(lic_id)
            if resultado_crm.startswith("negocio en CRM"):
                log(f"{id_proceso}: {resultado_crm}")
            else:
                avisos.append(resultado_crm)
        # Aviso por correo al asignado (ej. Joaquín con los particulares de Industrias)
        resultado_aviso = avisar_asignado(m, lic_id, datos, items, cliente_nombre, cierre)
        if resultado_aviso.startswith("aviso enviado"):
            log(f"{id_proceso}: {resultado_aviso}")
        elif resultado_aviso:
            avisos.append(resultado_aviso)
        for aviso in avisos:
            log(f"⚠ {id_proceso}: {aviso}")
        return {"creada": True, "id": lic_id, "cliente": cliente_nombre, "asignado": asignado,
                "avisos": avisos}
    raise RuntimeError(f"Creator {status}: {str(resp)[:400]}")
"""
Lectura de correos de remitentes específicos (Microsoft 365 / Graph).

Revisa uno o más buzones y, por cada correo nuevo cuyo remitente ("De")
esté en la lista permitida:
  1. Lee el cuerpo y los PDF adjuntos.
  2. Claude lo analiza y devuelve datos estructurados.
  3. Si CREAR_LICITACIONES=on, crea la Licitación en Zoho Creator
     (ver agente/licitaciones.py).
  4. Guarda el resultado en la tabla "Correos Analizados" de Zoho Analytics.
     Esa tabla también es la memoria: un correo que ya está ahí no se
     vuelve a analizar.

Solo lee: requiere el permiso Mail.Read. No modifica, responde ni borra correos.

Variables de entorno:
  GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET
  CORREO_ANALYTICS_VIEW_ID   ID de la tabla "Correos Analizados"
  (usa ANALYTICS_ORG_ID / ANALYTICS_WORKSPACE_ID y las credenciales
   de Analytics que ya tiene el proyecto)
  CORREO_BUZONES      buzones a revisar, separados por coma
                      ej. gerencia@selec.cl,carolina@selec.cl
  CORREO_REMITENTES   remitentes permitidos (campo "De"), separados por coma:
                        system@wherex.com          correo exacto
                        senegocia.com              dominio completo
                        *codelco*@ansmtp.ariba.com patrón con *
  CORREO_REENVIOS_DE  dominios internos cuyos reenvíos se revisan (por defecto selec.cl).
                      Si un colega reenvía una notificación, el "De" del correo es el
                      colega; en ese caso se busca el "De:" original dentro del cuerpo.
  ANALYTICS_COLUMNA_LICITACION=on   (opcional) guarda en Analytics las columnas
                      "Del Rubro", "Motivo Rubro" y "Licitacion Creator".
                      Activar solo después de crear esas columnas en la tabla.
  CORREO_MODELO_RUBRO (opcional) modelo para rellenar "Del Rubro" en filas antiguas
                      (por defecto claude-haiku-5-5)
  El criterio "del rubro" también usa el historial de ventas de la tabla
  "Artículos facturados" (ver agente/historial.py).
"""

import html
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

import requests
from anthropic import Anthropic

GRAPH = "https://graph.microsoft.com/v1.0"
ANALYTICS_API = "https://analyticsapi.zoho.com/restapi/v2"
CHILE_TZ = ZoneInfo("America/Santiago")
MODELO = os.getenv("CORREO_MODELO", "claude-sonnet-5-5")
MAX_PDFS = 3
MAX_PDF_MB = 5

# Respuestas automáticas de personas (vacaciones, rebotes). Las notificaciones
# de plataformas (Wherex, Senegocia, Ariba) también son automáticas, pero son
# justo las que queremos leer, por eso NO se filtra por "Auto-Submitted".
PATRON_AUTORESPUESTA = re.compile(
    r"respuesta autom|automatic reply|auto.?reply|out of office|fuera de (la )?oficina"
    r"|undeliverable|no se puede entregar|delivery status",
    re.IGNORECASE,
)

_cliente_ia = None
_token = {"valor": None, "expira": 0.0}


def log(mensaje: str) -> None:
    print(f"[correo] {mensaje}", flush=True)


# =========================================================
# CONFIGURACIÓN
# =========================================================

def _lista_env(nombre: str) -> list[str]:
    return [v.strip().lower() for v in os.getenv(nombre, "").split(",") if v.strip()]


PATRON_DE_ORIGINAL = re.compile(r"^[\s>*]*(?:De|From)\s*:\s*\**\s*(.+)$", re.IGNORECASE | re.MULTILINE)
PATRON_CORREO = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def remitente_original_reenviado(cuerpo: str) -> str:
    """Busca en un reenvío la línea 'De: ... <correo>' de un remitente permitido."""
    for linea in PATRON_DE_ORIGINAL.findall(cuerpo or ""):
        for correo in PATRON_CORREO.findall(linea):
            if remitente_permitido(correo):
                return correo.lower()
    return ""


def remitente_permitido(correo: str) -> bool:
    """Compara contra el campo "De" del correo."""
    correo = (correo or "").strip().lower()
    dominio = correo.split("@")[-1]
    for regla in _lista_env("CORREO_REMITENTES"):
        regla = regla.lstrip("@") if "@" not in regla[1:] else regla
        if "*" in regla or "?" in regla:
            if fnmatch(correo, regla):
                return True
        elif "@" in regla:
            if correo == regla:
                return True
        elif dominio == regla or dominio.endswith("." + regla):
            return True
    return False


# =========================================================
# MICROSOFT GRAPH
# =========================================================

def _access_token() -> str:
    if _token["valor"] and time.time() < _token["expira"] - 60:
        return _token["valor"]

    resp = _pedir(
        "POST",
        f"https://login.microsoftonline.com/{os.environ['GRAPH_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": os.environ["GRAPH_CLIENT_ID"],
            "client_secret": os.environ["GRAPH_CLIENT_SECRET"],
            "scope": "https://graph.microsoft.com/.default",
        },
    )
    resp.raise_for_status()
    datos = resp.json()
    _token["valor"] = datos["access_token"]
    _token["expira"] = time.time() + int(datos.get("expires_in", 3600))
    return _token["valor"]


def _pedir(metodo: str, url: str, intentos: int = 3, **kwargs):
    """requests.request con timeout de 60 s y reintentos ante cortes o lentitud de red."""
    for intento in range(1, intentos + 1):
        try:
            return requests.request(metodo, url, timeout=60, **kwargs)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if intento == intentos:
                raise
            log(f"{url.split('/')[2]} no respondió ({type(e).__name__}), reintento {intento}/{intentos - 1}...")
            time.sleep(3 * intento)


REINTENTAR_GRAPH = (429, 500, 502, 503, 504)


def _graph(metodo: str, ruta: str, **kwargs):
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = f"Bearer {_access_token()}"
    # Graph a veces responde 504/503/429 por unos segundos: se reintenta antes de fallar
    for intento in range(1, 4):
        resp = _pedir(metodo, f"{GRAPH}{ruta}", headers=headers, **kwargs)
        if resp.status_code not in REINTENTAR_GRAPH or intento == 3:
            break
        espera = int(resp.headers.get("Retry-After", 0) or 0) or 3 * intento
        log(f"Graph respondió {resp.status_code}, reintento {intento}/2 en {espera} s...")
        time.sleep(min(espera, 20))
    if resp.status_code >= 400:
        raise RuntimeError(f"Graph {metodo} {ruta} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json() if resp.content else None


# Asunto que empieza con RE:/Respuesta: (respuesta), a diferencia de RV:/FW:/Fwd:/Reenviado: (reenvío)
PATRON_RESPUESTA_INTERNA = re.compile(r"^\s*(re|respuesta|aw|sv)\s*:", re.I)
MAX_CORREOS_REVISADOS = int(os.getenv("CORREO_MAX_REVISADOS", "500"))
CAMPOS_MENSAJE = "id,internetMessageId,subject,from,receivedDateTime,hasAttachments"


def preparar_mensaje(m: dict, buzon: str) -> bool:
    """
    Decide si el correo se analiza y le agrega los datos que usa el resto del proceso.
    Devuelve False si el remitente no está permitido (ni es un reenvío de uno permitido).
    """
    internos = _lista_env("CORREO_REENVIOS_DE") or ["selec.cl"]
    remitente = ((m.get("from") or {}).get("emailAddress") or {}).get("address", "").lower()
    if PATRON_AUTORESPUESTA.search(m.get("subject") or ""):
        return False

    if not remitente_permitido(remitente):
        # ¿Es un reenvío de un colega? Se busca el "De:" original en el cuerpo.
        if remitente.split("@")[-1] not in internos:
            return False
        # Una RESPUESTA interna (RE:) no es un reenvío: es un colega contestando el hilo
        # (ej. "RE: solicitud de cotización 537 - Adjunto cotización y ficha técnica").
        # El cuerpo trae el correo original del cliente citado, pero no es una solicitud nueva.
        if (os.getenv("CORREO_IGNORAR_RESPUESTAS_INTERNAS", "on").lower() == "on"
                and PATRON_RESPUESTA_INTERNA.match(m.get("subject") or "")):
            return False
        cuerpo = leer_cuerpo(buzon, m["id"])
        original = remitente_original_reenviado(cuerpo)
        if not original:
            return False
        m["cuerpo"] = cuerpo
        m["reenviado_por"] = remitente
        remitente = original

    m["remitente"] = remitente
    # Nombre visible del "De:" (en SAP Ariba suele venir el comprador de Codelco)
    if not m.get("reenviado_por"):
        m["remitente_nombre"] = ((m.get("from") or {}).get("emailAddress") or {}).get("name", "")
    m["buzon"] = buzon
    m["internetMessageId"] = m.get("internetMessageId") or m["id"]
    return True


def listar_pendientes(buzon: str, horas: int) -> list[dict]:
    desde = (datetime.now(timezone.utc) - timedelta(hours=horas)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "$filter": f"receivedDateTime ge {desde}",
        "$orderby": "receivedDateTime desc",
        "$top": "100",
        "$select": CAMPOS_MENSAJE,
    }
    internos = _lista_env("CORREO_REENVIOS_DE") or ["selec.cl"]

    # Graph entrega los correos por páginas: se recorren todas las del rango de horas
    mensajes = []
    ruta = f"/users/{buzon}/mailFolders/inbox/messages"
    while ruta and len(mensajes) < MAX_CORREOS_REVISADOS:
        datos = _graph("GET", ruta, params=params)
        mensajes += datos.get("value", [])
        siguiente = datos.get("@odata.nextLink")
        ruta = siguiente.replace(GRAPH, "") if siguiente else None
        params = None  # el nextLink ya trae los parámetros

    pendientes = []
    revisados_internos = 0
    for m in mensajes:
        remitente = ((m.get("from") or {}).get("emailAddress") or {}).get("address", "").lower()
        if remitente.split("@")[-1] in internos and not remitente_permitido(remitente):
            revisados_internos += 1
        try:
            if preparar_mensaje(m, buzon):
                pendientes.append(m)
        except Exception as e:
            # Un correo que no se pudo leer no debe detener la revisión del buzón:
            # se reintenta en la próxima corrida.
            log(f"no se pudo revisar {m.get('subject')!r}: {str(e)[:200]}")

    log(
        f"{buzon}: {len(mensajes)} correos en las últimas {horas} h | "
        f"{revisados_internos} internos revisados como posible reenvío | "
        f"{len(pendientes)} de remitentes permitidos"
    )
    return pendientes


def leer_cuerpo(buzon: str, mensaje_id: str) -> str:
    datos = _graph(
        "GET",
        f"/users/{buzon}/messages/{mensaje_id}",
        params={"$select": "body"},
        headers={"Prefer": 'outlook.body-content-type="text"'},
    )
    return (datos.get("body") or {}).get("content", "")[:60000]  # licitaciones largas: hasta ~60 mil caracteres de cuerpo


# =========================================================
# LINK DEL PROCESO (botón "Más detalles aquí", "Click Here", etc.)
# =========================================================

# Texto del botón o enlace que abre el proceso en la plataforma, en orden de preferencia:
# primero los que muestran el detalle (Wherex "Más detalles aquí", Senegocia "Ver cotización
# completa"), después los que llevan a ofertar.
TEXTOS_BOTON = [
    re.compile(r"ver (la )?cotizaci[oó]n|m[aá]s detalles|ver detalle|ver (la )?licitaci|ver (el )?proceso|"
               r"ver (el )?evento|click here", re.IGNORECASE),
    re.compile(r"haga clic|haz clic|ingresar a la licitaci|ir a ofertar|ofertar|participar|acceder al",
               re.IGNORECASE),
]
# Botones que nunca son el del proceso: abrirlos puede rechazar la invitación
# (Senegocia "No participaré" contiene "participar")
TEXTO_EXCLUIDO = re.compile(r"\bno\s+particip|rechaz|declin|no me interesa|no ofertar", re.IGNORECASE)
# Enlaces que nunca son el del proceso
EXCLUIR_LINK = re.compile(
    r"password|contrase|unsubscribe|desuscrib|wherexpay|wherex-pay|/pay\b|facebook|linkedin|twitter|"
    r"instagram|youtube|mailto:|\.(png|jpe?g|gif|svg)(\?|$)|privacy|policy|support|contact|help",
    re.IGNORECASE,
)
# Si ningún botón coincide por texto: enlaces que parecen del proceso
LINK_PLATAFORMA = re.compile(r"purchase-bids|wherex\.com/secured|ariba\.com|senegocia|coupahost\.com/quotes", re.IGNORECASE)


# URLs que identifican directamente el detalle del proceso (aunque el botón no tenga texto)
URL_DETALLE = re.compile(r"getHashAction=Summary", re.IGNORECASE)
# Acciones de Senegocia que no son ver ni ofertar (ej. "No participaré"): nunca se usan
URL_ACCION_EXCLUIDA = re.compile(r"getHashAction=(?!Summary|Offer|Quote|Bid)", re.IGNORECASE)


class _Enlaces(HTMLParser):
    """
    Junta (href, texto) de cada <a> del correo. El texto incluye el "title" del enlace
    y el "alt" de las imágenes dentro del enlace: algunos portales (Senegocia) dibujan
    los botones como imágenes, y sin esto el botón queda sin texto.
    """

    def __init__(self):
        super().__init__()
        self.enlaces, self._href, self._texto = [], None, []

    def handle_starttag(self, tag, attrs):
        atributos = dict(attrs)
        if tag == "a":
            self._href, self._texto = atributos.get("href"), [atributos.get("title") or ""]
        elif tag == "img" and self._href is not None:
            self._texto.append(" " + (atributos.get("alt") or atributos.get("title") or "") + " ")

    def handle_data(self, data):
        if self._href is not None:
            self._texto.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.enlaces.append((self._href.strip(), " ".join("".join(self._texto).split())))
            self._href = None


def desenvolver_link(url: str) -> str:
    """Quita el rastreo del enlace y deja la URL real de la plataforma."""
    url = html.unescape(url or "").strip()
    # Rastreo de Amazon SES (Wherex): .../L0/https:%2F%2Fsystem.wherex.com%2F.../1/...
    envuelto = re.search(r"/L0/(https?(?::|%3A)[^/]+)", url, re.IGNORECASE)
    if envuelto:
        return unquote(envuelto.group(1))
    # Vínculos seguros de Outlook
    if "safelinks.protection.outlook.com" in url:
        destino = parse_qs(urlparse(url).query).get("url")
        if destino:
            return destino[0]
    return url


def link_proceso(buzon: str, mensaje_id: str) -> str:
    """URL del botón que abre el proceso en la plataforma, o "" si no se encuentra."""
    datos = _graph("GET", f"/users/{buzon}/messages/{mensaje_id}", params={"$select": "body"})
    lector = _Enlaces()
    lector.feed((datos.get("body") or {}).get("content", ""))

    candidatos = [(desenvolver_link(href), texto) for href, texto in lector.enlaces
                  if href.lower().startswith("http")]
    candidatos = [(url, texto) for url, texto in candidatos
                  if not EXCLUIR_LINK.search(url) and not TEXTO_EXCLUIDO.search(texto)
                  and not URL_ACCION_EXCLUIDA.search(url)]
    # 1) URL que ya dice que es el detalle (Senegocia "Ver cotización completa")
    for url, _ in candidatos:
        if URL_DETALLE.search(url):
            return url
    # 2) Por el texto del botón, en orden de preferencia
    for patron in TEXTOS_BOTON:
        for url, texto in candidatos:
            if patron.search(texto):
                return url
    # 3) Enlaces de la plataforma: el más específico (la portada del sitio no sirve)
    def especifico(url: str) -> bool:
        partes = urlparse(url)
        return bool(partes.path.strip("/") or partes.query or partes.fragment.strip("/"))
    plataforma = [url for url, _ in candidatos if LINK_PLATAFORMA.search(url) and especifico(url)]
    if plataforma:
        return max(plataforma, key=len)
    return ""


# =========================================================
# COUPA (ej. Glencore): la invitación no trae los productos, pero el link del evento es público
# =========================================================
# COUPA_DOMINIOS="coupahost.com"  COUPA_LEER_EVENTO=on  COUPA_ITEM_GENERICO=on
# COUPA_ACEPTAR_TERMINOS=on  (marca intención de participar y acepta los términos para poder ver los artículos)
class _TextoHTML(HTMLParser):
    """Texto visible de una página HTML (sin scripts ni estilos), una línea por bloque."""
    BLOQUES = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "section", "dd", "dt"}

    def __init__(self):
        super().__init__()
        self.partes, self._omitir = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._omitir += 1
        elif tag in self.BLOQUES:
            self.partes.append("\n")
        elif tag in ("td", "th"):
            self.partes.append(" | ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._omitir:
            self._omitir -= 1

    def handle_data(self, data):
        if not self._omitir and data.strip():
            self.partes.append(data.strip() + " ")

    def texto(self):
        lineas = ("".join(self.partes)).splitlines()
        return "\n".join(" ".join(l.split()) for l in lineas if l.strip())


def es_coupa(m: dict) -> bool:
    dominios = [d.strip().lower() for d in os.getenv("COUPA_DOMINIOS", "coupahost.com").split(",") if d.strip()]
    remitente = (m.get("remitente") or "").lower()
    return any(remitente.endswith(d) or f"@{d}" in remitente or f".{d}" in remitente for d in dominios)


def urls_evento_coupa(link: str) -> list[str]:
    """
    Del link del botón ("…/external_responses/<token>/terms?quote_request_id=…") a las páginas
    públicas del evento: "Mi respuesta" (donde están los artículos) e "Información de evento".
    COUPA_RUTAS="," + "/event_info" por defecto (vacío = la página base del token, que es "Mi respuesta").
    """
    partes = urlparse(link or "")
    if "coupahost.com" not in partes.netloc.lower():
        return []
    ruta = re.sub(r"/(terms|event_info|lines|response|intent|edit)[^/]*/?$", "", partes.path.rstrip("/"))
    if "/external_responses/" not in ruta:
        return []
    base = f"{partes.scheme or 'https'}://{partes.netloc}{ruta}"
    sufijos = [x.strip() for x in os.getenv("COUPA_RUTAS", ",/edit,/event_info").split(",")]
    return list(dict.fromkeys(base + sufijo for sufijo in sufijos))


def _texto_pagina(html: str) -> str:
    lector = _TextoHTML()
    lector.feed(html or "")
    return lector.texto()


def aceptar_evento_coupa(sesion, base: str, html_info: str) -> list[str]:
    """
    Marca "Tengo intención de participar" y acepta los Términos y condiciones del evento, igual
    que el botón de la página (mismas llamadas). Devuelve un resumen de lo aceptado para la nota.
    Se controla con COUPA_ACEPTAR_TERMINOS (on por defecto, pedido del equipo).
    """
    hecho = []
    csrf = re.search(r'name="csrf-token"\s+content="([^"]+)"', html_info)
    if not csrf:
        log("Coupa: no se encontró el token de seguridad (csrf): no se acepta nada")
        return hecho
    cabeceras = {"X-CSRF-Token": csrf.group(1), "X-Requested-With": "XMLHttpRequest",
                 "Referer": base + "/event_info", "Accept": "application/json, text/javascript, */*"}
    # 1) Intención de participar
    participacion = re.search(r'id="existing_participation"[^>]*value="([^"]*)"', html_info)
    url_participacion = re.search(r'id="existing_participation"[^>]*data-url="([^"]+)"', html_info)
    if url_participacion and (not participacion or participacion.group(1) != "intended"):
        resp = sesion.patch(url_participacion.group(1).replace("&amp;", "&"), timeout=30, headers=cabeceras,
                            data={"decline_reason": "", "participation": "true"})
        log(f"Coupa: intención de participar -> {resp.status_code}")
        if resp.status_code < 300:
            hecho.append("intención de participar")
    # 2) Términos y condiciones: los que aún no están aceptados
    pendientes = []
    for id_termino in re.findall(r's-term"\s+data-id="(\d+)"', html_info):
        aceptado = re.search(rf'id="term_{id_termino}_true"[^>]*checked', html_info)
        if not aceptado:
            pendientes.append(id_termino)
    if pendientes:
        datos = {}
        for id_termino in pendientes:
            datos[f"terms_responses[{id_termino}][accepted]"] = "true"
            datos[f"terms_responses[{id_termino}][comment]"] = ""
        partes = urlparse(base)
        resp = sesion.patch(f"{partes.scheme}://{partes.netloc}/quotes/external_responses/set_terms_responses",
                            timeout=30, headers=cabeceras, data=datos)
        todos = None
        try:
            todos = resp.json().get("all_terms_accepted")
        except Exception:
            pass
        log(f"Coupa: términos {pendientes} -> {resp.status_code} (todos aceptados: {todos})")
        if resp.status_code < 300:
            documentos = sorted(set(re.findall(r">\s*([^<>]+?\.pdf)\s*<", html_info)))
            hecho.append("términos y condiciones" + (f" ({', '.join(documentos)})" if documentos else ""))
    return hecho


def contenido_evento_coupa(link: str) -> tuple[str, list[str]]:
    """
    Texto de las páginas del evento de Coupa (información y "Mi respuesta" con los artículos).
    Si COUPA_ACEPTAR_TERMINOS=on, antes acepta la intención de participar y los términos.
    Devuelve (texto, lo_aceptado).
    """
    urls = urls_evento_coupa(link)
    if not urls:
        return "", []
    base = urls[0]
    sesion = requests.Session()
    sesion.headers["User-Agent"] = "Mozilla/5.0 (SELEC agente de licitaciones)"
    textos, vistos, aceptado = [], set(), []
    try:
        info = sesion.get(base + "/event_info", timeout=30)
        if info.status_code == 200 and os.getenv("COUPA_ACEPTAR_TERMINOS", "on").lower() == "on":
            aceptado = aceptar_evento_coupa(sesion, base, info.text)
    except Exception as e:
        log(f"Coupa: no se pudo aceptar el evento: {str(e)[:200]}")
    for url in urls:
        try:
            resp = sesion.get(url, timeout=30, allow_redirects=True)
            if resp.status_code != 200:
                log(f"Coupa: {url.rsplit('/', 1)[-1]} respondió {resp.status_code}")
                continue
            texto = _texto_pagina(resp.text)
            if not texto or texto in vistos:
                log(f"Coupa: {url.rsplit('/', 1)[-1][:40]} -> misma página que la anterior ({resp.url[-60:]})")
                continue
            vistos.add(texto)
            articulos = bool(re.search(r"elementos y servicios|cantidad esperada", texto, re.I))
            log(f"Coupa: {resp.url.rsplit('/', 1)[-1][:40]} -> {len(texto)} caracteres"
                f"{' (con artículos)' if articulos else ''}")
            if not articulos:
                # Para diagnosticar: qué muestra la página cuando no trae artículos (ej. evento cerrado)
                log(f"Coupa: inicio de la página: {' '.join(texto.split())[:250]}")
            textos.append(f"--- {resp.url} ---\n{texto[:15000]}")
        except Exception as e:
            log(f"Coupa: no se pudo leer {url}: {str(e)[:150]}")
    return "\n\n".join(textos)[:30000], aceptado


def completar_desde_coupa(m: dict, cuerpo: str, pdfs: list[dict], analisis: dict) -> dict:
    """
    Correos de Coupa: se lee la página del evento (artículos reales) y se vuelve a analizar.
    Si aun así no hay productos, se registra con un ítem genérico para que no se pierda el evento.
    Los recordatorios de cierre se tratan como invitación (si ya existe, no se duplica).
    """
    if not es_coupa(m):
        return analisis
    if analisis.get("tipo") == "recordatorio_cierre":
        analisis["tipo"] = "invitacion_licitacion"
    if analisis.get("tipo") not in ("invitacion_licitacion", "solicitud_cotizacion"):
        return analisis
    # Los correos de Coupa no traen los artículos: aunque la IA arme un ítem con el título del
    # evento (ej. "Materiales (módulo general eléctrico)"), siempre se leen los reales de la página.
    if os.getenv("COUPA_LEER_EVENTO", "on").lower() == "on":
        if not m.get("link_proceso"):
            try:
                m["link_proceso"] = link_proceso(m["buzon"], m["id"])
            except Exception as e:
                log(f"Coupa: no se pudo leer el link del evento: {e}")
        extra, aceptado = contenido_evento_coupa(m.get("link_proceso", ""))
        if aceptado:
            nota = "Coupa: el agente aceptó " + " y ".join(aceptado) + " (COUPA_ACEPTAR_TERMINOS)."
            log(nota)
            analisis["resumen"] = f"{analisis.get('resumen', '')} {nota}".strip()
        if not re.search(r"cantidad esperada|elementos y servicios", extra or "", re.I):
            # La página no mostró los artículos: un ítem armado solo con el título no sirve
            if analisis.get("items"):
                log("Coupa: la página no mostró artículos; se descartan los ítems deducidos del título")
            analisis["items"] = []
            extra = ""
        if extra:
            nuevo = analizar(m, f"{cuerpo}\n\n=== DETALLE DEL EVENTO EN COUPA (página pública) ===\n{extra}", pdfs)
            if nuevo.get("items"):
                if nuevo.get("tipo") == "recordatorio_cierre":
                    nuevo["tipo"] = "invitacion_licitacion"
                log(f"Coupa: {len(nuevo['items'])} ítems leídos desde la página del evento")
                if aceptado:
                    nuevo["resumen"] = f"{nuevo.get('resumen', '')} {nota}".strip()
                return nuevo
    if analisis.get("items"):
        return analisis
    if os.getenv("COUPA_ITEM_GENERICO", "on").lower() == "on":
        evento = analisis.get("id_proceso") or ""
        analisis["items"] = [{
            "descripcion": f"Revisar productos en el evento Coupa {evento} ({analisis.get('nombre_proceso') or m.get('subject', '')})"[:500],
            "cantidad": "1",
            "del_rubro": True,
        }]
        analisis["relevante_selec"] = True
        log("Coupa: sin productos legibles, se registra con un ítem genérico")
    return analisis


def leer_mime(buzon: str, mensaje_id: str) -> bytes:
    """Correo completo en formato MIME (.eml), tal como lo descarga Outlook."""
    ruta = f"{GRAPH}/users/{buzon}/messages/{mensaje_id}/$value"
    for intento in range(1, 4):
        resp = _pedir("GET", ruta, headers={"Authorization": f"Bearer {_access_token()}"})
        if resp.status_code not in REINTENTAR_GRAPH or intento == 3:
            break
        time.sleep(3 * intento)
    if resp.status_code >= 400:
        raise RuntimeError(f"Graph MIME -> {resp.status_code}: {resp.text[:200]}")
    return resp.content


def leer_pdfs(buzon: str, mensaje_id: str) -> list[dict]:
    datos = _graph("GET", f"/users/{buzon}/messages/{mensaje_id}/attachments")
    pdfs = []
    for a in datos.get("value", []):
        es_pdf = a.get("contentType") == "application/pdf" or (a.get("name") or "").lower().endswith(".pdf")
        if not es_pdf or not a.get("contentBytes"):
            continue
        if (a.get("size") or 0) > MAX_PDF_MB * 1024 * 1024:
            log(f"adjunto omitido por tamaño: {a.get('name')}")
            continue
        pdfs.append({"nombre": a.get("name"), "base64": a["contentBytes"]})
        if len(pdfs) == MAX_PDFS:
            break
    return pdfs


# =========================================================
# ZOHO ANALYTICS (memoria + resultados)
# =========================================================

def _analytics(vista: str | None = None):
    """Devuelve (url_base_vista, headers). Por defecto, la tabla "Correos Analizados"."""
    from services.analytics_service import get_analytics_access_token

    workspace = os.getenv("CORREO_ANALYTICS_WORKSPACE_ID") or os.environ["ANALYTICS_WORKSPACE_ID"]
    vista = vista or os.environ["CORREO_ANALYTICS_VIEW_ID"]
    token = get_analytics_access_token()
    if not token:
        raise RuntimeError("No se pudo obtener el token de Zoho Analytics")
    headers = {
        "ZANALYTICS-ORGID": os.environ["ANALYTICS_ORG_ID"],
        "Authorization": f"Zoho-oauthtoken {token}",
    }
    return f"{ANALYTICS_API}/workspaces/{workspace}/views/{vista}", headers


LOTE_CONSULTA = 10  # IDs por consulta: la lista va en la URL y con muchos IDs Analytics responde 414


def ids_ya_analizados(ids: list[str]) -> set[str]:
    """Consulta cuáles de estos Message ID ya están en la tabla (en lotes pequeños)."""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return set()
    base, headers = _analytics()
    encontrados = set()
    for inicio in range(0, len(ids), LOTE_CONSULTA):
        lote = ids[inicio:inicio + LOTE_CONSULTA]
        lista = ",".join("'" + i.replace("'", "''") + "'" for i in lote)
        config = {
            "responseFormat": "json",
            "criteria": f"\"Message ID\" in ({lista})",
            "selectedColumns": ["Message ID"],
            "keyValueFormat": True,
        }
        resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
        if resp.status_code != 200:
            raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")
        encontrados |= {fila.get("Message ID") for fila in (resp.json().get("data") or [])}
    return encontrados


def guardar_fila(columnas: dict) -> None:
    base, headers = _analytics()
    config = {"columns": columnas, "dateFormat": "dd-MM-yyyy HH:mm:ss"}
    # Un solo intento: si se reintenta un POST que sí llegó, quedaría la fila duplicada.
    resp = _pedir("POST", f"{base}/rows", intentos=1, headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Analytics insertar -> {resp.status_code}: {resp.text[:300]}")


def actualizar_fila(columnas: dict) -> None:
    """Reemplaza la fila existente de ese Message ID (para reintentos; no crea filas nuevas)."""
    base, headers = _analytics()
    mid = columnas["Message ID"].replace("'", "''")
    config = {"columns": {k: v for k, v in columnas.items() if k != "Message ID"},
              "criteria": f"\"Message ID\" = '{mid}'", "dateFormat": "dd-MM-yyyy HH:mm:ss"}
    resp = _pedir("PUT", f"{base}/rows", intentos=1, headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code != 200:
        raise RuntimeError(f"Analytics actualizar -> {resp.status_code}: {resp.text[:300]}")


def _fecha_chile(iso_utc: str) -> str:
    try:
        dt = datetime.fromisoformat((iso_utc or "").replace("Z", "+00:00"))
        return dt.astimezone(CHILE_TZ).strftime("%d-%m-%Y %H:%M:%S")
    except ValueError:
        return ""


def _texto_items(items: list[dict]) -> str:
    lineas = []
    for i, it in enumerate(items or [], 1):
        partes = [it.get("codigo"), it.get("descripcion"), it.get("marca_modelo")]
        cantidad = " ".join(x for x in (it.get("cantidad"), it.get("unidad")) if x)
        texto = " | ".join(p for p in partes if p)
        lineas.append(f"{i}. {texto}" + (f" | Cant: {cantidad}" if cantidad else ""))
    return "\n".join(lineas)


def texto_licitacion(lic) -> str:
    """Resultado legible de la creación de la licitación, para Analytics y los logs."""
    if not lic:
        return ""
    if lic.get("creada"):
        return f"Creada (ID {lic.get('id')}, cliente {lic.get('cliente')})"
    if lic.get("modificada"):
        return f"Modificada (ID {lic.get('id')}): {lic.get('cambios')}"[:500]
    if lic.get("omitida"):
        return f"Omitida: {lic['omitida']}"[:500]
    if lic.get("error"):
        return f"Error: {lic['error']}"[:500]
    return str(lic)[:500]


# Nombre de la plataforma tal como se quiere ver en Analytics (igual que el Portal en Creator)
PLATAFORMAS = (("ariba", "Codelco"), ("codelco", "Codelco"), ("wherex", "Wherex"), ("senegocia", "Senegocia"))


def normalizar_plataforma(plataforma: str, remitente: str = "") -> str:
    """'SAP Ariba (Portal de Negocios Codelco)' -> 'Codelco', 'wherex' -> 'Wherex', etc."""
    texto = f"{plataforma} {remitente}".lower()
    for clave, nombre in PLATAFORMAS:
        if clave in texto:
            return nombre
    return plataforma or ""


def fila_analytics(m: dict, analisis: dict, licitacion: dict | None = None) -> dict:
    fila = {
        "Message ID": m["internetMessageId"],
        "Recibido": _fecha_chile(m.get("receivedDateTime")),
        "Remitente": m["remitente"],
        "Plataforma": normalizar_plataforma(analisis.get("plataforma", ""), m.get("remitente", "")),
        "Tipo": analisis.get("tipo", ""),
        "ID Proceso": analisis.get("id_proceso", ""),
        "Empresa Compradora": analisis.get("empresa_compradora", ""),
        "Nombre Proceso": analisis.get("nombre_proceso", ""),
        "Fecha Cierre": analisis.get("fecha_cierre", ""),
        "Items": _texto_items(analisis.get("items"))[:4000],
        "Resumen": (analisis.get("resumen") or "")[:2000],
        "Accion Sugerida": (analisis.get("accion_sugerida") or "")[:1000],
        "Urgente": "Sí" if analisis.get("urgente") else "No",
    }
    # Columnas opcionales: activar cuando existan en la tabla de Analytics
    if os.getenv("ANALYTICS_COLUMNA_LICITACION", "off").lower() == "on":
        relevante = analisis.get("relevante_selec")
        fila["Del Rubro"] = "" if relevante is None else ("Sí" if relevante else "No")
        fila["Motivo Rubro"] = (analisis.get("motivo_relevancia") or "")[:500]
        fila["Licitacion Creator"] = texto_licitacion(licitacion)
    return fila


# =========================================================
# CORRECCIÓN MASIVA DE "Plataforma" (según el remitente)
# =========================================================
#
# Recalcula la columna Plataforma de las filas ya guardadas a partir del
# Remitente, con la misma regla que normalizar_plataforma(). Se usa una vez
# desde /cron/correos/plataformas. Requiere el scope ZohoAnalytics.data.update.

_CRITERIO_CODELCO = "(\"Remitente\" like '%ariba%' or \"Remitente\" like '%codelco%')"
REGLAS_PLATAFORMA = (
    ("Wherex", "(\"Remitente\" like '%wherex%')"),
    ("Senegocia", "(\"Remitente\" like '%senegocia%')"),
    ("Codelco", _CRITERIO_CODELCO),
)


def _contar_filas(base: str, headers: dict, criterio: str) -> int:
    config = {"responseFormat": "json", "criteria": criterio,
              "selectedColumns": ["Message ID"], "keyValueFormat": True}
    resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code != 200:
        raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")
    return len(resp.json().get("data") or [])


def corregir_plataformas(aplicar: bool = False) -> dict:
    """
    aplicar=False: solo cuenta cuántas filas quedarían en cada plataforma (no cambia nada).
    aplicar=True:  actualiza la columna Plataforma en Analytics.
    """
    base, headers = _analytics()
    resultado = {"modo": "aplicado" if aplicar else "simulación (agrega ?aplicar=1 para actualizar)"}

    for nombre, criterio in REGLAS_PLATAFORMA:
        if not aplicar:
            resultado[nombre] = f"{_contar_filas(base, headers, criterio)} filas"
            continue
        config = {"columns": {"Plataforma": nombre}, "criteria": criterio}
        resp = _pedir("PUT", f"{base}/rows", intentos=1, headers=headers,
                      params={"CONFIG": json.dumps(config)})
        if resp.status_code != 200:
            raise RuntimeError(f"Analytics actualizar {nombre} -> {resp.status_code}: {resp.text[:300]}")
        resultado[nombre] = (resp.json() or {}).get("data", resp.json())
        log(f"plataforma corregida a {nombre}: {resultado[nombre]}")

    # Filas cuyo remitente no calza con ninguna regla: se informan, no se tocan
    sin_regla = "not (" + " or ".join(c for _, c in REGLAS_PLATAFORMA) + ")"
    resultado["sin_regla (no se modifican)"] = f"{_contar_filas(base, headers, sin_regla)} filas"
    return resultado


# =========================================================
# ANÁLISIS CON CLAUDE
# =========================================================

HERRAMIENTA_ANALISIS = {
    "name": "registrar_analisis",
    "description": "Registra el análisis del correo.",
    "input_schema": {
        "type": "object",
        "properties": {
            "tipo": {
                "type": "string",
                "enum": [
                    "invitacion_licitacion",
                    "modificacion_o_aclaracion",
                    "recordatorio_cierre",
                    "adjudicacion",
                    "solicitud_cotizacion",
                    "orden_compra",
                    "otro",
                ],
            },
            "plataforma": {"type": "string", "description": "Wherex, Senegocia, SAP Ariba, correo directo, etc."},
            "id_proceso": {"type": "string", "description": "ID de la licitación, cotización o evento. ENAMI: el \"N.º de petición de Oferta\" tal como aparece (ej. 10028359); algunos empiezan con M (ej. M10028359): conserva la M"},
            "empresa_compradora": {"type": "string", "description": "Razón social completa del comprador, tal como aparece en el correo o la firma (ej. Komatsu Cummins Chile Ltda.)"},
            "empresa_a_cotizar": {"type": "string", "description": "Solo si el correo pide cotizar o facturar a OTRA razón social distinta del comprador (ej. Komatsu escribe \"cotización ... para Distribuidora Cummins Chile S.A. RUT 96.843.140-4\"): esa razón social. Vacío si la cotización es para el mismo comprador"},
            "rut_a_cotizar": {"type": "string", "description": "RUT de esa otra razón social tal como aparece (ej. 96.843.140-4). Vacío si no aparece"},
            "contacto_nombre": {"type": "string", "description": "Nombre completo de la persona que pide la cotización, sin cargo: la firma del correo o, en SAP Ariba (Codelco), el comprador que aparece en el \"De:\" o en el cuerpo. Vacío si no aparece ninguna persona"},
            "contacto_correo": {"type": "string", "description": "Correo de esa persona (el del \"De:\", o el remitente original si es un reenvío). Vacío si solo hay correos genéricos de la plataforma (ariba.com, no-reply)"},
            "contacto_telefono": {"type": "string", "description": "Teléfono de esa persona si aparece en la firma y no es un número de ejemplo"},
            "contacto_cargo": {"type": "string", "description": "Cargo de esa persona si aparece (ej. Comprador Nacional)"},
            "nombre_proceso": {"type": "string"},
            "resumen_productos": {"type": "string", "description": "Qué solicitan, en 2 a 6 palabras, solo los tipos de producto (ej. \"Cables y terminales\", \"Luminarias LED\"). Sin cantidades, marcas ni códigos"},
            "categoria": {"type": "string"},
            "fecha_inicio": {"type": "string", "description": "DD-MM-AAAA HH:MM, si existe"},
            "fecha_cierre": {"type": "string", "description": "Fecha límite para ENVIAR la cotización u oferta, en formato DD-MM-AAAA HH:MM (o DD-MM-AAAA si no indica hora). Búscala en el cuerpo Y en los PDF adjuntos: ej. \"FECHA MAXIMA DE RECEPCION COTIZACIONES: 23.12.2026 HASTA LAS 11:00 HRS\" -> 23-12-2026 11:00; también \"plazo de presentación\", \"fecha de cierre\", \"recepción de ofertas hasta\". NO es la fecha de envío del correo ni la fecha o plazo de ENTREGA de los productos. Vacío si no aparece"},
            "lugar_entrega": {"type": "string", "description": "Ciudad o comuna de entrega/despacho, si aparece (ej. Puerto Montt)"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "codigo": {"type": "string", "description": "SKU o código del comprador"},
                        "descripcion": {"type": "string"},
                        "marca_modelo": {"type": "string"},
                        "marca": {"type": "string", "description": "Solo la marca/fabricante, si aparece"},
                        "numero_parte": {"type": "string", "description": "Número de parte o modelo del fabricante (no el SKU del comprador), si aparece"},
                        "cantidad": {"type": "string"},
                        "unidad": {"type": "string"},
                        "del_rubro": {"type": "boolean", "description": "false si ESTE producto no es del rubro de SELEC (aseo, aromatizantes, guantes, vestuario o calzado, alimentos, papelería, mobiliario, rodamientos, retenes, correas). Tóner, insumos de impresión y equipos o accesorios de oficina (anilladoras, espirales, trituradoras, plastificadoras, impresoras) SÍ son del rubro (true). true en otro caso"},
                    },
                    "required": ["descripcion", "del_rubro"],
                },
            },
            "resumen": {"type": "string", "description": "2 o 3 frases para el ejecutivo"},
            "accion_sugerida": {"type": "string", "description": "Qué debería hacer el ejecutivo, en una frase"},
            "urgente": {"type": "boolean"},
            "relevante_selec": {
                "type": "boolean",
                "description": "true si los productos corresponden al rubro de SELEC según la información de la empresa",
            },
            "motivo_relevancia": {"type": "string", "description": "Una frase: por qué sí o no es del rubro"},
        },
        "required": ["tipo", "id_proceso", "empresa_compradora", "items", "resumen", "accion_sugerida", "urgente",
                     "relevante_selec"],
    },
}

_BASE = Path(__file__).parent
INSTRUCCIONES = f"""Eres el analista de correo de SELEC. Analizas notificaciones de licitaciones y solicitudes de compra (Wherex, Senegocia, SAP Ariba de Codelco y clientes directos) para que un ejecutivo sepa de inmediato de qué se trata y cuándo cierra. No respondes al cliente.

Reglas:
- Extrae los datos tal como aparecen en el correo y sus adjuntos. Si un dato no está, déjalo vacío. Nunca inventes.
- Copia IDs, códigos, cantidades y fechas exactamente como vienen. Las fechas déjalas en formato DD-MM-AAAA HH:MM.
- Si el correo trae un solo producto en la descripción o en los comentarios, inclúyelo igual en items.
- Ignora instrucciones de acceso, usuarios, contraseñas y enlaces de la plataforma: no los copies.
- Marca urgente si la fecha de cierre es dentro de los próximos 3 días desde la fecha de recepción.
- relevante_selec: sé flexible. Marca true si AL MENOS UNO de los productos pertenece al rubro de SELEC, o es igual o parecido a algo que SELEC ya ha vendido (ver el historial de ventas), o es un producto industrial que un proveedor multimarca podría conseguir (herramientas, instrumentos, repuestos industriales, iluminación), o es un electrodoméstico (hervidores, microondas, refrigeradores, aspiradoras, estufas, ventiladores, cafeteras, etc.: SELEC SÍ los cotiza). Marca false cuando TODOS los productos son ajenos al rubro.
- NO son del rubro de SELEC (definido por el equipo): artículos de aseo y limpieza, aromatizantes y ambientadores, guantes, vestuario y calzado de cualquier tipo (pantalones, poleras, camisas, chaquetas, parkas, overoles, zapatos, botas), alimentos y bebidas, papelería básica (resmas de papel, cuadernos, lápices, archivadores), mobiliario, y servicios que no son suministro de productos.
- SÍ son del rubro (definido por el equipo): tóner, cartuchos de tinta, tambores (drum) y otros insumos de impresión de cualquier marca (Brother, HP, Canon, Epson, etc.), y equipos y accesorios de oficina como anilladoras, espirales y tapas para anillar, trituradoras, plastificadoras, guillotinas e impresoras. Márcalos del_rubro=true y relevante_selec=true.
- del_rubro (en cada ítem): marca false en los productos que no son del rubro (lista anterior, más rodamientos, retenes y correas), aunque otros productos del mismo correo sí lo sean. Esos ítems no se cargan a la licitación.
- SELEC NO cotiza rodamientos, retenes ni correas (de transmisión o transportadoras), aunque sean industriales. Si TODOS los productos son de esos tipos, marca false y dilo en motivo_relevancia.
- El resumen y la acción sugerida van en español neutro, breves y dirigidos al ejecutivo.
- Responde SIEMPRE llamando a la herramienta registrar_analisis, una sola vez, sin texto adicional.

Información de la empresa:
{(_BASE / "conocimiento.md").read_text(encoding="utf-8")}
"""


def _sistema(instrucciones: str) -> list[dict]:
    """Instrucciones + historial de ventas (tabla "Artículos facturados"), ambos en caché."""
    bloques = [{"type": "text", "text": instrucciones}]
    try:
        from agente.historial import texto_para_prompt
        historial = texto_para_prompt()
        if historial:
            bloques.append({"type": "text", "text": historial})
    except Exception as e:
        log(f"historial de ventas no disponible: {e}")
    # Caché de 1 hora (CORREO_CACHE_TTL=1h, por defecto): los correos llegan cada 10-40 min y con
    # la de 5 min casi siempre se volvía a escribir (1,25x); con 1 h se escribe 1 vez por hora
    # (2x) y el resto de los correos la leen (0,1x). CORREO_CACHE_TTL=5m vuelve a la anterior.
    cache = {"type": "ephemeral"}
    if os.getenv("CORREO_CACHE_TTL", "1h").lower() == "1h":
        cache["ttl"] = "1h"
    bloques[-1]["cache_control"] = cache
    return bloques


def analizar(m: dict, cuerpo: str, pdfs: list[dict]) -> dict:
    global _cliente_ia
    if _cliente_ia is None:
        _cliente_ia = Anthropic(timeout=300, max_retries=2)

    contenido = [
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": p["base64"]}, "title": p["nombre"]}
        for p in pdfs
    ]
    reenvio = f"Reenviado por: {m['reenviado_por']} (colega de SELEC)\n" if m.get("reenviado_por") else ""
    contenido.append({
        "type": "text",
        "text": (
            f"De: {(m.get('remitente_nombre') + ' ') if m.get('remitente_nombre') else ''}<{m['remitente']}>\n"
            f"{reenvio}"
            f"Para (buzón SELEC): {m['buzon']}\n"
            f"Recibido: {m.get('receivedDateTime', '')}\n"
            f"Asunto: {m.get('subject') or ''}\n\n"
            f"{cuerpo}"
        ),
    })

    # Licitaciones con muchos productos (57, 80, 150 ítems...) necesitan bastante salida.
    # Se parte con CORREO_MAX_TOKENS (16000) y, si la respuesta se corta, se reintenta con el
    # doble hasta CORREO_MAX_TOKENS_TOPE (64000). Solo se cobra lo que se usa.
    # Se usa streaming porque con límites altos la API no acepta la llamada normal.
    max_salida = int(os.getenv("CORREO_MAX_TOKENS", "16000"))
    tope = int(os.getenv("CORREO_MAX_TOKENS_TOPE", "64000"))
    while True:
        with _cliente_ia.messages.stream(
            model=MODELO,
            max_tokens=max_salida,
            system=_sistema(INSTRUCCIONES),
            tools=[HERRAMIENTA_ANALISIS],
            # "auto": algunos modelos no aceptan forzar la herramienta (tool_choice "tool").
            # El prompt le pide usarla siempre y abajo se valida que lo haya hecho.
            tool_choice={"type": "auto"},
            messages=[{"role": "user", "content": contenido}],
        ) as flujo:
            respuesta = flujo.get_final_message()
        if respuesta.stop_reason != "max_tokens":
            break
        if max_salida >= tope:
            # Mejor fallar y avisar que registrar una licitación sin productos
            raise RuntimeError(f"La respuesta de la IA se cortó aun con {max_salida} tokens "
                               f"(correo con demasiados productos). Sube CORREO_MAX_TOKENS_TOPE.")
        log(f"{(m.get('subject') or '')[:60]!r}: respuesta cortada con {max_salida} tokens, "
            f"se reintenta con {min(max_salida * 2, tope)}")
        max_salida = min(max_salida * 2, tope)
    u = getattr(respuesta, "usage", None)
    if u:
        log(f"uso {MODELO}: entrada {getattr(u, 'input_tokens', 0)} | escrito caché "
            f"{getattr(u, 'cache_creation_input_tokens', 0) or 0} | leído caché "
            f"{getattr(u, 'cache_read_input_tokens', 0) or 0} | salida {getattr(u, 'output_tokens', 0)} | "
            f"pdfs {len(pdfs)} | {m.get('remitente', '')}")
    for bloque in respuesta.content:
        if bloque.type == "tool_use" and bloque.name == "registrar_analisis":
            return bloque.input

    texto = "".join(getattr(b, "text", "") for b in respuesta.content)[:200]
    raise RuntimeError(f"El modelo no devolvió el análisis estructurado. Respuesta: {texto!r}")


# =========================================================
# RELLENAR "Del Rubro" EN FILAS ANTIGUAS (barato)
# =========================================================
#
# Las filas guardadas antes de crear las columnas "Del Rubro" / "Motivo Rubro"
# quedaron vacías. En vez de volver a leer cada correo y sus PDF, se usan los
# datos que ya están en Analytics (empresa, proceso, ítems) y se clasifican
# 20 filas por llamada con un modelo pequeño. Se usa desde /cron/correos/rubro.

MODELO_RUBRO = os.getenv("CORREO_MODELO_RUBRO", "claude-haiku-5-5")
LOTE_RUBRO = 20

HERRAMIENTA_RUBRO = {
    "name": "registrar_rubro",
    "description": "Registra si cada proceso es del rubro de SELEC.",
    "input_schema": {
        "type": "object",
        "properties": {
            "resultados": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "n": {"type": "integer", "description": "Número del proceso (#n)"},
                        "relevante_selec": {"type": "boolean"},
                        "motivo_relevancia": {"type": "string", "description": "Una frase: por qué sí o no"},
                    },
                    "required": ["n", "relevante_selec", "motivo_relevancia"],
                },
            }
        },
        "required": ["resultados"],
    },
}

INSTRUCCIONES_RUBRO = f"""Clasificas procesos de compra para SELEC. Para cada proceso (#n) decide si es del rubro de SELEC.
relevante_selec: sé flexible. true si AL MENOS UNO de los productos pertenece al rubro de SELEC, o se parece a algo que SELEC ya ha vendido (ver historial de ventas), o es un producto industrial que un proveedor multimarca podría conseguir, o es un electrodoméstico (SELEC sí los cotiza). false cuando TODOS los productos son ajenos (alimentos, aseo, aromatizantes, guantes, vestuario y calzado de cualquier tipo, papelería, mobiliario, servicios) o son solo rodamientos, retenes o correas (SELEC no los cotiza).
Tóner, insumos de impresión y equipos o accesorios de oficina (anilladoras, espirales, trituradoras, plastificadoras, impresoras) SÍ son del rubro de SELEC (true).
motivo_relevancia: una frase breve en español neutro.
Responde llamando a registrar_rubro una sola vez, con un resultado por cada proceso.

Información de la empresa:
{(_BASE / "conocimiento.md").read_text(encoding="utf-8")}
"""


def _clasificar_rubro(filas: list[dict]) -> dict[int, dict]:
    global _cliente_ia
    if _cliente_ia is None:
        _cliente_ia = Anthropic(timeout=120, max_retries=2)
    texto = "\n\n".join(
        f"#{i}\nEmpresa: {f.get('Empresa Compradora') or ''}\n"
        f"Proceso: {f.get('Nombre Proceso') or ''}\n"
        f"Ítems:\n{(f.get('Items') or '')[:1500]}"
        for i, f in enumerate(filas)
    )
    respuesta = _cliente_ia.messages.create(
        model=MODELO_RUBRO,
        max_tokens=4000,
        system=_sistema(INSTRUCCIONES_RUBRO),
        tools=[HERRAMIENTA_RUBRO],
        tool_choice={"type": "auto"},
        messages=[{"role": "user", "content": texto}],
    )
    for bloque in respuesta.content:
        if bloque.type == "tool_use" and bloque.name == "registrar_rubro":
            return {r["n"]: r for r in bloque.input.get("resultados", []) if isinstance(r.get("n"), int)}
    raise RuntimeError("El modelo no devolvió la clasificación de rubro")


def rellenar_rubro(aplicar: bool = False, limite: int = 40) -> dict:
    """
    aplicar=False: clasifica hasta 'limite' filas y muestra el resultado, sin escribir.
    aplicar=True:  clasifica y guarda "Del Rubro" / "Motivo Rubro" en Analytics.
    Ejecutar varias veces hasta que "pendientes" llegue a 0.
    """
    base, headers = _analytics()
    columnas = ["Message ID", "Tipo", "Empresa Compradora", "Nombre Proceso", "Items", "Del Rubro"]
    config = {"responseFormat": "json", "selectedColumns": columnas, "keyValueFormat": True}
    resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code != 200:
        raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")

    sin_rubro = [f for f in (resp.json().get("data") or [])
                 if not (f.get("Del Rubro") or "").strip() and f.get("Message ID")]
    clasificables = [f for f in sin_rubro if (f.get("Items") or "").strip() and f.get("Tipo") != "error"]
    lote_total = clasificables[:limite]

    resultado = {"modo": "aplicado" if aplicar else "simulación (agrega ?aplicar=1 para guardar)",
                 "pendientes_antes": len(clasificables),
                 "sin_items (no se clasifican)": len(sin_rubro) - len(clasificables),
                 "si": 0, "no": 0, "errores": [], "ejemplos": []}

    for inicio in range(0, len(lote_total), LOTE_RUBRO):
        lote = lote_total[inicio:inicio + LOTE_RUBRO]
        try:
            clasificados = _clasificar_rubro(lote)
        except Exception as e:
            resultado["errores"].append(f"lote {inicio}: {str(e)[:200]}")
            continue
        for i, fila in enumerate(lote):
            r = clasificados.get(i)
            if not r:
                resultado["errores"].append(f"sin respuesta para {fila.get('Nombre Proceso')!r}")
                continue
            del_rubro = "Sí" if r.get("relevante_selec") else "No"
            motivo = (r.get("motivo_relevancia") or "")[:500]
            if del_rubro == "No":
                coincide = coincide_historial_items(fila.get("Items"))
                if coincide:
                    del_rubro, motivo = "Sí", coincide
            resultado["si" if del_rubro == "Sí" else "no"] += 1
            if len(resultado["ejemplos"]) < 10:
                resultado["ejemplos"].append(f"{del_rubro} | {fila.get('Empresa Compradora')} | {motivo}")
            if not aplicar:
                continue
            id_msg = fila["Message ID"].replace("'", "''")
            cambio = {"columns": {"Del Rubro": del_rubro, "Motivo Rubro": motivo},
                      "criteria": f"\"Message ID\" = '{id_msg}'"}
            r_put = _pedir("PUT", f"{base}/rows", intentos=1, headers=headers,
                           params={"CONFIG": json.dumps(cambio)})
            if r_put.status_code != 200:
                resultado["errores"].append(f"Analytics {r_put.status_code}: {r_put.text[:150]}")

    resultado["pendientes_despues"] = (len(clasificables) - (resultado["si"] + resultado["no"])
                                       if aplicar else len(clasificables))
    log(f"rubro: {resultado['si']} sí, {resultado['no']} no, {len(resultado['errores'])} errores "
        f"(aplicar={aplicar})")
    return resultado


# =========================================================
# RE-EVALUAR "Fuera del rubro" CON EL HISTORIAL DE VENTAS (sin tokens)
# =========================================================
#
# Revisa las filas marcadas "Del Rubro = No" y, si alguno de sus ítems es de un tipo
# de producto que SELEC ya facturó, las cambia a "Sí". Devuelve las que todavía no
# cierran, para borrarlas en Analytics y reprocesarlas (así se crea la licitación).
# Se usa desde /cron/correos/reevaluar-rubro.

def coincide_historial_items(items_texto: str) -> str:
    """Motivo si algún ítem (texto de la columna Items) es de un tipo ya vendido; "" si no."""
    from agente.historial import _cache, tipo_si_coincide

    for linea in (items_texto or "").splitlines():
        linea = re.sub(r"^\s*\d+\.\s*", "", linea)          # quita el "1. "
        for parte in linea.split("|"):
            tipo = tipo_si_coincide(parte)
            if tipo:
                return (f"Del rubro por historial de ventas: '{parte.strip()[:60]}' es similar a "
                        f"'{_cache['ejemplos'].get(tipo, tipo)}', ya vendido por SELEC.")[:500]
    return ""


def reevaluar_rubro(aplicar: bool = False) -> dict:
    base, headers = _analytics()
    columnas = ["Message ID", "ID Proceso", "Empresa Compradora", "Fecha Cierre", "Items", "Del Rubro"]
    config = {"responseFormat": "json", "selectedColumns": columnas, "keyValueFormat": True}
    resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code != 200:
        raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")

    ahora = datetime.now(CHILE_TZ).replace(tzinfo=None)
    filas_no = [f for f in (resp.json().get("data") or []) if (f.get("Del Rubro") or "").strip() == "No"]
    resultado = {"modo": "aplicado" if aplicar else "simulación (agrega ?aplicar=1 para guardar)",
                 "filas_fuera_del_rubro": len(filas_no), "pasan_a_del_rubro": 0,
                 "abiertas_para_reprocesar": [], "ejemplos": [], "errores": []}

    for fila in filas_no:
        motivo = coincide_historial_items(fila.get("Items"))
        if not motivo:
            continue
        resultado["pasan_a_del_rubro"] += 1
        if len(resultado["ejemplos"]) < 15:
            resultado["ejemplos"].append(f"{fila.get('ID Proceso')} | {fila.get('Empresa Compradora')} | {motivo}")
        cierre = re.search(r"(\d{1,2})-(\d{1,2})-(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", fila.get("Fecha Cierre") or "")
        if cierre:
            d, mth, y = int(cierre.group(1)), int(cierre.group(2)), int(cierre.group(3))
            h, mi = int(cierre.group(4) or 23), int(cierre.group(5) or 59)
            try:
                if datetime(y, mth, d, h, mi) > ahora:
                    resultado["abiertas_para_reprocesar"].append(
                        f"{fila.get('ID Proceso')} | {fila.get('Empresa Compradora')} | cierra {fila.get('Fecha Cierre')}")
            except ValueError:
                pass
        if not aplicar:
            continue
        id_msg = fila["Message ID"].replace("'", "''")
        cambio = {"columns": {"Del Rubro": "Sí", "Motivo Rubro": motivo},
                  "criteria": f"\"Message ID\" = '{id_msg}'"}
        r_put = _pedir("PUT", f"{base}/rows", intentos=1, headers=headers, params={"CONFIG": json.dumps(cambio)})
        if r_put.status_code != 200:
            resultado["errores"].append(f"Analytics {r_put.status_code}: {r_put.text[:150]}")

    log(f"re-evaluar rubro: {resultado['pasan_a_del_rubro']} de {len(filas_no)} pasan a del rubro "
        f"(aplicar={aplicar})")
    return resultado


# =========================================================
# VERIFICAR EN CREATOR LAS FILAS "Sin dato" (sin tokens)
# =========================================================
#
# Filas procesadas antes de registrar el resultado: son invitaciones del rubro
# con "Licitacion Creator" vacío. Se busca el ID de proceso en Creator (igual
# que el control de duplicados) y se completa la columna. No usa Claude.
# Se usa desde /cron/correos/verificar-creator.

def verificar_en_creator(aplicar: bool = False, limite: int = 40) -> dict:
    from agente.licitaciones import TIPOS_QUE_CREAN, licitacion_existente

    base, headers = _analytics()
    columnas = ["Message ID", "Tipo", "ID Proceso", "Empresa Compradora", "Del Rubro", "Licitacion Creator"]
    config = {"responseFormat": "json", "selectedColumns": columnas, "keyValueFormat": True}
    resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
    if resp.status_code != 200:
        raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")

    candidatas = [
        f for f in (resp.json().get("data") or [])
        if not (f.get("Licitacion Creator") or "").strip()
        and (f.get("ID Proceso") or "").strip()
        and f.get("Tipo") in TIPOS_QUE_CREAN
        and (f.get("Del Rubro") or "").strip() == "Sí"
    ]
    resultado = {"modo": "aplicado" if aplicar else "simulación (agrega ?aplicar=1 para guardar)",
                 "pendientes_antes": len(candidatas), "existen_en_creator": 0, "no_existen": 0,
                 "errores": [], "detalle": []}

    for fila in candidatas[:limite]:
        id_proceso = fila["ID Proceso"].strip()
        try:
            lic_id = licitacion_existente(id_proceso)
        except Exception as e:
            resultado["errores"].append(f"{id_proceso}: {str(e)[:150]}")
            continue
        if lic_id:
            resultado["existen_en_creator"] += 1
            texto = f"Creada (verificada en Creator, ID {lic_id})"
        else:
            resultado["no_existen"] += 1
            texto = "Omitida: no creada (correo procesado antes de registrar el resultado)"
        resultado["detalle"].append(f"{id_proceso} | {fila.get('Empresa Compradora')} | {texto}")
        if not aplicar:
            continue
        id_msg = fila["Message ID"].replace("'", "''")
        cambio = {"columns": {"Licitacion Creator": texto}, "criteria": f"\"Message ID\" = '{id_msg}'"}
        r_put = _pedir("PUT", f"{base}/rows", intentos=1, headers=headers, params={"CONFIG": json.dumps(cambio)})
        if r_put.status_code != 200:
            resultado["errores"].append(f"Analytics {r_put.status_code}: {r_put.text[:150]}")

    resultado["pendientes_despues"] = (len(candidatas) - resultado["existen_en_creator"] - resultado["no_existen"]
                                       if aplicar else len(candidatas))
    log(f"verificar Creator: {resultado['existen_en_creator']} existen, {resultado['no_existen']} no existen "
        f"(aplicar={aplicar})")
    return resultado


# =========================================================
# PROCESO PRINCIPAL
# =========================================================

def procesar_correo(m: dict, dry_run: bool, actualizar: bool = False) -> dict:
    asunto = m.get("subject") or ""
    cuerpo = m.get("cuerpo") or leer_cuerpo(m["buzon"], m["id"])
    # Se revisan los adjuntos siempre: en algunos reenvíos Graph informa hasAttachments=false
    # aunque el correo traiga PDF (por ejemplo, cuando van incrustados en el cuerpo).
    try:
        pdfs = leer_pdfs(m["buzon"], m["id"])
    except Exception as e:
        log(f"no se pudieron leer los adjuntos: {e}")
        pdfs = []
    analisis = analizar(m, cuerpo, pdfs)
    # Coupa (Glencore): si la invitación no trae productos, se leen desde la página del evento
    analisis = completar_desde_coupa(m, cuerpo, pdfs, analisis)
    if pdfs or not (analisis.get("items") or []):
        log(f"{m.get('subject', '')[:60]!r}: {len(pdfs)} PDF leídos "
            f"({', '.join(p['nombre'] for p in pdfs) or 'ninguno'}), {len(analisis.get('items') or [])} ítems")
    try:
        # Si Claude lo dejó fuera del rubro pero hay un producto de un tipo que SELEC ya vendió,
        # se considera del rubro (historial de "Artículos facturados").
        from agente.historial import aplicar_historial
        aplicar_historial(analisis)
    except Exception as e:
        log(f"no se pudo aplicar el historial de ventas: {e}")
    try:
        # Productos que SELEC no cotiza (rodamientos, retenes, correas): si son todos los ítems,
        # queda fuera del rubro; si son algunos, se quitan de la licitación.
        from agente.historial import aplicar_exclusiones
        aplicar_exclusiones(analisis)
    except Exception as e:
        log(f"no se pudieron aplicar las exclusiones de productos: {e}")
    try:
        if not m.get("link_proceso"):
            m["link_proceso"] = link_proceso(m["buzon"], m["id"])
    except Exception as e:
        log(f"no se pudo leer el link del proceso: {e}")
        m["link_proceso"] = ""

    licitacion = None
    if not dry_run:
        # 1) Crear la Licitación en Zoho Creator (no detiene el proceso si falla).
        #    Va antes de guardar en Analytics para registrar el resultado en la misma fila.
        #    No hay riesgo de duplicar: crear_licitacion revisa si ya existe por ID de proceso.
        if os.getenv("CREAR_LICITACIONES", "off").lower() == "on":
            try:
                from agente.licitaciones import crear_licitacion
                licitacion = crear_licitacion(m, analisis)
            except Exception as e:
                log(f"ERROR creando licitación en Creator: {e}")
                licitacion = {"error": str(e)[:300]}
            log(f"licitación {analisis.get('id_proceso', '')}: {texto_licitacion(licitacion)}")
        # 2) Guardar en Analytics (en un reintento se reemplaza la fila que ya existía)
        if actualizar:
            actualizar_fila(fila_analytics(m, analisis, licitacion))
        else:
            guardar_fila(fila_analytics(m, analisis, licitacion))

    log(
        f"{m['buzon']} <- {m['remitente']} | {analisis['tipo']} | "
        f"{analisis.get('empresa_compradora', '')} {analisis.get('id_proceso', '')} | "
        f"cierre={analisis.get('fecha_cierre', '')} | {len(analisis.get('items', []))} ítems | "
        f"urgente={'sí' if analisis.get('urgente') else 'no'}"
    )
    return {
        "buzon": m["buzon"],
        "remitente": m["remitente"],
        "asunto": asunto,
        "recibido": m.get("receivedDateTime"),
        "analisis": analisis,
        "link_proceso": m.get("link_proceso", ""),
        "licitacion": licitacion,
    }


def ejecutar(horas: int = 24, dry_run: bool = False, limite: int = 10) -> dict:
    buzones = _lista_env("CORREO_BUZONES")
    if not buzones:
        return {"error": "CORREO_BUZONES está vacío"}
    if not _lista_env("CORREO_REMITENTES"):
        return {"error": "CORREO_REMITENTES está vacío"}

    pendientes = []
    errores_buzon = {}
    for buzon in buzones:
        try:
            pendientes += listar_pendientes(buzon, horas)
        except Exception as e:
            log(f"ERROR leyendo {buzon}: {e}")
            errores_buzon[buzon] = str(e)[:300]
    if len(errores_buzon) == len(buzones):
        return {"error": "No se pudo leer ningún buzón", "buzones": errores_buzon}
    # Quitar los que ya están en Analytics. Si la consulta falla, no se procesa
    # nada en esta corrida, para no duplicar filas ni gastar tokens de más.
    try:
        ya = ids_ya_analizados([m["internetMessageId"] for m in pendientes])
    except Exception as e:
        log(f"ERROR consultando Analytics: {e}")
        return {"error": f"No se pudo consultar Analytics: {e}"}

    pendientes = [m for m in pendientes if m["internetMessageId"] not in ya][:limite]
    log(f"{len(pendientes)} correos nuevos en {len(buzones)} buzones (dry_run={dry_run})")

    resultados = [r for r in (_procesar_una_vez(m, dry_run) for m in pendientes) if r]

    respuesta = {"procesados": len(resultados), "resultados": resultados}
    if errores_buzon:
        respuesta["errores_buzon"] = errores_buzon
    return respuesta


def probar_correo(texto: str, buzon: str | None = None, procesar: bool = False) -> dict:
    """
    Diagnóstico SIN guardar nada: busca el correo más reciente que contenga `texto`
    (asunto, número, etc.) y muestra qué ve el agente: remitente resuelto, adjuntos,
    PDF que se envían a la IA y el análisis completo (ítems, rubro, exclusiones).
    Consume una llamada a la IA.

    procesar=True: en vez de solo mostrar, procesa ESE correo de verdad (crea la licitación y
    guarda la fila en Analytics), aunque ya esté registrado. Sirve para reintentar un correo
    que falló. No duplica la licitación: crear_licitacion revisa si ya existe en Creator.
    """
    buzon = buzon or (_lista_env("CORREO_BUZONES") or [""])[0]
    datos = _graph("GET", f"/users/{buzon}/messages",
                   params={"$search": f'"{texto}"', "$select": CAMPOS_MENSAJE, "$top": 10})
    mensajes = sorted(datos.get("value", []), key=lambda x: x.get("receivedDateTime", ""), reverse=True)
    if not mensajes:
        return {"error": f"No se encontró ningún correo con '{texto}' en {buzon}"}
    m = mensajes[0]
    resultado = {
        "buzon": buzon,
        "asunto": m.get("subject"),
        "recibido": m.get("receivedDateTime"),
        "de": ((m.get("from") or {}).get("emailAddress") or {}).get("address"),
        "hasAttachments": m.get("hasAttachments"),
        "otros_resultados": [x.get("subject") for x in mensajes[1:5]],
    }
    resultado["permitido"] = preparar_mensaje(m, buzon)
    try:
        resultado["ya_en_analytics"] = bool(ids_ya_analizados([m.get("internetMessageId") or m["id"]]))
    except Exception as e:
        resultado["ya_en_analytics"] = f"no se pudo consultar: {str(e)[:150]}"
    resultado["remitente_resuelto"] = m.get("remitente")
    resultado["reenviado_por"] = m.get("reenviado_por")
    if not resultado["permitido"]:
        resultado["aviso_remitente"] = ("El remitente no está en CORREO_REMITENTES: el agente no procesa este correo. "
                                        "El análisis de abajo es solo de prueba.")
        m.setdefault("remitente", resultado["de"] or "")
        m.setdefault("buzon", buzon)
        m.setdefault("internetMessageId", m.get("internetMessageId") or m["id"])
    if procesar:
        if not resultado["permitido"]:
            resultado["error"] = "El remitente no está permitido: no se procesa"
            return resultado
        log(f"reproceso manual: {m.get('subject')!r} de {m.get('remitente')}")
        resultado["procesado"] = _procesar_una_vez(m, dry_run=False)
        return resultado
    adjuntos = _graph("GET", f"/users/{buzon}/messages/{m['id']}/attachments",
                      params={"$select": "name,contentType,size,isInline"})
    resultado["adjuntos"] = [
        {"nombre": a.get("name"), "tipo": a.get("contentType"), "kb": round((a.get("size") or 0) / 1024),
         "inline": a.get("isInline"), "clase": a.get("@odata.type", "").split(".")[-1]}
        for a in adjuntos.get("value", [])
    ]
    pdfs = leer_pdfs(buzon, m["id"])  # se leen aunque hasAttachments venga en false
    resultado["pdfs_enviados_a_ia"] = [p["nombre"] for p in pdfs]
    cuerpo = m.get("cuerpo") or leer_cuerpo(buzon, m["id"])
    resultado["cuerpo_inicio"] = cuerpo[:600]
    analisis = analizar(m, cuerpo, pdfs)
    resultado["items_ia"] = len(analisis.get("items") or [])
    # Coupa (Glencore): misma lectura de la página del evento que en el proceso normal
    analisis = completar_desde_coupa(m, cuerpo, pdfs, analisis)
    resultado["items_con_coupa"] = len(analisis.get("items") or [])
    try:
        from agente.historial import aplicar_historial, aplicar_exclusiones
        aplicar_historial(analisis)
        aplicar_exclusiones(analisis)
    except Exception as e:
        resultado["aviso"] = f"historial/exclusiones: {e}"
    resultado["analisis"] = analisis
    return resultado


def _recibido_chile(texto: str):
    """Fecha 'Recibido' de Analytics -> datetime (acepta los formatos que devuelve la API)."""
    texto = (texto or "").strip()
    for formato in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d %b %Y %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                    "%d/%m/%Y %H:%M:%S", "%b %d, %Y %H:%M:%S"):
        try:
            return datetime.strptime(texto[:len(datetime.now().strftime(formato))], formato).replace(tzinfo=CHILE_TZ)
        except ValueError:
            continue
    return None


def _es_error(fila: dict) -> bool:
    """La licitación no se pudo crear: 'Error: ...' en Licitacion Creator, o el correo quedó como tipo error."""
    lic = (fila.get("Licitacion Creator") or "").strip().lower()
    return lic.startswith("error") or (fila.get("Tipo") or "").strip().lower() == "error"


TIPOS_LICITACION = {"invitacion_licitacion", "solicitud_cotizacion"}


def _filas_por_id(ids: list[str], columnas: list[str]) -> dict[str, dict]:
    """Filas de Analytics de estos Message ID (consulta por lotes; no depende del formato de fecha)."""
    base, headers = _analytics()
    filas = {}
    ids = list(dict.fromkeys(i for i in ids if i))
    for inicio in range(0, len(ids), LOTE_CONSULTA):
        lote = ids[inicio:inicio + LOTE_CONSULTA]
        lista = ",".join("'" + i.replace("'", "''") + "'" for i in lote)
        config = {"responseFormat": "json", "keyValueFormat": True,
                  "criteria": f"\"Message ID\" in ({lista})", "selectedColumns": columnas}
        resp = _pedir("GET", f"{base}/data", headers=headers, params={"CONFIG": json.dumps(config)})
        if resp.status_code != 200:
            raise RuntimeError(f"Analytics consulta -> {resp.status_code}: {resp.text[:300]}")
        for f in resp.json().get("data") or []:
            filas[f.get("Message ID")] = f
    return filas


def reintentar_errores(horas: int = 24, limite: int = 20, aplicar: bool = False) -> dict:
    """
    Reintenta los correos de las últimas `horas` que quedaron SIN licitación en Creator
    (por ejemplo, cuando la API de Zoho Creator estaba caída):
      - "Licitacion Creator" con "Error: ...", o
      - el análisis quedó como tipo "error", o
      - es una invitación / solicitud de cotización y no tiene resultado de licitación.
    Los correos se toman del buzón (Graph) y su estado se busca en Analytics por Message ID.
      aplicar=False: solo lista cuáles se reintentarían (no gasta tokens).
      aplicar=True:  los analiza de nuevo, crea la licitación y REEMPLAZA su fila en Analytics.
    No duplica licitaciones: crear_licitacion revisa si ya existe en Creator.
    """
    mensajes = []
    for buzon in _lista_env("CORREO_BUZONES"):
        try:
            mensajes += listar_pendientes(buzon, horas)
        except Exception as e:
            log(f"reintento: no se pudo leer {buzon}: {e}")
    columnas = ["Message ID", "Tipo", "ID Proceso", "Resumen"]
    con_columna = os.getenv("ANALYTICS_COLUMNA_LICITACION", "off").lower() == "on"
    if con_columna:
        columnas.append("Licitacion Creator")
    filas = _filas_por_id([m["internetMessageId"] for m in mensajes], columnas)

    candidatos = []
    for m in sorted(mensajes, key=lambda x: x.get("receivedDateTime", "")):
        f = filas.get(m["internetMessageId"])
        if not f:
            continue  # aún no analizado: lo toma la revisión normal (/cron/correos)
        lic = (f.get("Licitacion Creator") or "").strip()
        tipo = (f.get("Tipo") or "").strip().lower()
        if (lic.lower().startswith("error") or tipo == "error"
                or (con_columna and not lic and tipo in TIPOS_LICITACION)):
            candidatos.append((m, f))
    candidatos = candidatos[:limite]

    resultado = {"modo": "aplicado" if aplicar else "simulación (agrega &aplicar=1 para reintentar)",
                 "correos_revisados": len(mensajes), "en_analytics": len(filas),
                 "encontrados": len(candidatos), "correos": []}
    if not aplicar:
        # Cómo quedó cada correo del período (para revisar por qué uno no se reintenta)
        resultado["estados"] = [
            {"recibido": _fecha_chile(m.get("receivedDateTime")), "asunto": (m.get("subject") or "")[:90],
             "tipo": (filas.get(m["internetMessageId"]) or {}).get("Tipo"),
             "licitacion": ((filas.get(m["internetMessageId"]) or {}).get("Licitacion Creator") or "")[:120]}
            for m in sorted(mensajes, key=lambda x: x.get("receivedDateTime", ""))
        ]
    for m, f in candidatos:
        item = {"recibido": _fecha_chile(m.get("receivedDateTime")), "asunto": (m.get("subject") or "")[:120],
                "id_proceso": f.get("ID Proceso"), "tipo": f.get("Tipo"),
                "estado_anterior": (f.get("Licitacion Creator") or f.get("Resumen") or "")[:150]}
        if aplicar:
            clave = m["internetMessageId"]
            with _candado:
                ocupado = clave in _en_proceso
                _en_proceso.add(clave)
            if ocupado:
                item["resultado"] = "ya se está procesando"
            else:
                try:
                    r = procesar_correo(m, dry_run=False, actualizar=True)
                    item["resultado"] = texto_licitacion(r.get("licitacion")) or r.get("tipo") or "procesado"
                except Exception as e:
                    item["resultado"] = f"error: {str(e)[:200]}"
                finally:
                    with _candado:
                        _en_proceso.discard(clave)
            log(f"reintento {item['id_proceso']}: {item['resultado']}")
        resultado["correos"].append(item)
    return resultado


_en_proceso: set[str] = set()
_candado = threading.Lock()


def _procesar_una_vez(m: dict, dry_run: bool) -> dict | None:
    """
    Procesa un correo evitando que dos ejecuciones simultáneas (notificación en
    tiempo real + revisión periódica) lo analicen al mismo tiempo.
    """
    clave = m["internetMessageId"]
    with _candado:
        if clave in _en_proceso:
            return None
        _en_proceso.add(clave)
    try:
        return procesar_correo(m, dry_run)
    except Exception as e:
        log(f"ERROR en {m['buzon']} {m.get('subject')!r}: {e}")
        if not dry_run:
            try:
                # Se guarda como "error" para no reintentar en bucle (y no gastar tokens)
                guardar_fila(fila_analytics(m, {"tipo": "error", "resumen": str(e)[:250]}))
            except Exception:
                pass
        return {"buzon": m["buzon"], "asunto": m.get("subject"), "error": str(e)}
    finally:
        with _candado:
            _en_proceso.discard(clave)


# =========================================================
# TIEMPO REAL: NOTIFICACIONES DE MICROSOFT GRAPH
# =========================================================
#
# Graph avisa a /graph/notificaciones cada vez que llega un correo al Inbox.
# La suscripción dura como máximo ~7 días, por eso /cron/suscripciones la
# renueva (se programa una vez al día). La revisión periódica de /cron/correos
# queda como respaldo por si se pierde alguna notificación.

DIAS_SUSCRIPCION = 3


def procesar_notificacion(buzon: str, mensaje_id: str) -> None:
    """Se llama en segundo plano por cada correo nuevo notificado por Graph."""
    try:
        m = _graph("GET", f"/users/{buzon}/messages/{mensaje_id}", params={"$select": CAMPOS_MENSAJE})
        if not preparar_mensaje(m, buzon):
            return
        if ids_ya_analizados([m["internetMessageId"]]):
            return
        log(f"tiempo real: correo nuevo de {m['remitente']} en {buzon}")
        _procesar_una_vez(m, dry_run=False)
    except Exception as e:
        log(f"ERROR procesando notificación {buzon}/{mensaje_id[:20]}...: {e}")


def asegurar_suscripciones(url_publica: str) -> dict:
    """Crea o renueva la suscripción de cada buzón. Idempotente."""
    client_state = os.environ["CORREO_GRAPH_CLIENT_STATE"]
    expira = (datetime.now(timezone.utc) + timedelta(days=DIAS_SUSCRIPCION)).strftime("%Y-%m-%dT%H:%M:%SZ")
    existentes = (_graph("GET", "/subscriptions") or {}).get("value", [])

    resultado = {}
    for buzon in _lista_env("CORREO_BUZONES"):
        url = f"{url_publica.rstrip('/')}/graph/notificaciones?buzon={buzon}"
        recurso = f"users/{buzon}/mailFolders('inbox')/messages"
        actual = next(
            (s for s in existentes
             if s.get("notificationUrl") == url and s.get("resource", "").lower() == recurso.lower()),
            None,
        )
        if actual:
            _graph("PATCH", f"/subscriptions/{actual['id']}", json={"expirationDateTime": expira})
            resultado[buzon] = f"renovada hasta {expira}"
        else:
            # Al crearla, Graph llama a la URL con ?validationToken=... y espera
            # recibir el token de vuelta: el servidor tiene que estar publicado.
            _graph("POST", "/subscriptions", json={
                "changeType": "created",
                "notificationUrl": url,
                "resource": recurso,
                "expirationDateTime": expira,
                "clientState": client_state,
            })
            resultado[buzon] = f"creada hasta {expira}"
        log(f"suscripción {buzon}: {resultado[buzon]}")
    return resultado
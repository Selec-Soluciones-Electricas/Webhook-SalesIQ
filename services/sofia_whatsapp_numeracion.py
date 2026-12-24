"""Series exclusivas del canal WhatsApp; no importa la numeración telefónica.

Una referencia única de Zoho es obligatoria en modo numerado. La reserva local
reduce carreras dentro del proceso; la restricción remota protege los reinicios.
"""
import os
import re
from threading import RLock

from services.sofia.metadatos_comerciales import _unico

BASE = "https://www.zohoapis.com/crm/v8"
CAMPO_INTENTO = "ID_Intento_Cotizaci_n"
PREFIJO_INTENTO = "SOFIA-WA-"
SERIES = {
    "cotizacion": (5000, "Deals", "Deal_Name", "Cotización WhatsApp"),
    "postventa": (6000, "Cases", "Subject", "Postventa WhatsApp"),
    "consulta": (7000, "Cases", "Subject", "Consulta general WhatsApp"),
    "cotizacion_incompleta": (8000, "Cases", "Subject", "Cotización incompleta WhatsApp"),
}
_lock = RLock()
_reservados = {}


def activo():
    return os.getenv("SOFIA_WHATSAPP_NUMBERING_ENABLED", "").strip().lower() == "true"


def campo_referencia(modulo):
    if modulo == "Cases":
        return "N_mero_de_Caso_Sof_a"
    if modulo == "Deals":
        campo = os.getenv("SOFIA_WHATSAPP_DEAL_REFERENCE_FIELD", "Deal_Name").strip()
        # Jamás sobrescribir un campo técnico o comercial existente del payload.
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,100}", campo):
            return campo
    return None


def numero_visible(tipo, nombre):
    if tipo not in SERIES or not isinstance(nombre, str):
        return None
    inicio, _, _, etiqueta = SERIES[tipo]
    m = re.fullmatch(r"([0-9]{4}) - " + re.escape(etiqueta), nombre)
    if m:
        n = int(m[1])
        if inicio <= n < inicio + 1000:
            return n
    return None


def _get(conn, token, endpoint, params):
    return conn["http_get"](BASE + endpoint, headers={"Authorization": "Zoho-oauthtoken " + token},
                            params=params, timeout=20, allow_redirects=False)


def configuracion(tipo, conn, token, payload=None):
    """Verifica metadata de la referencia contra el CRM de destino, solo GET."""
    if tipo not in SERIES:
        return None
    _, modulo, titulo, _ = SERIES[tipo]
    ref = campo_referencia(modulo)
    if not ref or (payload is not None and ref != titulo and ref in payload):
        return None
    response = _get(conn, token, "/settings/fields", {"module": modulo})
    if response.status_code != 200:
        return None
    rows = response.json().get("fields")
    if not isinstance(rows, list):
        return None
    matches = [f for f in rows if isinstance(f, dict) and f.get("api_name") == ref]
    if len(matches) != 1:
        return None
    f = matches[0]
    if not _unico(f) or (f.get("operation_type") or {}).get("api_create") is not True:
        return None
    tipo_dato = f.get("data_type")
    if ref == CAMPO_INTENTO:
        # Campo compartido: solo referencias de texto con namespace exclusivo.
        if modulo != "Deals" or tipo_dato != "text":
            return None
        longitud = f.get("length")
        if isinstance(longitud, int) and longitud < len(PREFIJO_INTENTO) + 4:
            return None
    elif ref == titulo:
        if tipo_dato not in ("text", "textarea"):
            return None
    elif tipo_dato not in ("text", "integer", "long", "bigint"):
        return None
    return {"campo": ref, "tipo_dato": tipo_dato}


def valor_referencia(cfg, titulo, nombre, numero):
    if cfg["campo"] == CAMPO_INTENTO:
        return PREFIJO_INTENTO + str(numero)
    if cfg["campo"] == titulo:
        return nombre
    return str(numero) if cfg["tipo_dato"] == "text" else numero


def siguiente(tipo, conn, token, payload):
    """Busca números existentes, comprueba la clave única y reserva el siguiente.

    No efectúa POST, no recicla números confirmados y falla ante páginas ambiguas.
    Se detiene si la serie se agota; no invade las otras categorías.
    """
    if tipo not in SERIES:
        return None
    inicio, modulo, titulo, etiqueta = SERIES[tipo]
    with _lock:
        try:
            cfg = configuracion(tipo, conn, token, payload)
            if not cfg:
                return None
            ref = cfg["campo"]
            campos = ",".join(dict.fromkeys(("id", titulo, ref)))
            vistos = {}

            def leer(r):
                if r.status_code == 204:
                    return False
                if r.status_code != 200:
                    raise ValueError("lectura")
                body = r.json()
                filas, info = body.get("data"), body.get("info")
                if not isinstance(filas, list) or not filas or not isinstance(info, dict) or type(info.get("more_records")) is not bool:
                    raise ValueError("paginacion")
                for fila in filas:
                    if not isinstance(fila, dict) or not isinstance(fila.get(titulo), str):
                        raise ValueError("fila")
                    # Reservar también números de otros registros con el mismo
                    # prefijo, no solo títulos de Sofía con la etiqueta exacta.
                    m = re.match(r"^([0-9]{4})\s*-", fila[titulo])
                    nums = set()
                    if m:
                        nums.add(int(m[1]))
                    if ref == CAMPO_INTENTO:
                        pref = re.fullmatch(re.escape(PREFIJO_INTENTO) + r"([0-9]{4})",
                                            str(fila.get(ref) or ""), re.IGNORECASE)
                        if pref:
                            nums.add(int(pref[1]))
                    elif ref != titulo and str(fila.get(ref, "")).isdigit():
                        nums.add(int(fila[ref]))
                    for n in nums:
                        if inicio <= n < inicio + 1000:
                            rid = str(fila.get("id") or "")
                            if not rid.isascii() or not rid.isdecimal() or (n in vistos and vistos[n] != rid):
                                raise ValueError("duplicado")
                            vistos[n] = rid
                return info["more_records"]

            criterios = [f"({titulo}:starts_with:{inicio // 1000})"]
            if ref == CAMPO_INTENTO:
                # Buscar todas las referencias propias, incluso con títulos editados.
                criterios.append(f"({ref}:starts_with:{PREFIJO_INTENTO})")
            for criterio in criterios:
                for pagina in range(1, 11):
                    r = _get(conn, token, "/" + modulo + "/search", {
                        "criteria": criterio,
                        "fields": campos, "per_page": 200, "page": pagina,
                    })
                    if pagina > 1 and r.status_code == 204:
                        return None
                    if not leer(r):
                        break
                else:
                    return None
            leer(_get(conn, token, "/" + modulo, {
                "fields": campos, "sort_by": "Created_Time", "sort_order": "desc", "per_page": 200,
            }))
            n = max(_reservados.get(tipo, inicio - 1), max(vistos, default=inicio - 1)) + 1
            # La referencia puede sobrevivir a un cambio manual del título.
            # Acotar el sondeo para no agotar el cron.
            for _ in range(25):
                if n >= inicio + 1000:
                    return None
                nombre = f"{n} - {etiqueta}"
                valor = valor_referencia(cfg, titulo, nombre, n)
                r = _get(conn, token, "/" + modulo + "/search", {
                    "criteria": f"({ref}:equals:{valor})", "fields": campos, "per_page": 2,
                })
                if r.status_code == 204:
                    _reservados[tipo] = n
                    return {titulo: nombre, ref: valor}
                if leer(r):
                    return None
                filas = r.json()["data"]
                if len(filas) != 1:
                    return None
                actual = str(filas[0].get(ref))
                if ref == CAMPO_INTENTO:
                    if actual.casefold() != str(valor).casefold():
                        return None
                elif actual != str(valor):
                    return None
                n += 1
            return None
        except Exception:
            return None


def verificar(tipo, fila, conn, token):
    """La recuperación no renumera: comprueba título y referencia persistida."""
    if tipo not in SERIES:
        return False
    _, _, titulo, _ = SERIES[tipo]
    n = numero_visible(tipo, fila.get(titulo))
    if n is None:
        return False
    cfg = configuracion(tipo, conn, token)
    if not cfg:
        return False
    esperado = valor_referencia(cfg, titulo, fila[titulo], n)
    return str(fila.get(cfg["campo"])) == str(esperado)

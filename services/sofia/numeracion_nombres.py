"""Referencias visibles de Sofía, sin cambiar las claves técnicas de CRM.

CRM conserva los nombres; el contador local solo protege contra indexación
retardada dentro del mismo proceso. No equivale a una restricción única global.
"""
import os
import re
from functools import wraps
from threading import RLock

BASE = "https://www.zohoapis.com/crm/v8"
SERIES = {
    "cotizacion": (1000, "Deals", "Deal_Name", "Cotización telefónica"),
    "postventa": (2000, "Cases", "Subject", "Postventa telefónica"),
    "consulta": (3000, "Cases", "Subject", "Consulta general"),
    "cotizacion_incompleta": (4000, "Cases", "Subject", "Llamada incompleta"),
}
_lock = RLock()
_reservados = {}


def activa():
    return os.getenv("SOFIA_PROD_NUMERACION_NOMBRES_ENABLED", "false").strip().lower() == "true"


def serializar(funcion):
    @wraps(funcion)
    def ejecutar(*args, **kwargs):
        if activa():
            with _lock:
                return funcion(*args, **kwargs)
        return funcion(*args, **kwargs)
    return ejecutar


def numero_visible(tipo, nombre):
    if tipo not in SERIES or not isinstance(nombre, str):
        return None
    inicio, _, _, etiqueta = SERIES[tipo]
    m = re.fullmatch(r"([0-9]{4}) - " + re.escape(etiqueta), nombre)
    if m is None:
        return None
    n = int(m.group(1))
    return n if inicio <= n < inicio + 1000 else None


def nombre_siguiente(tipo, conexion, token):
    """Lee la serie completa indexada y los registros recientes no indexados.

    Si la lectura es incompleta, bloquea el alta. No renumera registros antiguos.
    El piloto debe operar con un solo proceso/ejecución de escritura a la vez.
    """
    if tipo not in SERIES:
        return None
    inicio, modulo, campo, etiqueta = SERIES[tipo]
    headers = {"Authorization": "Zoho-oauthtoken " + token}
    with _lock:
        try:
            maximo = max(inicio - 1, _reservados.get(tipo, inicio - 1))
            vistos = {}

            def leer(r):
                if r.status_code == 204:
                    return False
                if r.status_code != 200:
                    raise ValueError("lectura")
                body = r.json()
                rows = body.get("data") if isinstance(body, dict) else None
                info = body.get("info") if isinstance(body, dict) else None
                if not isinstance(rows, list) or not rows or not isinstance(info, dict) or type(info.get("more_records")) is not bool:
                    raise ValueError("paginacion")
                for row in rows:
                    if not isinstance(row, dict) or not isinstance(row.get(campo), str):
                        raise ValueError("registro")
                    n = numero_visible(tipo, row[campo])
                    if n is not None:
                        ident = str(row.get("id") or "")
                        if not ident.isascii() or not ident.isdecimal():
                            raise ValueError("identificador")
                        if n in vistos and vistos[n] != ident:
                            raise ValueError("numero_duplicado")
                        vistos[n] = ident
                return info["more_records"]

            # Search v8 permite hasta 2000 resultados. Si se alcanza el límite
            # sin terminar, no asumimos que la serie esté libre.
            for pagina in range(1, 11):
                r = conexion["http_get"](BASE + "/" + modulo + "/search",
                    headers=headers, params={"criteria": (
                        f"(({campo}:starts_with:{inicio // 1000})"
                        f"and({campo}:equals:{etiqueta}))"
                        if tipo == "cotizacion"
                        else f"({campo}:starts_with:{inicio // 1000})"
                    ),
                    "fields": "id," + campo, "per_page": 200, "page": pagina},
                    timeout=20, allow_redirects=False)
                if pagina > 1 and r.status_code == 204:
                    return None
                if not leer(r):
                    break
            else:
                return None
            # La búsqueda puede tardar en indexar altas; una lectura directa
            # de los registros recientes reduce ese riesgo incluso tras reinicios.
            r = conexion["http_get"](BASE + "/" + modulo, headers=headers,
                params={"fields": "id," + campo, "sort_by": "Created_Time",
                        "sort_order": "desc", "per_page": 200},
                timeout=20, allow_redirects=False)
            leer(r)
            siguiente = max(maximo, max(vistos, default=inicio - 1)) + 1
            if siguiente >= inicio + 1000:
                return None
            # Reservar antes del POST: una respuesta incierta no debe reutilizar
            # el número inmediatamente. Puede haber huecos si falla un alta.
            _reservados[tipo] = siguiente
            return f"{siguiente} - {etiqueta}"
        except Exception:
            return None

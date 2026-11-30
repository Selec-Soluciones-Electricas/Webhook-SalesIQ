"""Datos utiles extraidos de llamadas Retell."""

CAMPOS = {
    "postventa": (
        "nombre_cliente", "empresa", "rut_cliente",
        "telefono_cliente", "email_cliente",
        "numero_factura", "numero_oc",
        "descripcion_problema", "motivo_contacto",
    ),
    "consulta": (
        "nombre_cliente", "empresa", "rut_cliente",
        "telefono_cliente", "email_cliente",
        "motivo_contacto", "numero_cotizacion",
    ),
    "cotizacion_incompleta": (
        "nombre_cliente", "empresa", "rut_cliente",
        "telefono_cliente", "email_cliente",
        "direccion_entrega", "productos_solicitados",
    ),
}

VACIOS = {
    "no informado", "no informada", "no disponible",
    "desconocido", "desconocida", "ninguno", "ninguna",
    "n/a", "null", "none", "-", "sin datos",
    "sin informacion", "no proporcionado",
    "no proporcionada", "consulta", "postventa",
    "cotizacion",
}

def tiene_dato_relevante(datos, tipo):
    if not isinstance(datos, dict) or tipo not in CAMPOS:
        return False

    for clave in CAMPOS[tipo]:
        valor = datos.get(clave)

        if isinstance(valor, str) and valor.strip():
            normalizado = " ".join(valor.casefold().split())
            if normalizado not in VACIOS:
                return True

    return False

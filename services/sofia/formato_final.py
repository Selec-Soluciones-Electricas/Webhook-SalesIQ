import os
import re
import unicodedata
from html import escape

LUIS_ID = "4358923000000251013"
LUIS_NOMBRE = "Luis Hurtado"


def activo():
    return os.getenv(
        "SOFIA_PROD_FINAL_FORMAT_ENABLED", "false"
    ).strip().lower() == "true"


def texto(valor):
    return " ".join(str(valor or "").split())


def normalizar(valor):
    return "".join(
        c for c in unicodedata.normalize("NFD", valor.casefold())
        if unicodedata.category(c) != "Mn"
    )


def lineas_cliente(borrador):
    cuenta = borrador.get("cuenta") or {}
    contacto = borrador.get("contacto") or {}
    negocio = borrador.get("negocio") or {}

    campos = (
        ("Empresa", cuenta.get("empresa")),
        ("RUT", cuenta.get("rut")),
        ("Contacto", contacto.get("nombre")),
        ("Correo", contacto.get("correo")),
        ("Tel\u00e9fono", contacto.get("telefono")),
        ("Direcci\u00f3n", negocio.get("direccion_entrega")),
    )

    return [
        etiqueta + ": " + texto(valor)
        for etiqueta, valor in campos
        if texto(valor)
    ]


def lineas_productos(borrador):
    lineas = []

    for producto in borrador.get("productos") or []:
        elementos = [texto(producto.get("descripcion"))]

        if texto(producto.get("marca")):
            elementos.append(
                "Marca: " + texto(producto["marca"])
            )

        if texto(producto.get("numero_parte")):
            elementos.append(
                "Nro. parte: " + texto(producto["numero_parte"])
            )

        elementos.append(
            "Cantidad: " + texto(producto.get("cantidad"))
        )

        lineas.append(" | ".join(elementos))

    return lineas


def lineas_encuesta(descripcion):
    resultado = []

    for linea in str(descripcion or "").splitlines():
        clave = normalizar(linea.strip())

        if clave.startswith((
            "encuesta de atencion:",
            "motivo de nota baja:",
            "comentario:",
        )):
            if linea.strip() not in resultado:
                resultado.append(linea.strip())

    return resultado


def notas_creator(borrador, descripcion):
    lineas = (
        ["DATOS DEL CLIENTE"]
        + lineas_cliente(borrador)
        + ["", "PRODUCTOS SOLICITADOS"]
        + lineas_productos(borrador)
    )

    encuesta = lineas_encuesta(descripcion)

    if encuesta:
        lineas += [""] + encuesta

    return "<br>".join(escape(x) for x in lineas)


def enlace(url, etiqueta):
    return (
        '<a href="' + escape(url, quote=True) + '">'
        + escape(etiqueta) + "</a>"
    )


def parrafo_lineas(lineas):
    return "<p>" + "<br>".join(
        escape(x) for x in lineas
    ) + "</p>"


def correo_cotizacion(borrador, encuesta, crm, creator, retell):
    bloques = [
        "<p>Nueva solicitud de cotizaci\u00f3n telef\u00f3nica.</p>",
        "<b>Datos del cliente</b>",
        parrafo_lineas(lineas_cliente(borrador)),
        "<b>Productos solicitados</b>",
        parrafo_lineas(lineas_productos(borrador)),
        "<p><b>Responsable:</b> Patricio Cifuentes<br>"
        "<b>Plazo:</b> 24 horas desde la creaci\u00f3n.</p>",
    ]

    if encuesta:
        bloques.append(
            parrafo_lineas(encuesta.splitlines())
        )

    enlaces = [enlace(crm, "Abrir CRM")]

    if creator:
        enlaces.append(enlace(creator, "Abrir Creator"))

    enlaces.append(enlace(retell, "Abrir llamada"))

    bloques.append("<p>" + " | ".join(enlaces) + "</p>")
    bloques.append("<p>Sof\u00eda - SELEC</p>")

    return "".join(bloques)


def limpiar_caso(descripcion):
    resultado = []
    vistos = set()
    contenido = normalizar(descripcion)
    factura = None
    motivo_nota = None

    for original in descripcion.splitlines():
        linea = original.strip()

        if not linea:
            continue

        clave = normalizar(linea)

        if clave == "[prueba sofia]":
            continue

        if clave.startswith((
            "call id:",
            "tipo de solicitud:",
            "enlace de llamada retell:",
            "registro generado automaticamente",
            "solicitud telefonica atendida por sofia",
        )):
            continue

        if clave == "tipo de interlocutor: cliente":
            continue

        if clave.startswith("numero de factura:"):
            factura = clave.split(":", 1)[1].strip()

        if clave.startswith("numero de oc:") and factura:
            if clave.split(":", 1)[1].strip() == factura:
                continue

        if clave.startswith("motivo de nota baja:"):
            motivo_nota = clave.split(":", 1)[1].strip()

        if clave.startswith("comentario:") and motivo_nota:
            if clave.split(":", 1)[1].strip() == motivo_nota:
                continue

        if clave.startswith("motivo de contacto:"):
            valor = clave.split(":", 1)[1].strip()
            if valor and contenido.count(valor) > 1:
                continue

        if clave == "resultado de atencion: requiere_gestion":
            linea = "Resultado: Requiere gesti\u00f3n"

        if clave == "resultado de atencion: incompleto":
            linea = "Resultado: Informaci\u00f3n incompleta"

        if normalizar(linea) not in vistos:
            vistos.add(normalizar(linea))
            resultado.append(linea)

    return resultado


def correo_caso(descripcion, crm, retell):
    return (
        "<p>Nueva solicitud que requiere gesti\u00f3n.</p>"
        + parrafo_lineas(limpiar_caso(descripcion))
        + "<p>"
        + enlace(crm, "Abrir Caso CRM")
        + " | "
        + enlace(retell, "Abrir llamada")
        + "</p><p>Sof\u00eda - SELEC</p>"
    )


def motivo_creator_automatico(timestamp):
    fecha = os.getenv(
        "SOFIA_PROD_COMMERCIAL_CREATOR_AUTO_START_MS", ""
    ).strip()

    if not re.fullmatch(r"[0-9]{13}", fecha):
        return "inicio_creator_automatico_no_configurado"

    if type(timestamp) is not int:
        return "fecha_llamada_no_verificable"

    if timestamp < int(fecha):
        return "anterior_inicio_creator_automatico"

    return None

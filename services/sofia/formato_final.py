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


def tabla_html(encabezados, filas):
    estilo = (
        "border:1px solid #dce3eb;"
        "padding:10px;text-align:left;"
        "vertical-align:top;"
        "overflow-wrap:anywhere;"
    )

    partes = [
        '<table width="100%" cellpadding="0" cellspacing="0" '
        'style="border-collapse:collapse;font-size:13px;">',
        "<tr>",
    ]

    for j, encabezado in enumerate(encabezados):
        ancho = ""
        if len(encabezados) == 2:
            ancho = ' width="30%"' if j == 0 else ' width="70%"'
        partes.append(
            '<th' + ancho + ' style="' + estilo
            + 'background:#e8eef5;color:#24394d;">'
            + escape(str(encabezado)) + "</th>"
        )

    partes.append("</tr>")

    for i, fila in enumerate(filas):
        fondo = "#ffffff" if i % 2 == 0 else "#f6f8fa"
        partes.append("<tr>")

        for j, valor in enumerate(fila):
            ancho = ""
            if len(encabezados) == 2:
                ancho = ' width="30%"' if j == 0 else ' width="70%"'
            partes.append(
                '<td' + ancho + ' style="' + estilo
                + "background:" + fondo + ';">'
                + escape(str(valor)).replace("\n", "<br>")
                + "</td>"
            )

        partes.append("</tr>")

    partes.append("</table>")
    return "".join(partes)


def _seccion(titulo, encabezados, filas):
    if not filas:
        return ""

    return (
        '<h3 style="font-size:15px;color:#24394d;'
        'margin:22px 0 9px;">'
        + escape(titulo)
        + "</h3>"
        + tabla_html(encabezados, filas)
    )


def _pares(lineas):
    filas = []

    for linea in lineas:
        clave, separador, valor = linea.partition(":")
        if separador:
            if valor.strip():
                filas.append((clave.strip(), valor.strip()))
        elif linea.strip():
            filas.append(("Detalle", linea.strip()))

    return filas


def _correo_base(titulo, bloques, enlaces):
    accesos = []

    for url, etiqueta in enlaces:
        if url:
            accesos.append(
                '<p style="margin:8px 0;">'
                + enlace(url, etiqueta) + "</p>"
            )

    return (
        '<div style="font-family:Arial,sans-serif;color:#263442;'
        'max-width:760px;margin:auto;font-size:14px;">'
        '<div style="background:#24394d;color:#ffffff;'
        'padding:20px;">'
        '<div style="font-size:12px;letter-spacing:1px;">'
        "SELEC | ASISTENTE SOF\u00cdA</div>"
        '<h2 style="font-size:21px;margin:10px 0 0;">'
        + escape(titulo)
        + "</h2></div>"
        '<div style="padding:20px;border:1px solid #dce3eb;">'
        + "".join(bloques)
        + '<h3 style="color:#24394d;margin-top:22px;">'
        "Accesos directos</h3>"
        + "".join(accesos)
        + '<p style="font-size:12px;color:#697887;'
        'border-top:1px solid #dce3eb;padding-top:14px;">'
        "Notificaci\u00f3n autom\u00e1tica de Sof\u00eda - SELEC."
        "</p></div></div>"
    )


def correo_cotizacion(
    borrador, encuesta, crm, creator, retell, titulo=None
):
    cliente = _pares(lineas_cliente(borrador))

    productos = [
        (
            texto(p.get("descripcion")),
            texto(p.get("marca")) or "\u2014",
            texto(p.get("numero_parte")) or "\u2014",
            texto(p.get("cantidad")),
        )
        for p in borrador.get("productos") or []
    ]

    gestion = [
        ("Responsable", "Patricio Cifuentes"),
        ("Propietario", "Luis Hurtado"),
        ("Plazo", "24 horas desde la creaci\u00f3n"),
    ]

    bloques = [
        _seccion(
            "Datos del cliente",
            ("Campo", "Informaci\u00f3n"), cliente,
        ),
        _seccion(
            "Productos solicitados",
            ("Producto", "Marca", "Nro. parte", "Cantidad"),
            productos,
        ),
        _seccion(
            "Informaci\u00f3n de gesti\u00f3n",
            ("Campo", "Detalle"), gestion,
        ),
    ]

    if encuesta:
        bloques.append(
            _seccion(
                "Encuesta de satisfacci\u00f3n",
                ("Campo", "Respuesta"),
                _pares(encuesta.splitlines()),
            )
        )

    return _correo_base(
        titulo or "Nueva cotizaci\u00f3n telef\u00f3nica",
        bloques,
        [
            (crm, "Abrir Negocio en Zoho CRM"),
            (creator, "Abrir licitaci\u00f3n en Creator"),
            (retell, "Consultar llamada en Retell"),
        ],
    )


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


def correo_caso(
    descripcion, crm, retell, tipo=None, titulo=None
):
    aliases = {
        "nombre_cliente": "Nombre",
        "rut_cliente": "RUT",
        "email_cliente": "Correo",
        "telefono_cliente": "Tel\u00e9fono",
        "direccion_entrega": "Direcci\u00f3n de entrega",
        "numero_factura": "Nro. de factura",
        "numero_oc": "Nro. de orden de compra",
        "descripcion_problema": "Descripci\u00f3n del problema",
        "productos_solicitados": "Productos solicitados",
        "nombre cliente": "Nombre",
        "telefono": "Tel\u00e9fono",
        "email": "Correo",
        "direccion": "Direcci\u00f3n",
        "direccion de entrega": "Direcci\u00f3n de entrega",
        "prioridad": "Prioridad",
        "resumen": "Resumen",
        "motivo de nota baja": "Motivo de calificaci\u00f3n baja",
    }

    cliente = []
    solicitud = []
    encuesta = []
    gestion = []

    responsable = {
        "postventa": "Deivys Almario",
        "consulta": "Patricio Cifuentes",
        "cotizacion_incompleta": "Patricio Cifuentes",
    }.get(tipo)

    if responsable:
        gestion.append(("Responsable", responsable))

    for campo, valor in _pares(limpiar_caso(descripcion)):
        clave = normalizar(campo)

        etiqueta = aliases.get(
            clave, campo.replace("_", " ").capitalize()
        )

        if clave == "datos pendientes":
            valor = ", ".join(
                aliases.get(
                    normalizar(x.strip()),
                    x.strip().replace("_", " "),
                )
                for x in valor.split(",")
            )

        if clave.startswith((
            "nombre", "empresa", "rut", "correo",
            "email", "telefono", "direccion", "contacto",
        )):
            cliente.append((etiqueta, valor))

        elif clave.startswith((
            "encuesta", "calificacion", "evaluacion",
            "motivo de nota", "comentario", "satisfaccion",
        )):
            encuesta.append((etiqueta, valor))

        elif clave.startswith((
            "prioridad", "resultado", "plazo", "responsable",
        )):
            if (etiqueta, valor) not in gestion:
                gestion.append((etiqueta, valor))

        else:
            solicitud.append((etiqueta, valor))

    bloques = [
        _seccion(
            "Datos del cliente",
            ("Campo", "Informaci\u00f3n"), cliente,
        ),
        _seccion(
            "Detalle de la solicitud",
            ("Campo", "Detalle"), solicitud,
        ),
        _seccion(
            "Informaci\u00f3n de gesti\u00f3n",
            ("Campo", "Detalle"), gestion,
        ),
        _seccion(
            "Encuesta de satisfacci\u00f3n",
            ("Campo", "Respuesta"), encuesta,
        ),
    ]

    return _correo_base(
        titulo or "Nueva solicitud telef\u00f3nica",
        bloques,
        [
            (crm, "Abrir Caso en Zoho CRM"),
            (retell, "Consultar llamada en Retell"),
        ],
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

"""Clasificacion comercial WhatsApp. Solo simulacion."""

import hashlib
import re

from services.retell_validacion import preparar_cotizacion_retell
from services.retell_validadores import (
    validar_email_retell,
    validar_telefono_retell,
)
from services.sofia.datos_relevantes import (
    CAMPOS, VACIOS, tiene_dato_relevante,
)

AGENTE = "agent_3870e8d629fa8ac32a77e07f73"
TIPOS = ("cotizacion", "postventa", "consulta")


def clasificar_chat(chat):

    def detener(motivo, estado="revision"):
        return {
            "estado": estado,
            "motivo": motivo,
            "solicitudes": [],
        }

    if not isinstance(chat, dict) or chat.get("agent_id") != AGENTE:
        return detener("otro_agente", "ignorar")

    if chat.get("chat_status") != "ended":
        return detener("chat_no_finalizado", "ignorar")

    cid = chat.get("chat_id")
    meta = chat.get("metadata")

    if not isinstance(cid, str) or not re.fullmatch(
        r"chat_[A-Za-z0-9_-]{1,123}", cid
    ):
        return detener("chat_id_invalido")

    if (
        not isinstance(meta, dict)
        or meta.get("channel") != "whatsapp"
        or meta.get("source") != "salesiq"
    ):
        return detener("origen_no_verificado")

    conv = meta.get("salesiq_conversation_id")

    if not isinstance(conv, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,200}", conv
    ):
        return detener("conversacion_invalida")

    inicio = chat.get("start_timestamp")

    if type(inicio) is not int or inicio <= 0:
        return detener("fecha_invalida")

    a = chat.get("chat_analysis")
    datos = a.get("custom_analysis_data") if isinstance(a, dict) else None

    if not isinstance(datos, dict):
        return detener("analisis_pendiente")

    flags = [datos.get("solicita_" + t) for t in TIPOS]

    if not all(type(v) is bool for v in flags):
        return detener("clasificacion_incompleta")

    tipos = [t for t, v in zip(TIPOS, flags) if v]

    if not tipos:
        return detener("sin_solicitud", "ignorar")

    datos = {
        k: v.strip() if isinstance(v, str) else v
        for k, v in datos.items()
        if not isinstance(v, str)
        or (
            v.strip()
            and " ".join(v.casefold().split()) not in VACIOS
        )
    }

    resumen = a.get("chat_summary")
    resumen = resumen.strip()[:4000] if isinstance(resumen, str) else ""

    solicitudes = []

    for tipo in tipos:

        clave = "wa_" + hashlib.sha256(
            (cid + "|" + tipo).encode()
        ).hexdigest()

        s = {
            "tipo": tipo,
            "clave_solicitud": clave,
            "chat_id": cid,
            "canal": "WhatsApp",
            "resumen": resumen,
        }

        if tipo == "cotizacion":

            r = preparar_cotizacion_retell(
                dict(datos, tipo_solicitud=tipo)
            )

            if r["lista"]:
                r["cotizacion"]["origen"] = "whatsapp"

                s.update(
                    estado="cotizacion_validada",
                    cotizacion=r["cotizacion"],
                    faltantes=[],
                )

                solicitudes.append(s)
                continue

            s.update(
                tipo="cotizacion_incompleta",
                faltantes=r["faltantes"],
            )

        categoria = s["tipo"]

        contacto = {
            k: datos[k]
            for k in CAMPOS[categoria]
            if isinstance(datos.get(k), str)
        }

        if categoria == "postventa" and not contacto.get("numero_oc"):
            if isinstance(datos.get("orden_compra"), str):
                contacto["numero_oc"] = datos["orden_compra"]

        if (
            "postventa" in tipos
            and "consulta" in tipos
            and categoria == "postventa"
        ):
            contacto.pop("motivo_contacto", None)

        if not validar_email_retell(contacto.get("email_cliente")):
            contacto.pop("email_cliente", None)

        if not validar_telefono_retell(contacto.get("telefono_cliente")):
            contacto.pop("telefono_cliente", None)

        s.update(
            contacto=contacto,
            estado=(
                "seguimiento_propuesto"
                if tiene_dato_relevante(contacto, categoria)
                else "revision"
            ),
        )

        solicitudes.append(s)

    return {
        "estado": "simulacion",
        "canal": "WhatsApp",
        "chat_id": cid,
        "salesiq_conversation_id": conv,
        "start_timestamp": inicio,
        "prueba": (
            meta.get("test") is True
            or conv.startswith("SOFIA_TEST_")
        ),
        "solicitudes": solicitudes,
    }

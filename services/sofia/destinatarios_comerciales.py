"""Ruteo común de correos comerciales. No envía mensajes."""
import os
import re

EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\Z")


def destinatarios_reales(tipo):
    responsables = {
        "cotizacion": "PATRICIO",
        "postventa": "DEIVYS",
        "consulta": "LUIS",
        "cotizacion_incompleta": "PATRICIO",
    }
    responsable = responsables.get(tipo)
    if responsable is None:
        return None
    nombres = (responsable,) + tuple(
        n for n in ("EDERTH", "ELIAN", "CAROLINA", "LUIS")
        if n != responsable
    )
    correos = [
        os.getenv("SOFIA_MAIL_" + n, "ederth@selec.cl" if n == "EDERTH" else "").strip()
        for n in nombres
    ]
    if any(EMAIL.fullmatch(c) is None for c in correos):
        return None
    if len({c.casefold() for c in correos}) != len(correos):
        return None
    return [{"email": c, "user_name": n.title()} for n, c in zip(nombres, correos)]

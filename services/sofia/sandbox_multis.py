
"""Compatibilidad del simulador antiguo con solicitudes multiples."""

import re
from collections import defaultdict


def separar_multis_simulacion(solicitudes):

    if not isinstance(solicitudes, list):
        return solicitudes, 0

    grupos = defaultdict(list)

    for solicitud in solicitudes:

        if not isinstance(solicitud, dict):
            return solicitudes, 0

        call_id = solicitud.get("call_id")

        if (
            not isinstance(call_id, str)
            or not re.fullmatch(
                r"call_[A-Za-z0-9_-]{1,123}", call_id
            )
        ):
            return solicitudes, 0

        grupos[call_id].append(solicitud)

    excluir = set()

    for call_id, grupo in grupos.items():

        if len(grupo) == 1:
            continue

        if len(grupo) != 2:
            return solicitudes, 0

        tipos = [s.get("tipo") for s in grupo]

        if not all(isinstance(t, str) for t in tipos):
            return solicitudes, 0

        if set(tipos) != {"consulta", "postventa"}:
            return solicitudes, 0

        fechas = [
            s.get("start_timestamp") for s in grupo
        ]

        if (
            not all(type(f) is int for f in fechas)
            or fechas[0] != fechas[1]
        ):
            return solicitudes, 0

        excluir.add(call_id)

    salida = [
        s for s in solicitudes
        if s["call_id"] not in excluir
    ]

    return salida, len(solicitudes) - len(salida)

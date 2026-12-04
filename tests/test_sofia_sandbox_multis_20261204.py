
from copy import deepcopy

import pytest

from services.sofia.sandbox_multis import (
    separar_multis_simulacion,
)

from services.retell_casos_lote import (
    consultar_consultas_en_lotes,
)


def solicitud(ident, tipo, fecha=1796328276908):
    return {
        "call_id": ident,
        "tipo": tipo,
        "start_timestamp": fecha,
    }


def test_llamada_mixta_no_rompe_simulacion():

    datos = [
        solicitud("call_mixta", "consulta"),
        solicitud("call_unica", "consulta"),
        solicitud("call_mixta", "postventa"),
    ]

    original = deepcopy(datos)

    salida, excluidas = separar_multis_simulacion(datos)

    assert excluidas == 2
    assert salida == [datos[1]]
    assert datos == original

    def consultar(ids):
        return {
            "estado": "ok",
            "resultados": {
                ident: {
                    "estado": "no_encontrado",
                    "registro_id": None,
                }
                for ident in ids
            },
        }

    resultado = consultar_consultas_en_lotes(
        salida,
        consultar,
    )

    assert resultado["estado"] == "ok"


def test_duplicado_real_conserva_bloqueo():

    datos = [
        solicitud("call_duplicada", "consulta"),
        solicitud("call_duplicada", "consulta"),
    ]

    salida, excluidas = separar_multis_simulacion(datos)

    assert excluidas == 0
    assert salida == datos

    with pytest.raises(ValueError):
        consultar_consultas_en_lotes(
            salida,
            lambda ids: None,
        )


def test_fechas_inconsistentes():

    datos = [
        solicitud("call_mixta", "consulta", 1),
        solicitud("call_mixta", "postventa", 2),
    ]

    assert separar_multis_simulacion(datos) == (datos, 0)


def test_llamadas_independientes():

    datos = [
        solicitud("call_uno", "consulta"),
        solicitud("call_dos", "postventa"),
    ]

    assert separar_multis_simulacion(datos) == (datos, 0)


def test_tres_registros_mismo_call():

    datos = [
        solicitud("call_mixta", "consulta"),
        solicitud("call_mixta", "postventa"),
        solicitud("call_mixta", "consulta"),
    ]

    assert separar_multis_simulacion(datos) == (datos, 0)


def test_identificador_invalido():

    datos = [
        solicitud("call invalida", "consulta"),
        solicitud("call invalida", "postventa"),
    ]

    assert separar_multis_simulacion(datos) == (datos, 0)


def test_lista_vacia():

    assert separar_multis_simulacion([]) == ([], 0)

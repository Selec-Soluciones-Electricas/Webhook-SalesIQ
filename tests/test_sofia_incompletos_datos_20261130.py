
import pytest

from services.retell_postventas import clasificar_postventa_sofia
from services.retell_consultas import clasificar_consulta_sofia
from services.sofia.cotizaciones_interrumpidas import (
    clasificar_cotizacion_interrumpida,
    preparar_borrador_caso_cotizacion_interrumpida,
)

AGENTE = "agent_sofia_test"

def llamada(tipo, datos):
    return {
        "agent_id": AGENTE,
        "call_id": "call_dato_unico_seguro",
        "start_timestamp": 1796000000000,
        "call_type": "phone_call",
        "call_status": "ended",
        "disconnection_reason": "user_hangup",
        "call_analysis": {
            "custom_analysis_data": {
                "tipo_solicitud": tipo,
                **datos,
            }
        },
    }

@pytest.mark.parametrize("tipo,funcion,campo,valor", [
    ("postventa", clasificar_postventa_sofia,
     "nombre_cliente", "Juan Perez"),
    ("postventa", clasificar_postventa_sofia,
     "rut_cliente", "12345678-5"),
    ("postventa", clasificar_postventa_sofia,
     "descripcion_problema", "El equipo no enciende"),
    ("consulta", clasificar_consulta_sofia,
     "nombre_cliente", "Juan Perez"),
    ("consulta", clasificar_consulta_sofia,
     "rut_cliente", "12345678-5"),
    ("consulta", clasificar_consulta_sofia,
     "motivo_contacto", "Necesito seguimiento de una solicitud"),
])
def test_un_dato_relevante_genera_caso(tipo, funcion, campo, valor):
    r = funcion(llamada(tipo, {campo: valor}), AGENTE)
    assert r["estado"] == "candidata_caso"
    assert r["contacto"]["telefono_cliente"] is None
    assert r["contacto"]["email_cliente"] is None

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_sin_datos_no_genera_caso(tipo, funcion):
    r = funcion(llamada(tipo, {}), AGENTE)
    assert r["estado"] != "candidata_caso"

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_solo_contactos_invalidos_no_generan_caso(tipo, funcion):
    r = funcion(llamada(tipo, {
        "telefono_cliente": "111111111",
        "email_cliente": "correo-invalido",
    }), AGENTE)
    assert r["estado"] != "candidata_caso"

@pytest.mark.parametrize("dato", [
    {"nombre_cliente": "Juan Perez"},
    {"rut_cliente": "12345678-5"},
    {"productos_solicitados": "Producto: teclado, cantidad 1"},
])
def test_cotizacion_incompleta_con_dato_util(dato):
    r = clasificar_cotizacion_interrumpida(
        llamada("cotizacion", dato),
        AGENTE,
        ["telefono_cliente", "email_cliente"],
    )
    assert r["estado"] == "candidata_caso"
    borrador = preparar_borrador_caso_cotizacion_interrumpida(r)
    assert borrador["modulo"] == "Cases"

def test_cotizacion_sin_datos_no_genera_caso():
    r = clasificar_cotizacion_interrumpida(
        llamada("cotizacion", {}),
        AGENTE,
        ["telefono_cliente", "nombre_cliente"],
    )
    assert r["estado"] != "candidata_caso"

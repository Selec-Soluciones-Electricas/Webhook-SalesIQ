
import pytest

from services.retell_postventas import clasificar_postventa_sofia
from services.retell_consultas import clasificar_consulta_sofia

AGENTE = "agent_sofia_prueba"

def llamada(tipo, telefono, correo, resumen=True):
    return {
        "agent_id": AGENTE,
        "call_type": "phone_call",
        "call_status": "ended",
        "disconnection_reason": "user_hangup",
        "call_id": "call_prueba_contactos",
        "call_analysis": {
            "call_summary": (
                "Solicitud que requiere seguimiento."
                if resumen else None
            ),
            "custom_analysis_data": {
                "tipo_solicitud": tipo,
                "nombre_cliente": "Cliente Prueba",
                "telefono_cliente": telefono,
                "email_cliente": correo,
                "rut_cliente": "12345678-5",
                "numero_factura": "FAC-PRUEBA",
                "descripcion_problema": "Producto con falla",
                "motivo_contacto": "Seguimiento de solicitud",
                "resultado_atencion": "requiere_gestion",
                "tipo_interlocutor": "cliente",
            },
        },
    }

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_contactos_validos(tipo, funcion):
    r = funcion(
        llamada(tipo, "+56912345678", "cliente@example.com"),
        AGENTE,
    )
    assert r["estado"] == "candidata_caso"

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_ambos_contactos_invalidos(tipo, funcion):
    r = funcion(
        llamada(tipo, "111111111", "correo-invalido"),
        AGENTE,
    )
    assert r["estado"] == "candidata_caso"
    assert r["contacto"]["telefono_cliente"] is None
    assert r["contacto"]["email_cliente"] is None

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_conservar_solo_correo_valido(tipo, funcion):
    r = funcion(
        llamada(tipo, "111111111", "cliente@example.com"),
        AGENTE,
    )
    assert r["estado"] == "candidata_caso"
    assert r["contacto"]["telefono_cliente"] is None
    assert r["contacto"]["email_cliente"] == "cliente@example.com"

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_conservar_solo_telefono_valido(tipo, funcion):
    r = funcion(
        llamada(tipo, "+56912345678", "correo-invalido"),
        AGENTE,
    )
    assert r["estado"] == "candidata_caso"
    assert r["contacto"]["telefono_cliente"] == "+56912345678"
    assert r["contacto"]["email_cliente"] is None

@pytest.mark.parametrize("tipo,funcion", [
    ("postventa", clasificar_postventa_sofia),
    ("consulta", clasificar_consulta_sofia),
])
def test_corte_sin_resumen_y_contacto_invalido(tipo, funcion):
    r = funcion(
        llamada(tipo, "111111111", "correo-invalido", resumen=False),
        AGENTE,
    )
    assert r["estado"] == "candidata_caso"
    assert r["contacto"]["telefono_cliente"] is None
    assert r["contacto"]["email_cliente"] is None

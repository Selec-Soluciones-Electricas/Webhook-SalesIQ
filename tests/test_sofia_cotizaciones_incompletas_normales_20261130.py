
from services.sofia.cotizaciones_interrumpidas import (
    clasificar_cotizacion_interrumpida,
    preparar_borrador_caso_cotizacion_interrumpida,
)

AGENTE = "agent_sofia_prueba"

def llamada(motivo, telefono="+56912345678"):
    return {
        "agent_id": AGENTE,
        "call_type": "phone_call",
        "call_status": "ended",
        "disconnection_reason": motivo,
        "call_id": "call_prueba_cotizacion_pendiente",
        "start_timestamp": 1795900000000,
        "call_analysis": {
            "custom_analysis_data": {
                "tipo_solicitud": "cotizacion",
                "nombre_cliente": "Cliente Prueba",
                "telefono_cliente": telefono,
            }
        },
    }

def test_fin_normal_con_datos_pendientes():
    resultado = clasificar_cotizacion_interrumpida(
        llamada("agent_hangup"), AGENTE, ["rut_cliente"]
    )
    assert resultado["estado"] == "candidata_caso"
    assert resultado["finalizacion_anticipada"] is False
    borrador = preparar_borrador_caso_cotizacion_interrumpida(resultado)
    descripcion = borrador["campos_propuestos"]["Description"]
    assert "La llamada termino con datos pendientes" in descripcion
    assert borrador["campos_propuestos"]["Case_Origin"] == "Phone"

def test_cliente_cuelga_con_datos_pendientes():
    resultado = clasificar_cotizacion_interrumpida(
        llamada("user_hangup"), AGENTE, ["rut_cliente"]
    )
    assert resultado["estado"] == "candidata_caso"
    assert resultado["finalizacion_anticipada"] is True
    borrador = preparar_borrador_caso_cotizacion_interrumpida(resultado)
    assert "El cliente corto" in borrador["campos_propuestos"]["Description"]

def test_error_tecnico_no_genera_caso():
    for motivo in ("error_asr", "voicemail_reached", "inactivity"):
        resultado = clasificar_cotizacion_interrumpida(
            llamada(motivo), AGENTE, ["rut_cliente"]
        )
        assert resultado["estado"] == "revision"

def test_sin_contacto_no_genera_caso():
    resultado = clasificar_cotizacion_interrumpida(
        llamada("agent_hangup", telefono=""),
        AGENTE,
        ["telefono_cliente", "rut_cliente"]
    )
    assert resultado["estado"] == "candidata_caso"
    assert resultado["contacto"]["nombre_cliente"] == "Cliente Prueba"
    assert resultado["contacto"]["telefono_cliente"] is None

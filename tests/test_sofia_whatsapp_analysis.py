from copy import deepcopy

import pytest

from services.sofia_whatsapp_analysis import (
    clasificar_chat, AGENTE,
)


def chat(**datos):
    return {
        "chat_id": "chat_prueba_001",
        "agent_id": AGENTE,
        "chat_status": "ended",
        "start_timestamp": 1798000000000,
        "metadata": {
            "channel": "whatsapp",
            "source": "salesiq",
            "salesiq_conversation_id": "SOFIA_TEST_317",
            "test": True,
        },
        "chat_analysis": {
            "chat_summary": "Prueba",
            "custom_analysis_data": {
                "solicita_cotizacion": False,
                "solicita_postventa": False,
                "solicita_consulta": False,
                **datos,
            },
        },
    }


def cotizacion():
    return chat(
        solicita_cotizacion=True,
        empresa="Empresa Ejemplo",
        rut_cliente="76-102-711-5",
        nombre_cliente="Ana Ejemplo",
        email_cliente="ana@example.com",
        telefono_cliente="+56912345678",
        direccion_entrega="Santiago",
        productos_solicitados=(
            "Producto 1 | Descripcion: Contactor | "
            "Marca: Schneider | Cantidad: 2"
        ),
    )


def test_saludo():
    assert clasificar_chat(chat())["estado"] == "ignorar"


def test_cotizacion():
    r = clasificar_chat(cotizacion())
    s = r["solicitudes"][0]

    assert r["prueba"]
    assert s["estado"] == "cotizacion_validada"
    assert s["cotizacion"]["rut"] == "76102711-5"
    assert s["cotizacion"]["origen"] == "whatsapp"
    assert "retell_call_id" not in s["cotizacion"]


def test_incompleta():
    s = clasificar_chat(chat(
        solicita_cotizacion=True,
        email_cliente="ana@example.com",
    ))["solicitudes"][0]

    assert s["tipo"] == "cotizacion_incompleta"
    assert s["estado"] == "seguimiento_propuesto"


def test_sin_datos():
    s = clasificar_chat(chat(
        solicita_cotizacion=True,
        empresa="No informado",
    ))["solicitudes"][0]

    assert s["estado"] == "revision"


def test_multisolicitud():
    c = cotizacion()
    d = c["chat_analysis"]["custom_analysis_data"]

    d.update(
        solicita_consulta=True,
        solicita_postventa=True,
        descripcion_problema="Equipo defectuoso",
        motivo_contacto="Horario",
    )

    original = deepcopy(c)
    r = clasificar_chat(c)
    s = r["solicitudes"]

    assert [x["tipo"] for x in s] == [
        "cotizacion", "postventa", "consulta"
    ]

    assert len({x["clave_solicitud"] for x in s}) == 3
    assert r == clasificar_chat(c)
    assert c == original
    assert "descripcion_problema" not in s[2]["contacto"]
    assert "motivo_contacto" not in s[1]["contacto"]


@pytest.mark.parametrize("campo,valor", [
    ("agent_id", "agent_telefono"),
    ("chat_status", "ongoing"),
    ("chat_id", "call_invalida"),
    ("metadata", {}),
    ("start_timestamp", None),
    ("chat_analysis", None),
])
def test_rechazos(campo, valor):
    c = cotizacion()
    c[campo] = valor
    assert not clasificar_chat(c)["solicitudes"]


def test_flags_invalidos():
    assert clasificar_chat(chat(
        solicita_consulta="true"
    ))["estado"] == "revision"


def test_contacto_invalido():
    s = clasificar_chat(chat(
        solicita_consulta=True,
        email_cliente="mal",
        telefono_cliente="123",
    ))["solicitudes"][0]

    assert s["estado"] == "revision"

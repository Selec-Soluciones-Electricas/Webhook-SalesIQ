import pytest
from unittest.mock import Mock
from concurrent.futures import ThreadPoolExecutor

from services.sofia_whatsapp_identity import crear_metadata
from services.sofia_whatsapp_sessions import SessionRecoveryError
from services.sofia_whatsapp_conversation import WhatsAppConversation


def preparar():
    client = Mock()

    chat = {
        "chat_id": "chat_prueba",
        "agent_id": "agent_prueba",
        "chat_status": "ongoing",
        "metadata": crear_metadata("123"),
    }

    client.create_chat.return_value = chat
    client.get_chat.return_value = chat
    client.request.return_value = {
        "messages": [{"role": "agent", "content": "Hola"}]
    }

    buscar = Mock(return_value=[])

    motor = WhatsAppConversation(
        client, "agent_prueba", buscar
    )

    return client, chat, buscar, motor


def test_creacion_y_respuesta():
    client, chat, buscar, motor = preparar()
    assert motor.responder("123", "m1", "Hola")["respuesta"] == "Hola"
    client.create_chat.assert_called_once()


def test_continuidad():
    client, chat, buscar, motor = preparar()
    motor.responder("123", "m1", "Hola")
    motor.responder("123", "m2", "Cotizacion")
    client.create_chat.assert_called_once()


def test_recuperacion():
    client, chat, buscar, motor = preparar()
    buscar.return_value = [chat]
    motor.responder("123", "m1", "Hola")
    client.create_chat.assert_not_called()


def test_concurrencia():
    client, chat, buscar, motor = preparar()
    with ThreadPoolExecutor(max_workers=4) as pool:
        resultados = list(pool.map(
            lambda n: motor.responder("123", str(n), "Hola"),
            range(4)
        ))
    assert len(resultados) == 4
    client.create_chat.assert_called_once()


def test_idempotencia():
    client, chat, buscar, motor = preparar()
    motor.responder("123", "m1", "Hola")
    motor.responder("123", "m1", "Hola")
    llamadas = client.request.call_args_list
    assert llamadas[0].args[2]["idempotency_key"] == llamadas[1].args[2]["idempotency_key"]


def test_creacion_incierta():
    client, chat, buscar, motor = preparar()
    client.create_chat.side_effect = TimeoutError()

    with pytest.raises(TimeoutError):
        motor.responder("123", "m1", "Hola")

    with pytest.raises(SessionRecoveryError):
        motor.responder("123", "m1", "Hola")

    client.create_chat.assert_called_once()


def test_chat_finalizado():
    client, chat, buscar, motor = preparar()
    chat["chat_status"] = "ended"
    buscar.return_value = [chat]

    with pytest.raises(SessionRecoveryError):
        motor.responder("123", "m1", "Hola")

    client.request.assert_not_called()


def test_aislamiento_cliente():
    client, chat, buscar, motor = preparar()

    with pytest.raises(SessionRecoveryError):
        motor.responder("456", "m1", "Hola")

    client.request.assert_not_called()

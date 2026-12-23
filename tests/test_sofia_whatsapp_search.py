import pytest
from unittest.mock import Mock

from services.sofia_whatsapp_identity import crear_metadata
from services.sofia_whatsapp_sessions import (
    RetellChatSearch, SessionRecoveryError
)


def chat(ident, conversation):
    return {
        "chat_id": ident,
        "agent_id": "agent_prueba",
        "metadata": crear_metadata(conversation),
    }


def test_recuperacion():
    client = Mock()
    client.request.return_value = {
        "items": [chat("chat_1", "123"), chat("chat_2", "456")],
        "has_more": False,
    }

    buscar = RetellChatSearch(client, "agent_prueba")
    assert buscar(crear_metadata("123")) == [chat("chat_1", "123")]


def test_paginacion():
    client = Mock()
    client.request.side_effect = [
        {
            "items": [chat("chat_1", "456")],
            "has_more": True,
            "pagination_key": "pagina_2",
        },
        {
            "items": [chat("chat_2", "123")],
            "has_more": False,
        },
    ]

    buscar = RetellChatSearch(client, "agent_prueba")
    assert buscar(crear_metadata("123")) == [chat("chat_2", "123")]
    assert client.request.call_count == 2


def test_paginacion_incompleta():
    client = Mock()
    client.request.return_value = {
        "items": [],
        "has_more": True,
    }

    with pytest.raises(SessionRecoveryError):
        RetellChatSearch(client, "agent_prueba")(crear_metadata("123"))


def test_respuesta_invalida():
    client = Mock()
    client.request.return_value = {}

    with pytest.raises(SessionRecoveryError):
        RetellChatSearch(client, "agent_prueba")(crear_metadata("123"))


def test_sin_coincidencias():
    client = Mock()
    client.request.return_value = {
        "items": [],
        "has_more": False,
    }

    assert RetellChatSearch(client, "agent_prueba")(
        crear_metadata("123")
    ) == []

import unittest
from unittest.mock import Mock

from services.sofia_whatsapp_identity import crear_metadata
from services.sofia_whatsapp_sessions import (
    WhatsAppSessionManager,
    SessionRecoveryError,
)


class TestWhatsAppSessions(unittest.TestCase):

    def setUp(self):
        self.client = Mock()
        self.buscar = Mock(return_value=[])

        self.manager = WhatsAppSessionManager(
            self.client,
            "agent_prueba",
            self.buscar,
        )

        self.chat = {
            "chat_id": "chat_prueba",
            "agent_id": "agent_prueba",
            "metadata": crear_metadata("123"),
        }

    def test_recuperar_existente(self):
        self.buscar.return_value = [self.chat]
        result = self.manager.recuperar("123")
        self.assertEqual(result["chat_id"], "chat_prueba")

    def test_sin_conversacion(self):
        self.assertIsNone(self.manager.recuperar("123"))
        self.client.create_chat.assert_not_called()

    def test_no_mezclar_clientes(self):
        self.buscar.return_value = [self.chat]
        self.assertIsNone(self.manager.recuperar("456"))

    def test_no_mezclar_agentes(self):
        self.chat["agent_id"] = "agent_otro"
        self.buscar.return_value = [self.chat]
        self.assertIsNone(self.manager.recuperar("123"))

    def test_bloquear_duplicados(self):
        self.buscar.return_value = [
            self.chat,
            dict(self.chat, chat_id="chat_otro"),
        ]
        with self.assertRaises(SessionRecoveryError):
            self.manager.recuperar("123")

    def test_error_busqueda(self):
        self.buscar.side_effect = TimeoutError()
        with self.assertRaises(SessionRecoveryError):
            self.manager.recuperar("123")
        self.client.create_chat.assert_not_called()

    def test_respuesta_invalida(self):
        self.buscar.return_value = None
        with self.assertRaises(SessionRecoveryError):
            self.manager.recuperar("123")

    def test_registro_invalido(self):
        self.buscar.return_value = [None]
        with self.assertRaises(SessionRecoveryError):
            self.manager.recuperar("123")

    def test_chat_id_ausente(self):
        self.chat.pop("chat_id")
        self.buscar.return_value = [self.chat]
        with self.assertRaises(SessionRecoveryError):
            self.manager.recuperar("123")

    def test_metadata_busqueda(self):
        self.manager.recuperar("123")
        self.buscar.assert_called_once_with(
            crear_metadata("123")
        )

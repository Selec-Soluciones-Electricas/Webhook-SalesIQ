import unittest

from services.sofia_whatsapp_identity import (
    WhatsAppIdentityError,
    obtener_conversation_id,
    crear_metadata,
    corresponde_conversacion,
)


class TestWhatsAppIdentity(unittest.TestCase):

    def test_conversation_id(self):
        payload = {
            "visitor": {
                "active_conversation_id": "123456789",
                "visitor_id": "otro_id",
            }
        }
        self.assertEqual(
            obtener_conversation_id(payload),
            "123456789",
        )

    def test_no_usar_visitor_id_como_respaldo(self):
        with self.assertRaises(WhatsAppIdentityError):
            obtener_conversation_id({
                "visitor": {"visitor_id": "123"}
            })

    def test_identificadores_invalidos(self):
        for value in (None, "", " ", "../123", 123):
            with self.subTest(value=value):
                with self.assertRaises(WhatsAppIdentityError):
                    crear_metadata(value)

    def test_metadata(self):
        self.assertEqual(
            crear_metadata("123"),
            {
                "channel": "whatsapp",
                "source": "salesiq",
                "salesiq_conversation_id": "123",
            },
        )

    def test_coincidencia_correcta(self):
        chat = {
            "agent_id": "agent_prueba",
            "metadata": crear_metadata("123"),
        }
        self.assertTrue(
            corresponde_conversacion(
                chat, "123", "agent_prueba"
            )
        )

    def test_conversacion_diferente(self):
        chat = {
            "agent_id": "agent_prueba",
            "metadata": crear_metadata("456"),
        }
        self.assertFalse(
            corresponde_conversacion(
                chat, "123", "agent_prueba"
            )
        )

    def test_agente_diferente(self):
        chat = {
            "agent_id": "agent_otro",
            "metadata": crear_metadata("123"),
        }
        self.assertFalse(
            corresponde_conversacion(
                chat, "123", "agent_prueba"
            )
        )

    def test_metadata_ausente(self):
        self.assertFalse(
            corresponde_conversacion(
                {}, "123", "agent_prueba"
            )
        )

    def test_canal_diferente(self):
        metadata = crear_metadata("123")
        metadata["channel"] = "web"

        self.assertFalse(
            corresponde_conversacion(
                {
                    "agent_id": "agent_prueba",
                    "metadata": metadata,
                },
                "123",
                "agent_prueba",
            )
        )

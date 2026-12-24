"""Cierre probado con transportes simulados; sin red."""
import os
import time
import unittest
from unittest.mock import Mock, patch

from services.sofia_whatsapp_conversation import WhatsAppConversation
from services.sofia_whatsapp_identity import crear_metadata
from services.sofia_whatsapp_sessions import SessionRecoveryError
from services.sofia_whatsapp_analysis import AGENTE

NOW = int(time.time() * 1000)
CONV = "SOFIA_TEST_END"
CID = "chat_end"
TOKEN = "x" * 40


def chat(status="ongoing"):
    return {"chat_id": CID, "agent_id": AGENTE, "chat_status": status,
            "start_timestamp": NOW - 1000, "metadata": crear_metadata(CONV)}


class TestEnd(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.buscar = Mock(return_value=[chat()])
        self.actual = chat()
        self.client.get_chat.side_effect = lambda cid: dict(self.actual)
        self.client.end_chat.side_effect = lambda cid: self.actual.update(chat_status="ended")
        self.motor = WhatsAppConversation(self.client, AGENTE, self.buscar)

    def close(self, **kw):
        return self.motor.finalizar(CONV, NOW, NOW - 10000, **kw)

    def test_cierre_confirmado_y_repetido(self):
        self.assertEqual(self.close()["motivo"], "cierre_confirmado")
        self.assertEqual(self.close()["motivo"], "ya_finalizado")
        self.client.end_chat.assert_called_once_with(CID)
        self.client.create_chat.assert_not_called()

    def test_reinicio_ya_finalizado(self):
        self.actual["chat_status"] = "ended"
        self.assertEqual(self.close()["motivo"], "ya_finalizado")
        self.client.end_chat.assert_not_called()

    def test_sin_chat_no_crea(self):
        self.buscar.return_value = []
        self.assertEqual(self.close()["motivo"], "chat_no_encontrado")
        self.client.end_chat.assert_not_called()
        self.client.create_chat.assert_not_called()

    def test_busqueda_ambigua(self):
        self.buscar.return_value = [chat(), chat()]
        with self.assertRaises(SessionRecoveryError):
            self.close()
        self.client.end_chat.assert_not_called()

    def test_otro_agente(self):
        self.actual["agent_id"] = "agent_other"
        with self.assertRaises(SessionRecoveryError):
            self.close()
        self.client.end_chat.assert_not_called()

    def test_chat_fijado_distinto(self):
        with self.assertRaises(SessionRecoveryError):
            self.close(fijado="chat_other")
        self.client.end_chat.assert_not_called()

    def test_fecha_antigua(self):
        self.actual["start_timestamp"] = NOW - 20000
        with self.assertRaises(SessionRecoveryError):
            self.close()
        self.client.end_chat.assert_not_called()

    def test_evento_anterior_al_chat(self):
        with self.assertRaises(SessionRecoveryError):
            self.motor.finalizar(CONV, NOW - 2000, NOW - 10000)
        self.client.end_chat.assert_not_called()

    def test_resultado_incierto_no_repite(self):
        self.client.end_chat.side_effect = TimeoutError()
        self.assertEqual(self.close()["motivo"], "cierre_no_confirmado")
        self.assertEqual(self.close()["motivo"], "cierre_anterior_no_confirmado")
        self.client.end_chat.assert_called_once()
        with self.assertRaises(SessionRecoveryError):
            self.motor.responder(CONV, "m1", "hola")
        self.client.request.assert_not_called()

    def test_timeout_pero_confirmado(self):
        def cerrar(cid):
            self.actual["chat_status"] = "ended"
            raise TimeoutError()
        self.client.end_chat.side_effect = cerrar
        self.assertEqual(self.close()["estado"], "finalizado")

    def test_estado_desconocido(self):
        self.actual["chat_status"] = "error"
        self.assertEqual(self.close()["estado"], "revision")
        self.client.end_chat.assert_not_called()


class TestEndRoute(unittest.TestCase):
    def test_ruta_autorizaciones_y_cierre(self):
        from flask import Flask
        from routes.sofia_whatsapp import bp
        app = Flask(__name__)
        app.register_blueprint(bp)
        env = {"SOFIA_WHATSAPP_ENABLED": "true", "SOFIA_WHATSAPP_END_ENABLED": "true",
               "SOFIA_WHATSAPP_TOKEN": TOKEN, "SOFIA_WHATSAPP_PILOT_CONVERSATION_ID": CONV,
               "SOFIA_WHATSAPP_CRM_START_MS": str(NOW - 10000)}
        data = {"event": "conversation.completed", "channel": "whatsapp", "status": "Closed",
                "conversation_id": CONV, "end_timestamp": NOW}
        headers = {"Authorization": "Bearer " + TOKEN}
        url = "/sofia/whatsapp/end"
        with patch.dict(os.environ, env, clear=True), patch("routes.sofia_whatsapp.obtener_motor") as m:
            c = app.test_client()
            del os.environ["SOFIA_WHATSAPP_END_ENABLED"]
            self.assertEqual(c.post(url, json=data, headers=headers).status_code, 503)
            os.environ["SOFIA_WHATSAPP_END_ENABLED"] = "true"
            self.assertEqual(c.post(url, json=data).status_code, 401)
            self.assertEqual(c.post(url, json=dict(data, channel="website"), headers=headers).status_code, 400)
            self.assertEqual(c.post(url, json=dict(data, conversation_id="otra"), headers=headers).status_code, 403)
            self.assertEqual(c.post(url, json=dict(data, end_timestamp="123"), headers=headers).status_code, 400)
            m.assert_not_called()
            m.return_value.finalizar.return_value = {"estado": "finalizado"}
            self.assertEqual(c.post(url, json=data, headers=headers).status_code, 200)
            m.return_value.finalizar.assert_called_once_with(CONV, NOW, NOW - 10000, "")

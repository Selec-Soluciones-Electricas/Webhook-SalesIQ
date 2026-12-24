"""Pruebas sin red ni escrituras reales."""
import os
import unittest
from unittest.mock import Mock, patch

from services.sofia_whatsapp_recovery import recuperar_whatsapp, _LOCK
from test_sofia_whatsapp_produccion import ENV, chat, FakeCRM


class TestRecovery(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, dict(ENV, SOFIA_WHATSAPP_RECOVERY_ENABLED="true"), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = Mock()
        self.client.get_chat.return_value = chat()
        self.buscar = Mock(return_value=[chat()])
        self.verificar = Mock(return_value={"estado": "procesado", "resultados": [
            {"tipo": "consulta", "estado": "ya_registrado", "id": "123",
             "correo": {"estado": "revision", "motivo": "no_reenviar_existente"}}]})

    def run_flow(self, autorizar=True):
        return recuperar_whatsapp(autorizar=autorizar, cliente=self.client,
                                  buscar=self.buscar, verificar=self.verificar)

    def test_apagado_default(self):
        del os.environ["SOFIA_WHATSAPP_RECOVERY_ENABLED"]
        self.assertEqual(self.run_flow()["estado"], "desactivado")
        self.buscar.assert_not_called()

    def test_sin_autorizacion(self):
        self.assertEqual(self.run_flow(False)["estado"], "desactivado")
        self.buscar.assert_not_called()

    def test_sin_chat(self):
        self.buscar.return_value = []
        self.assertEqual(self.run_flow()["motivo"], "chat_no_encontrado")
        self.client.get_chat.assert_not_called()

    def test_paginacion_incierta(self):
        self.buscar.side_effect = RuntimeError()
        self.assertEqual(self.run_flow()["motivo"], "recuperacion_no_confirmada")
        self.verificar.assert_not_called()

    def test_duplicados(self):
        self.buscar.return_value = [chat(), chat()]
        self.assertEqual(self.run_flow()["estado"], "bloqueado")
        self.verificar.assert_not_called()

    def test_identidad_cambiada(self):
        self.client.get_chat.return_value["metadata"]["salesiq_conversation_id"] = "otro"
        self.assertEqual(self.run_flow()["motivo"], "identidad_no_verificada")
        self.verificar.assert_not_called()

    def test_fecha_anterior(self):
        self.client.get_chat.return_value["start_timestamp"] = int(ENV["SOFIA_WHATSAPP_CRM_START_MS"]) - 1
        self.assertEqual(self.run_flow()["motivo"], "chat_fuera_de_ventana")
        self.verificar.assert_not_called()

    def test_espera_sin_cerrar(self):
        self.client.get_chat.return_value["chat_status"] = "ongoing"
        self.assertEqual(self.run_flow()["motivo"], "chat_en_curso")
        self.client.end_chat.assert_not_called()
        self.verificar.assert_not_called()

    def test_espera_analisis(self):
        self.client.get_chat.return_value.pop("chat_analysis")
        self.assertEqual(self.run_flow()["motivo"], "analisis_pendiente")
        self.verificar.assert_not_called()

    def test_descubrimiento_sin_aprobacion(self):
        del os.environ["SOFIA_WHATSAPP_CRM_ALLOWED_CHAT_ID"]
        r = self.run_flow()
        self.assertEqual(r["motivo"], "requiere_aprobacion_chat_y_plan")
        self.assertEqual(r["chat_id"], "chat_31744")
        self.assertEqual(r["plan_propuesto"], "consulta")
        self.verificar.assert_not_called()

    def test_plan_diferente(self):
        os.environ["SOFIA_WHATSAPP_CRM_APPROVED_PLAN"] = "postventa"
        self.assertEqual(self.run_flow()["motivo"], "requiere_aprobacion_chat_y_plan")
        self.verificar.assert_not_called()

    def test_chat_fijado_diferente(self):
        os.environ["SOFIA_WHATSAPP_CRM_ALLOWED_CHAT_ID"] = "chat_otra"
        self.assertEqual(self.run_flow()["motivo"], "chat_no_autorizado")
        self.verificar.assert_not_called()

    def test_verificacion_sin_alta_aun_con_flags(self):
        r = self.run_flow()
        self.assertEqual(r["estado"], "procesado")
        self.verificar.assert_called_once_with(autorizar=True, permitir_alta=False, cliente=self.client)
        self.assertEqual(r["resultados"], [{"tipo": "consulta", "estado": "ya_registrado", "correo": "revision"}])

    def test_ausente_no_crea_en_crm_real_simulado(self):
        from services.sofia_whatsapp_produccion import procesar_whatsapp
        crm = FakeCRM()
        def verificar(**kwargs):
            return procesar_whatsapp(**kwargs, conexion=crm.conn(), http_post=crm.post)
        r = recuperar_whatsapp(autorizar=True, cliente=self.client, buscar=self.buscar, verificar=verificar)
        self.assertEqual(r["resultados"][0]["motivo"], "ausente_sin_autorizacion_de_alta")
        crm.post.assert_not_called()

    def test_concurrente(self):
        _LOCK.acquire()
        try:
            self.assertEqual(self.run_flow()["motivo"], "ejecucion_en_curso")
            self.buscar.assert_not_called()
        finally:
            _LOCK.release()


class TestRecoveryRoute(unittest.TestCase):
    def test_ruta_solo_lectura(self):
        from flask import Flask
        from routes.sofia_whatsapp import bp
        app = Flask(__name__)
        app.register_blueprint(bp)
        with patch.dict(os.environ, {"CRON_SECRET": "secreto-prueba", "CRON_SECRET_EN_URL": "on"}, clear=True), \
             patch("services.sofia_whatsapp_recovery.recuperar_whatsapp", return_value={"estado": "pendiente"}) as f:
            c = app.test_client()
            url = "/cron/sofia/whatsapp/recovery"
            self.assertEqual(c.post(url + "?secret=secreto-prueba").status_code, 401)
            headers = {"X-Cron-Secret": "secreto-prueba"}
            self.assertEqual(c.post(url, headers=dict(headers, **{"X-Sofia-Whatsapp-Operation": "create"})).status_code, 400)
            f.assert_not_called()
            self.assertEqual(c.post(url, headers=headers).status_code, 200)
            f.assert_called_once_with(autorizar=True)

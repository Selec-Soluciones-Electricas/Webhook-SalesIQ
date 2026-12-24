"""Pruebas sin red. Todos los transportes de producción son simulados."""
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from copy import deepcopy

from services.sofia_whatsapp_analysis import AGENTE
from services.sofia_whatsapp_produccion import procesar_whatsapp, _INTENTOS, _preflight
from services.sofia_whatsapp_crm import preparar_borradores_crm
from services.sofia import sincronizacion_creator_produccion as creator

NOW = int(datetime.now(timezone.utc).timestamp() * 1000)
ENV = {
    "SOFIA_WHATSAPP_CRM_ENABLED": "true",
    "SOFIA_WHATSAPP_CRM_WRITES_ENABLED": "true",
    "SOFIA_WHATSAPP_CRM_WRITES_APPROVED": "true",
    "SOFIA_WHATSAPP_CRM_ALLOWED_CHAT_ID": "chat_31744",
    "SOFIA_WHATSAPP_PILOT_CONVERSATION_ID": "SOFIA_TEST_31744",
    "SOFIA_WHATSAPP_CRM_START_MS": str(NOW - 60000),
    "SOFIA_WHATSAPP_CRM_APPROVED_PLAN": "consulta",
    "SOFIA_PROD_REAL_CASES_ENABLED": "true",
    "SOFIA_PROD_REAL_CASES_WRITES_ENABLED": "true",
    "SOFIA_WHATSAPP_MAIL_ENABLED": "true",
    "SOFIA_WHATSAPP_MAIL_APPROVED": "true",
    "SOFIA_WHATSAPP_MAIL_FROM": "notifica@example.com",
}


def chat(cotizar=False):
    datos = {"solicita_cotizacion": cotizar, "solicita_postventa": False,
             "solicita_consulta": not cotizar, "nombre_cliente": "Ana Ejemplo",
             "email_cliente": "ana@example.com", "telefono_cliente": "+56912345678",
             "motivo_contacto": "Estado de pedido", "empresa": "Empresa Prueba",
             "rut_cliente": "76-102-711-5", "direccion_entrega": "Santiago",
             "productos_solicitados": "Producto 1 | Descripcion: Contactor | Marca: Schneider | Cantidad: 2"}
    return {"agent_id": AGENTE, "chat_id": "chat_31744", "chat_status": "ended",
            "start_timestamp": NOW - 1000,
            "metadata": {"channel": "whatsapp", "source": "salesiq",
                         "salesiq_conversation_id": "SOFIA_TEST_31744"},
            "chat_analysis": {"custom_analysis_data": datos, "chat_summary": "Resumen <prueba>"}}


def resp(status, body=None):
    r = Mock(status_code=status)
    r.json.return_value = body or {}
    return r


class FakeCRM:
    def __init__(self):
        self.data = {}
        self.post = Mock(side_effect=self._post)
        self.get = Mock(side_effect=self._get)

    def _get(self, url, **kw):
        modulo = url.split("/")[-2]
        if url.endswith("/search"):
            rows = list(self.data.get(modulo, {}).values())
            return resp(200, {"data": rows, "info": {"more_records": False}}) if rows else resp(204)
        rid = url.split("/")[-1]
        fila = self.data.get(modulo, {}).get(rid)
        return resp(200, {"data": [deepcopy(fila)]}) if fila else resp(404)

    def _post(self, url, **kw):
        if url.endswith("/send_mail"):
            return resp(200, {"data": [{"code": "SUCCESS", "status": "success"}]})
        modulo = url.split("/")[-1]
        rid = "4358923000000000011"
        payload = deepcopy(kw["json"]["data"][0])
        self.data.setdefault(modulo, {})[rid] = dict(payload, id=rid)
        return resp(201, {"data": [{"code": "SUCCESS", "status": "success", "details": {"id": rid}}]})

    def conn(self):
        return {"base": "https://www.zohoapis.com", "obtener_token": lambda: "simulado",
                "http_get": self.get}


class TestProduccion(unittest.TestCase):
    def setUp(self):
        self.crm = FakeCRM()
        self.client = Mock()
        self.client.get_chat.return_value = chat()
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.pre = patch("services.sofia_whatsapp_produccion._preflight", return_value=True)
        self.pre.start()
        self.addCleanup(self.pre.stop)
        _INTENTOS.clear()
        self.addCleanup(_INTENTOS.clear)

    def run_flow(self, alta=True):
        return procesar_whatsapp(autorizar=True, permitir_alta=alta, cliente=self.client,
                                  conexion=self.crm.conn(), http_post=self.crm.post)

    def test_default_off(self):
        os.environ.pop("SOFIA_WHATSAPP_CRM_ENABLED")
        self.assertEqual(self.run_flow()["estado"], "desactivado")
        self.client.get_chat.assert_not_called()
        self.crm.post.assert_not_called()

    def test_cron_solo_lectura(self):
        self.assertEqual(self.run_flow(False)["resultados"][0]["estado"], "revision")
        self.crm.post.assert_not_called()

    def test_aprobacion_doble(self):
        os.environ.pop("SOFIA_WHATSAPP_CRM_WRITES_APPROVED")
        self.assertEqual(self.run_flow()["resultados"][0]["estado"], "revision")
        self.crm.post.assert_not_called()

    def test_agente_ajeno(self):
        self.client.get_chat.return_value["agent_id"] = "agent_otra"
        self.assertEqual(self.run_flow()["motivo"], "chat_no_autorizado")
        self.crm.get.assert_not_called()

    def test_plan_distinto(self):
        os.environ["SOFIA_WHATSAPP_CRM_APPROVED_PLAN"] = "postventa"
        self.assertEqual(self.run_flow()["motivo"], "plan_no_aprobado")
        self.crm.post.assert_not_called()

    def test_sin_analysis(self):
        self.client.get_chat.return_value.pop("chat_analysis")
        self.assertEqual(self.run_flow()["estado"], "revision")
        self.crm.get.assert_not_called()

    def test_conversacion_ajena(self):
        self.client.get_chat.return_value["metadata"]["salesiq_conversation_id"] = "otro"
        self.assertEqual(self.run_flow()["motivo"], "conversacion_no_autorizada")
        self.crm.get.assert_not_called()

    def test_caso_y_correo_sin_duplicar(self):
        r = self.run_flow()["resultados"][0]
        self.assertEqual(r["estado"], "creado")
        self.assertEqual(r["correo"]["estado"], "enviado")
        payload = self.crm.post.call_args_list[0].kwargs["json"]
        self.assertEqual(payload["trigger"], [])
        self.assertEqual(payload["data"][0]["Owner"]["id"], "4358923000000251013")
        self.assertTrue(payload["data"][0]["Registro_de_prueba_Sof_a"])
        correo = self.crm.post.call_args_list[1].kwargs["json"]["data"][0]
        self.assertEqual(correo["to"][0]["email"], "ederth@selec.cl")
        self.assertNotIn("cc", correo)
        self.assertIn("&lt;prueba&gt;", correo["content"])
        self.assertEqual(self.run_flow()["resultados"][0]["estado"], "ya_registrado")
        self.assertEqual(self.crm.post.call_count, 2)

    def test_envio_incierto_no_reenvia(self):
        original = self.crm._post
        def fallo(url, **kw):
            if url.endswith("/send_mail"):
                raise TimeoutError()
            return original(url, **kw)
        self.crm.post.side_effect = fallo
        self.assertEqual(self.run_flow()["resultados"][0]["correo"]["estado"], "resultado_incierto")
        self.assertEqual(self.run_flow()["resultados"][0]["estado"], "ya_registrado")
        self.assertEqual(self.crm.post.call_count, 2)

    def test_alta_incierta_no_reintenta_en_proceso(self):
        self.crm.post.side_effect = TimeoutError()
        self.assertEqual(self.run_flow()["resultados"][0]["estado"], "resultado_incierto")
        self.assertEqual(self.run_flow()["resultados"][0]["motivo"], "alta_ya_intentada_revision_manual")
        self.crm.post.assert_called_once()

    def test_busqueda_inconclusa(self):
        self.crm.get.side_effect = None
        self.crm.get.return_value = resp(200, {"data": [], "info": {"more_records": True}})
        self.assertEqual(self.run_flow()["resultados"][0]["estado"], "bloqueado")
        self.crm.post.assert_not_called()

    def test_conflicto_entre_modulos(self):
        item = preparar_borradores_crm(chat())["registros"][0]
        self.crm.data["Deals"] = {"123": {"id": "123", "Retell_Call_ID": item["clave_solicitud"]}}
        self.assertEqual(self.run_flow()["resultados"][0]["motivo"], "conflicto_entre_modulos")
        self.crm.post.assert_not_called()

    def test_preflight_bloquea(self):
        with patch("services.sofia_whatsapp_produccion._preflight", return_value=False):
            self.assertEqual(self.run_flow()["resultados"][0]["motivo"], "metadatos_whatsapp_no_listos")
        self.crm.post.assert_not_called()

    def test_cotizacion_y_recuperacion(self):
        self.client.get_chat.return_value = chat(True)
        os.environ["SOFIA_WHATSAPP_CRM_APPROVED_PLAN"] = "cotizacion"
        os.environ["SOFIA_PROD_COMMERCIAL_PATRICIO_ID"] = "4358923000098163001"
        with patch("services.sofia_whatsapp_produccion._configuracion", return_value={"estado": "autorizado", "dias": 7}), \
             patch("services.sofia_whatsapp_produccion.diagnosticar_campos_comerciales", return_value={"estado": "listo"}), \
             patch("services.sofia_whatsapp_produccion.resolver_clientes_cotizacion_comercial", return_value={"estado": "resueltos", "account_id": "100", "contact_id": "200"}), \
             patch("services.sofia_whatsapp_produccion._creator", return_value={"estado": "sincronizado", "creator_id": "4710567000001234567"}) as cr:
            self.assertEqual(self.run_flow()["resultados"][0]["estado"], "creado")
            payload = self.crm.post.call_args_list[0].kwargs["json"]["data"][0]
            self.assertEqual(payload["Type"], "Whatsapp")
            self.assertEqual(payload["Lead_Source"], "Chat Whatsapp")
            self.assertEqual(payload["Asignado_a"]["id"], "4358923000098163001")
            self.assertFalse(cr.call_args.kwargs["recuperar"])
            self.assertEqual(self.run_flow()["resultados"][0]["estado"], "ya_registrado")
            self.assertTrue(cr.call_args.kwargs["recuperar"])
            self.assertEqual(self.crm.post.call_count, 2)


class TestCreatorWhatsApp(unittest.TestCase):
    def test_recuperacion_ausente_sin_altas(self):
        b = preparar_borradores_crm(chat(True))["registros"][0]["borrador"]
        rid = "4358923000000000011"
        deal = {"id": rid, "Retell_Call_ID": b["clave_solicitud"],
                "Type": "Whatsapp", "Lead_Source": "Chat Whatsapp",
                "Account_Name": {"id": "4358923000000000022"},
                "Contact_Name": {"id": "4358923000000000033"}}
        post, put = Mock(), Mock()
        with patch.object(creator, "_crm_registro", return_value=deal), \
             patch.object(creator, "_buscar_creator", return_value={"estado": "ausente"}):
            r = creator.sincronizar_licitacion_sofia(deal_id=rid, call_id=b["clave_solicitud"],
                borrador=b, crm_token="fake", conexion={"base": "https://www.zohoapis.com", "http_get": Mock()},
                creator_token="fake", creator_get=Mock(), creator_post=post, crm_put=put,
                canal="whatsapp", solo_recuperar=True)
        self.assertEqual(r["motivo"], "creator_ausente_revision_manual")
        post.assert_not_called()
        put.assert_not_called()

    def test_creator_alta_y_enlace_sin_audio(self):
        from test_sofia_sincronizacion_creator_20261201 import ServicioFalso, DEAL_ID
        f = ServicioFalso()
        b = preparar_borradores_crm(chat(True))["registros"][0]["borrador"]
        f.deal.update(Retell_Call_ID=b["clave_solicitud"], Type="Whatsapp",
                      Lead_Source="Chat Whatsapp", Deal_Name="Cotizacion WhatsApp")
        args = dict(deal_id=DEAL_ID, call_id=b["clave_solicitud"], borrador=b,
                    crm_token="fake", conexion={"base": "https://www.zohoapis.com", "http_get": f.crm_get},
                    creator_token="fake", creator_get=f.creator_get, creator_post=f.creator_post,
                    crm_put=f.crm_put, canal="whatsapp")
        with patch.dict(os.environ, {"SOFIA_WHATSAPP_CREATOR_PORTAL": "WhatsApp",
                        "SOFIA_WHATSAPP_CREATOR_FUENTE": "Chat Whatsapp"}, clear=True), \
             patch("services.sofia.audio_registros.guardar_creator") as audio:
            r = creator.sincronizar_licitacion_sofia(**args)
            self.assertEqual(r["estado"], "sincronizado")
            self.assertEqual(f.lics[0]["Portal"], "WhatsApp")
            self.assertEqual(f.lics[0]["Fuente_de_Posible_cliente"], "Chat Whatsapp")
            self.assertEqual(len(f.lics[0]["Listado_de_productos"]), 1)
            self.assertEqual(len(f.clients), 1)
            self.assertEqual(creator.sincronizar_licitacion_sofia(**args, solo_recuperar=True)["estado"], "sincronizado")
            self.assertEqual(len(f.lics), 1)
            audio.assert_not_called()


class TestMetadatos(unittest.TestCase):
    def test_origen_y_unicidad_verificados(self):
        payload = preparar_borradores_crm(chat())["registros"][0]["campos"]
        campos = [{"api_name": n, "operation_type": {"api_create": True},
                   "unique": n == "ID_de_llamada_Retell",
                   "pick_list_values": [{"actual_value": v}]} for n, v in payload.items()]
        get = Mock(return_value=resp(200, {"fields": campos}))
        conn = {"http_get": get}
        self.assertTrue(_preflight(conn, "fake", "Cases", payload))
        next(f for f in campos if f["api_name"] == "Case_Origin")["pick_list_values"] = []
        self.assertFalse(_preflight(conn, "fake", "Cases", payload))
        next(f for f in campos if f["api_name"] == "Case_Origin")["pick_list_values"] = [{"actual_value": "WhatsApp"}]
        next(f for f in campos if f["api_name"] == "ID_de_llamada_Retell")["unique"] = False
        self.assertFalse(_preflight(conn, "fake", "Cases", payload))


class TestRutaComercial(unittest.TestCase):
    def test_ruta_autorizada_y_solo_lectura_default(self):
        from flask import Flask
        from routes.sofia_whatsapp import bp
        app = Flask(__name__)
        app.register_blueprint(bp)
        with patch.dict(os.environ, {"CRON_SECRET": "secreto-prueba", "CRON_SECRET_EN_URL": "on"}, clear=True), \
             patch("services.sofia_whatsapp_produccion.procesar_whatsapp",
                   return_value={"estado": "desactivado"}) as f:
            c = app.test_client()
            self.assertEqual(c.post("/cron/sofia/whatsapp?secret=secreto-prueba").status_code, 401)
            f.assert_not_called()
            hdr = {"X-Cron-Secret": "secreto-prueba"}
            self.assertEqual(c.post("/cron/sofia/whatsapp", headers=hdr).status_code, 200)
            f.assert_called_with(autorizar=True, permitir_alta=False)
            hdr["X-Sofia-Whatsapp-Operation"] = "create"
            self.assertEqual(c.post("/cron/sofia/whatsapp", headers=hdr).status_code, 200)
            f.assert_called_with(autorizar=True, permitir_alta=True)

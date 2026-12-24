"""Pruebas de numeración independientes; ningún transporte real."""
import os
import unittest
from unittest.mock import Mock, patch

from services import sofia_whatsapp_numeracion as n
from services.sofia import numeracion_nombres as telefono
from services.sofia_whatsapp_produccion import _verificar


def resp(status, body=None):
    r = Mock(status_code=status)
    r.json.return_value = body or {}
    return r


def meta(campo, dato="integer", unique=True):
    return resp(200, {"fields": [{"api_name": campo, "data_type": dato,
                                 "unique": {"casesensitive": False} if unique else None,
                                 "operation_type": {"api_create": True}}]})


def page(*rows, more=False):
    return resp(200, {"data": list(rows), "info": {"more_records": more}})


def conn(*rs):
    return {"http_get": Mock(side_effect=rs)}


class TestNumeracion(unittest.TestCase):
    def setUp(self):
        self.p = patch.dict(os.environ, {}, clear=True)
        self.p.start()
        self.addCleanup(self.p.stop)
        n._reservados.clear()
        self.addCleanup(n._reservados.clear)

    def test_cuatro_series_independientes(self):
        for tipo, inicio, titulo, etiqueta in [
            ("cotizacion", 5000, "Deal_Name", "Cotización WhatsApp"),
            ("postventa", 6000, "Subject", "Postventa WhatsApp"),
            ("consulta", 7000, "Subject", "Consulta general WhatsApp"),
            ("cotizacion_incompleta", 8000, "Subject", "Cotización incompleta WhatsApp"),
        ]:
            with self.subTest(tipo=tipo):
                campo = "Deal_Name" if titulo == "Deal_Name" else "N_mero_de_Caso_Sof_a"
                r = n.siguiente(tipo, conn(meta(campo, "text" if titulo == "Deal_Name" else "integer"),
                                           resp(204), resp(204), resp(204)), "fake", {})
                self.assertEqual(r[titulo], f"{inicio} - {etiqueta}")
                self.assertEqual(n.numero_visible(tipo, r[titulo]), inicio)
                self.assertIsNone(telefono.numero_visible(tipo, r[titulo]))

    def test_campo_deal_personalizado(self):
        os.environ["SOFIA_WHATSAPP_DEAL_REFERENCE_FIELD"] = "Numero_WhatsApp"
        r = n.siguiente("cotizacion", conn(meta("Numero_WhatsApp", "text"),
                                           resp(204), resp(204), resp(204)), "fake", {})
        self.assertEqual(r, {"Deal_Name": "5000 - Cotización WhatsApp", "Numero_WhatsApp": "5000"})

    def test_sin_unicidad_no_reserva(self):
        c = conn(meta("Deal_Name", "text", unique=False))
        self.assertIsNone(n.siguiente("cotizacion", c, "fake", {}))
        self.assertEqual(c["http_get"].call_count, 1)
        self.assertFalse(n._reservados)

    def test_no_sobrescribe_clave_tecnica(self):
        os.environ["SOFIA_WHATSAPP_DEAL_REFERENCE_FIELD"] = "Retell_Call_ID"
        c = conn()
        self.assertIsNone(n.siguiente("cotizacion", c, "fake", {"Retell_Call_ID": "wa_x"}))
        c["http_get"].assert_not_called()

    def test_paginacion_y_recientes(self):
        campo = "N_mero_de_Caso_Sof_a"
        c = conn(meta(campo), page({"id": "1", "Subject": "7001 - Consulta general WhatsApp", campo: 7001}, more=True),
                 page({"id": "2", "Subject": "7005 - Consulta general WhatsApp", campo: 7005}),
                 page({"id": "3", "Subject": "Titulo editado", campo: 7008}), resp(204))
        self.assertEqual(n.siguiente("consulta", c, "fake", {})[campo], 7009)

    def test_reserva_en_memoria(self):
        def c():
            return conn(meta("Deal_Name", "text"), resp(204), resp(204), resp(204))
        self.assertEqual(n.siguiente("cotizacion", c(), "fake", {})["Deal_Name"][:4], "5000")
        self.assertEqual(n.siguiente("cotizacion", c(), "fake", {})["Deal_Name"][:4], "5001")

    def test_referencia_persistida_titulo_editado(self):
        campo = "N_mero_de_Caso_Sof_a"
        c = conn(meta(campo), resp(204), resp(204),
                 page({"id": "1", "Subject": "Editado", campo: 7000}), resp(204))
        self.assertEqual(n.siguiente("consulta", c, "fake", {})[campo], 7001)

    def test_duplicados_y_lectura_incompleta_bloquean(self):
        campo = "N_mero_de_Caso_Sof_a"
        row = {"id": "1", "Subject": "7000 - Consulta general WhatsApp", campo: 7000}
        for rs in [(page(row, dict(row, id="2")),), (page(row, more=True), resp(204)),
                   (resp(204), resp(403)), (page(dict(row, **{campo: 7999, "Subject": "7999 - Consulta general WhatsApp"})), resp(204))]:
            self.assertIsNone(n.siguiente("consulta", conn(meta(campo), *rs), "fake", {}))

    def test_recuperacion_no_renumera_y_verifica_referencia(self):
        campo = "N_mero_de_Caso_Sof_a"
        item = {"modulo": "Cases", "tipo": "consulta", "clave_solicitud": "wa_x",
                "prueba": True, "campos": {"Subject": "titulo original"}}
        fila = {"ID_de_llamada_Retell": "wa_x", "Registro_de_prueba_Sof_a": True,
                "Case_Origin": "WhatsApp", "Subject": "7000 - Consulta general WhatsApp", campo: 7000}
        os.environ["SOFIA_WHATSAPP_NUMBERING_ENABLED"] = "true"
        self.assertTrue(_verificar(fila, item, conn=conn(meta(campo)), token="fake"))
        self.assertFalse(_verificar(dict(fila, **{campo: 7001}), item, conn=conn(meta(campo)), token="fake"))
        self.assertFalse(n._reservados)

    def test_serie_telefonica_conservada(self):
        self.assertEqual(telefono.numero_visible("cotizacion", "1000 - Cotización telefónica"), 1000)
        self.assertEqual(telefono.numero_visible("postventa", "2000 - Postventa telefónica"), 2000)

    def test_alta_numerada_correo_y_recuperacion(self):
        from test_sofia_whatsapp_produccion import ENV, FakeCRM, chat
        from services.sofia_whatsapp_produccion import procesar_whatsapp, _INTENTOS
        crm = FakeCRM()
        original = crm._get
        campo = "N_mero_de_Caso_Sof_a"

        def read(url, **kw):
            if url.endswith("/settings/fields"):
                return meta(campo)
            if url.endswith("/Cases"):
                return resp(204)
            return original(url, **kw)

        crm.get.side_effect = read
        client = Mock()
        client.get_chat.return_value = chat()
        _INTENTOS.clear()
        self.addCleanup(_INTENTOS.clear)
        with patch.dict(os.environ, dict(ENV, SOFIA_WHATSAPP_NUMBERING_ENABLED="true"), clear=True), \
             patch("services.sofia_whatsapp_produccion._preflight", return_value=True):
            primera = procesar_whatsapp(autorizar=True, permitir_alta=True, cliente=client,
                                         conexion=crm.conn(), http_post=crm.post)
            self.assertEqual(primera["resultados"][0]["estado"], "creado")
            payload = crm.post.call_args_list[0].kwargs["json"]["data"][0]
            self.assertEqual(payload["Subject"], "7000 - Consulta general WhatsApp")
            self.assertEqual(payload[campo], 7000)
            self.assertIn("7000 - Consulta general WhatsApp", crm.post.call_args_list[1].kwargs["json"]["data"][0]["subject"])
            _INTENTOS.clear()
            n._reservados.clear()
            segunda = procesar_whatsapp(autorizar=True, permitir_alta=True, cliente=client,
                                         conexion=crm.conn(), http_post=crm.post)
            self.assertEqual(segunda["resultados"][0]["estado"], "ya_registrado")
            self.assertEqual(crm.post.call_count, 2)

    def test_alta_bloqueada_si_referencia_no_unica(self):
        from test_sofia_whatsapp_produccion import ENV, FakeCRM, chat
        from services.sofia_whatsapp_produccion import procesar_whatsapp, _INTENTOS
        crm = FakeCRM()
        original = crm._get
        crm.get.side_effect = lambda url, **kw: (
            meta("N_mero_de_Caso_Sof_a", unique=False) if url.endswith("/settings/fields")
            else original(url, **kw))
        client = Mock()
        client.get_chat.return_value = chat()
        _INTENTOS.clear()
        self.addCleanup(_INTENTOS.clear)
        with patch.dict(os.environ, dict(ENV, SOFIA_WHATSAPP_NUMBERING_ENABLED="true"), clear=True):
            r = procesar_whatsapp(autorizar=True, permitir_alta=True, cliente=client,
                                   conexion=crm.conn(), http_post=crm.post)
        self.assertEqual(r["resultados"][0]["motivo"], "numeracion_whatsapp_no_disponible")
        crm.post.assert_not_called()

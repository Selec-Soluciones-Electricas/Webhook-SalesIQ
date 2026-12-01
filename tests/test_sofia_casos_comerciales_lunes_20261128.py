"""Casos comerciales de Sofía: pruebas aisladas sin red ni escrituras reales."""
import os
import unittest
from unittest.mock import Mock, patch

from services.sofia.casos_comerciales import (
    configuracion_casos_comerciales, diagnosticar_campos_casos_comerciales,
    _buscar_caso_unico, registrar_caso_comercial,
)
from services.sofia.cron_casos_comerciales import procesar_cron_casos_comerciales
from services.sofia.notificaciones_casos_comerciales import notificar_caso_comercial_creado
from services.sofia.encuesta_llamada import extraer_encuesta_llamada, descripcion_encuesta
from services.retell_postventas import clasificar_postventa_sofia
from services.retell_consultas import clasificar_consulta_sofia

INICIO = 1795802721628
FECHA = 1795803059681
ENV = {
    "SOFIA_PROD_REAL_CASES_ENABLED": "true",
    "SOFIA_PROD_REAL_CASES_WRITES_ENABLED": "true",
    "SOFIA_PROD_REAL_CASES_CRON_ENABLED": "true",
    "SOFIA_PROD_REAL_CASES_TEST_ONLY": "true",
    "SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID": "call_prueba_lunes",
    "SOFIA_PROD_REAL_CASES_START_MS": str(INICIO),
    "SOFIA_PROD_REAL_CASES_MAX_PER_RUN": "1",
    "SOFIA_RETELL_CALL_URL_TEMPLATE": "https://app.retellai.com/calls/{call_id}",
}
CLASIFICACION = {
    "estado": "candidata_caso", "tipo": "postventa", "tipo_solicitud": "postventa",
    "call_id": "call_prueba_lunes", "start_timestamp": FECHA,
    "contacto": {"telefono_cliente": "+56912345678", "nombre_cliente": "Cliente de Prueba"},
    "resumen": "Cliente reporta falla", "faltantes": ["numero_factura_o_oc"],
    "finalizacion_anticipada": True,
    "encuesta": {"estado": "sin_respuesta"},
}


def respuesta(codigo, cuerpo=None):
    r = Mock(status_code=codigo)
    r.json.return_value = cuerpo if cuerpo is not None else {}
    return r


def conexion(respuestas):
    return {"base": "https://www.zohoapis.com", "obtener_token": lambda: "ficticio",
            "http_get": Mock(side_effect=respuestas)}


def metadatos(unico=True):
    campos = []
    for n in ("Subject", "Status", "Case_Origin", "Description", "ID_de_llamada_Retell", "Owner"):
        campos.append({"api_name": n, "operation_type": {"api_create": True},
                       "unique": (unico and n == "ID_de_llamada_Retell")})
    return respuesta(200, {"fields": campos})


class CasosComercialesSeguro(unittest.TestCase):
    def test_apagado_por_defecto(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configuracion_casos_comerciales()["estado"], "desactivado")

    def test_solo_casos_piloto_aprobados(self):
        with patch.dict(os.environ, ENV, clear=True):
            self.assertEqual(configuracion_casos_comerciales()["estado"], "autorizado")

    def test_caso_prueba_no_puede_crearse_sin_call_id_esperado(self):
        with patch.dict(os.environ, {**ENV, "SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID": ""}, clear=True):
            self.assertEqual(configuracion_casos_comerciales()["motivo"], "prueba_requiere_call_id")

    def test_modo_real_necesita_aprobacion_global(self):
        with patch.dict(os.environ, {**ENV, "SOFIA_PROD_REAL_CASES_TEST_ONLY": "false",
                                          "SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID": ""}, clear=True):
            self.assertEqual(configuracion_casos_comerciales()["motivo"], "sin_aprobacion_produccion")

    def test_piloto_antiguo_es_incompatible(self):
        with patch.dict(os.environ, {**ENV, "SOFIA_PROD_CRON_AUTO_ENABLED": "true"}, clear=True):
            self.assertEqual(configuracion_casos_comerciales()["motivo"], "piloto_incompatible")

    def test_metadatos_sin_unicidad_bloquean(self):
        c = conexion([metadatos(False)])
        self.assertEqual(diagnosticar_campos_casos_comerciales(conexion=c)["sin_unicidad"],
                         ["ID_de_llamada_Retell"])

    def test_metadatos_unicos_listos(self):
        c = conexion([metadatos(True)])
        self.assertEqual(diagnosticar_campos_casos_comerciales(conexion=c)["estado"], "listo")

    def test_busqueda_204_ausencia(self):
        c = conexion([respuesta(204)])
        self.assertEqual(_buscar_caso_unico(c, "ficticio", "call_prueba_lunes")["estado"], "no_encontrado")

    def test_busqueda_exacta_encuentra_unico(self):
        c = conexion([respuesta(200, {"data": [
            {"id": "100", "ID_de_llamada_Retell": "call_prueba_lunes"},
        ], "info": {"more_records": False}})])
        self.assertEqual(_buscar_caso_unico(c, "ficticio", "call_prueba_lunes"),
                         {"estado": "ya_registrado", "case_id": "100"})

    def test_busqueda_200_parcial_no_es_ausencia(self):
        c = conexion([respuesta(200, {"data": [{"id": "100", "ID_de_llamada_Retell": "call_otro"}], "info": {"more_records": False}})])
        self.assertEqual(_buscar_caso_unico(c, "ficticio", "call_prueba_lunes")["estado"], "bloqueado")

    def test_no_escribe_duplicado_ni_notifica(self):
        c = conexion([respuesta(200, {"data": [{"id": "100", "ID_de_llamada_Retell": "call_prueba_lunes"}], "info": {"more_records": False}})])
        post = Mock()
        with patch.dict(os.environ, ENV, clear=True):
            r = registrar_caso_comercial(CLASIFICACION, autorizar=True, conexion=c, http_post=post,
                                        diagnosticar=lambda: {"estado": "listo"})
        self.assertEqual(r["estado"], "ya_registrado")
        post.assert_not_called()

    def test_crea_caso_con_verificacion_y_marca_de_prueba(self):
        c = conexion([
            respuesta(204),
            respuesta(200, {"data": [{"id": "100", "ID_de_llamada_Retell": "call_prueba_lunes",
                                     "Owner": {"id": "4358923000005305004"},
                                     "Subject": "SOFIA_POSTVENTA_" + __import__('hashlib').sha256(b'call_prueba_lunes').hexdigest()[:24].upper()}]}),
        ])
        post = Mock(return_value=respuesta(201, {"data": [{"code": "SUCCESS", "status": "success", "details": {"id": "100"}}]}))
        with patch.dict(os.environ, ENV, clear=True):
            r = registrar_caso_comercial(CLASIFICACION, autorizar=True, conexion=c, http_post=post,
                                        diagnosticar=lambda: {"estado": "listo"})
        self.assertEqual(r, {"estado": "creado", "case_id": "100", "prueba": True})
        data = post.call_args.kwargs["json"]["data"][0]
        self.assertEqual(data["Owner"]["id"], "4358923000005305004")
        self.assertIn("https://app.retellai.com/calls/call_prueba_lunes", data["Description"])
        self.assertTrue(data["Registro_de_prueba_Sof_a"])
        self.assertIn("finalizó anticipadamente", data["Description"])
        self.assertIn("Campos pendientes", data["Description"])
        self.assertIn("Encuesta de atención", data["Description"])

    def test_no_escribe_si_falta_contacto(self):
        post = Mock()
        with patch.dict(os.environ, ENV, clear=True):
            r = registrar_caso_comercial({**CLASIFICACION, "contacto": {}},
                autorizar=True, http_post=post, diagnosticar=lambda: {"estado": "listo"})
        self.assertEqual(r["estado"], "bloqueado")
        post.assert_not_called()

    def test_cron_solo_llamada_autorizada(self):
        dos = {**CLASIFICACION, "call_id": "call_no_autorizada"}
        escritor = Mock(return_value={"estado": "creado", "case_id": "100", "prueba": True})
        enviar = Mock(return_value={"estado": "enviado"})
        with patch.dict(os.environ, ENV, clear=True):
            out = procesar_cron_casos_comerciales(
                {"estado": "simulacion", "postventas_detectadas": [dos, CLASIFICACION], "consultas_detectadas": []},
                diagnosticar=lambda: {"estado": "listo"}, escribir=escritor, notificar=enviar)
        self.assertEqual(out["recuento"]["creados"], 1)
        self.assertEqual(out["correos"]["enviados"], 1)
        self.assertEqual(escritor.call_count, 1)

    def test_cron_ya_registrado_no_envia(self):
        escritor = Mock(return_value={"estado": "ya_registrado", "case_id": "100"})
        enviar = Mock()
        with patch.dict(os.environ, ENV, clear=True):
            out = procesar_cron_casos_comerciales(
                {"estado": "simulacion", "postventas_detectadas": [CLASIFICACION], "consultas_detectadas": []},
                diagnosticar=lambda: {"estado": "listo"}, escribir=escritor, notificar=enviar)
        self.assertEqual(out["recuento"]["ya_registrados"], 1)
        enviar.assert_not_called()

    def test_cron_exige_metadatos_listos(self):
        escritor = Mock()
        with patch.dict(os.environ, ENV, clear=True):
            out = procesar_cron_casos_comerciales(
                {"estado": "simulacion", "postventas_detectadas": [CLASIFICACION], "consultas_detectadas": []},
                diagnosticar=lambda: {"estado": "bloqueado"}, escribir=escritor)
        self.assertEqual(out["estado"], "bloqueado")
        escritor.assert_not_called()

    def test_encuesta_inferior_a_siete(self):
        encuesta = extraer_encuesta_llamada({"call_analysis": {"custom_analysis_data": {
            "calificacion_atencion": "6", "motivo_nota_baja": "Larga espera"}}})
        self.assertEqual(encuesta["calificacion"], 6)
        self.assertIn("Larga espera", descripcion_encuesta(encuesta))

    def test_encuesta_sin_motivo_no_bloquea_registro(self):
        encuesta = extraer_encuesta_llamada({"call_analysis": {"custom_analysis_data": {
            "calificacion_atencion": 3}}})
        self.assertEqual(encuesta["estado"], "motivo_pendiente")

    def test_postventa_incompleta_con_contacto_se_registra(self):
        llamada = {"agent_id": "agente", "call_id": "call_test", "call_type": "phone_call",
                   "call_status": "ended", "disconnection_reason": "user_hangup",
                   "call_analysis": {"call_summary": "Cliente requiere ayuda", "custom_analysis_data": {
                       "tipo_solicitud": "postventa", "telefono_cliente": "+56999999999"}}}
        r = clasificar_postventa_sofia(llamada, "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertTrue(r["finalizacion_anticipada"])

    def test_consulta_interrumpida_sin_resumen_con_motivo(self):
        llamada = {"agent_id": "agente", "call_id": "call_test", "call_type": "phone_call",
                   "call_status": "ended", "disconnection_reason": "user_hangup",
                   "call_analysis": {"custom_analysis_data": {
                       "tipo_solicitud": "consulta", "motivo_contacto": "Seguimiento de cotización",
                       "email_cliente": "ejemplo@example.com"}}}
        r = clasificar_consulta_sofia(llamada, "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertTrue(r["finalizacion_anticipada"])

    def test_correo_prueba_solo_destinatario_autorizado(self):
        caso = {"id": "100", "Subject": "SOFIA_POSTVENTA_ABC", "Description": "[PRUEBA SOFIA] Call ID: call_prueba_lunes",
                "Registro_de_prueba_Sof_a": True, "ID_de_llamada_Retell": "call_prueba_lunes"}
        c = conexion([respuesta(200, {"data": [caso]})])
        post = Mock(return_value=respuesta(200, {"data": [{"code": "SUCCESS", "status": "success"}]}))
        env = {**ENV,
               "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true",
               "SOFIA_PROD_REAL_CASES_MAIL_TEST_TO": "ederth@selec.cl",
               "SOFIA_PROD_REAL_CASES_MAIL_FROM": "ederth@selec.cl",
               "SOFIA_RETELL_CALL_URL_TEMPLATE": "https://dashboard.retellai.com/org_test/call-history?history={call_id}"}
        with patch.dict(os.environ, env, clear=True):
            out = notificar_caso_comercial_creado({"estado": "creado", "case_id": "100", "prueba": True},
                                                 CLASIFICACION, conexion=c, http_post=post)
        self.assertEqual(out["estado"], "enviado")
        self.assertEqual(post.call_args.kwargs["json"]["data"][0]["to"][0]["email"], "ederth@selec.cl")

    def test_correo_real_postventa_to_y_cc(self):
        caso = {"id": "100", "Subject": "SOFIA_POSTVENTA_ABC",
                "Description": "Call ID: call_prueba_lunes",
                "Registro_de_prueba_Sof_a": False, "ID_de_llamada_Retell": "call_prueba_lunes"}
        c = conexion([respuesta(200, {"data": [caso]})])
        post = Mock(return_value=respuesta(200, {"data": [{"code": "SUCCESS", "status": "success"}]}))
        env = {**ENV,
               "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true",
               "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED": "true",
               "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED": "true",
               "SOFIA_PROD_REAL_CASES_MAIL_FROM": "sender@example.com",
               "SOFIA_MAIL_DEIVYS": "deivys@example.com",
               "SOFIA_MAIL_ELIAN": "elian@example.com",
               "SOFIA_MAIL_CAROLINA": "carolina@example.com",
               "SOFIA_MAIL_LUIS": "luis@example.com"}
        with patch.dict(os.environ, env, clear=True):
            out = notificar_caso_comercial_creado({"estado": "creado", "case_id": "100", "prueba": False},
                                                 CLASIFICACION, conexion=c, http_post=post)
        self.assertEqual(out["estado"], "enviado")
        mail = post.call_args.kwargs["json"]["data"][0]
        self.assertEqual([x["email"] for x in mail["to"]], ["deivys@example.com"])
        self.assertEqual([x["email"] for x in mail["cc"]],
                         ["ederth@selec.cl", "elian@example.com", "carolina@example.com", "luis@example.com"])

    def test_correo_no_reenvia_ya_registrado(self):
        post = Mock()
        with patch.dict(os.environ, {**ENV, "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true"}, clear=True):
            out = notificar_caso_comercial_creado({"estado": "ya_registrado"}, CLASIFICACION, http_post=post)
        self.assertEqual(out["estado"], "bloqueado")
        post.assert_not_called()

    def test_correo_destinatarios_reales_bloqueados_por_defecto(self):
        post = Mock()
        with patch.dict(os.environ, {**ENV, "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true",
                                          "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED": "true"}, clear=True):
            out = notificar_caso_comercial_creado({"estado": "creado", "case_id": "100", "prueba": True},
                                                 CLASIFICACION, http_post=post)
        self.assertEqual(out["estado"], "bloqueado")
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Regresiones de llamadas cortadas: no hay red, escrituras ni correos."""

import unittest

from services.retell_consultas import clasificar_consulta_sofia
from services.retell_postventas import clasificar_postventa_sofia
from services.retell_casos import preparar_borrador_caso_consulta


def llamada(tipo, *, contacto=None, motivo=None, resumen=None,
            problema=None, corte="user_hangup"):
    datos = {"tipo_solicitud": tipo}
    if contacto:
        datos.update(contacto)
    if motivo:
        datos["motivo_contacto"] = motivo
    if problema:
        datos["descripcion_problema"] = problema
    analisis = {"custom_analysis_data": datos}
    if resumen:
        analisis["call_summary"] = resumen
    return {"agent_id": "agente", "call_id": "call_corte_prueba",
            "call_type": "phone_call", "call_status": "ended",
            "disconnection_reason": corte, "call_analysis": analisis}


class CortesTempranos(unittest.TestCase):
    def test_postventa_cortada_con_telefono_sin_descripcion(self):
        r = clasificar_postventa_sofia(llamada("postventa", contacto={"telefono_cliente": "+56912345678"}), "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertTrue(r["finalizacion_anticipada"])
        self.assertIn("descripcion_problema", r["faltantes"])
        self.assertIn("no alcanzó", r["resumen"])
        self.assertNotIn("problema reportado:", r["resumen"].lower())
        caso = preparar_borrador_caso_consulta(r)["campos_propuestos"]
        self.assertIn("La llamada finalizó anticipadamente", caso["Description"])
        self.assertIn("Campos pendientes", caso["Description"])

    def test_postventa_cortada_con_correo_sin_descripcion(self):
        r = clasificar_postventa_sofia(llamada("postventa", contacto={"email_cliente": "cliente@example.com"}), "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertTrue(r["incompleta"])
        self.assertIn("descripcion_problema", r["faltantes"])

    def test_postventa_sin_contacto_no_crea_caso(self):
        r = clasificar_postventa_sofia(llamada("postventa"), "agente")
        self.assertEqual(r["estado"], "revision")

    def test_postventa_no_cortada_sin_detalle_se_revisa(self):
        r = clasificar_postventa_sofia(llamada("postventa", contacto={"telefono_cliente": "+56912345678"}, corte="agent_hangup"), "agente")
        self.assertEqual(r["estado"], "revision")
        self.assertEqual(r["motivo"], "detalle_postventa_ausente")

    def test_consulta_cortada_sin_motivo_con_telefono(self):
        r = clasificar_consulta_sofia(llamada("consulta", contacto={"telefono_cliente": "+56912345678"}), "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertTrue(r["finalizacion_anticipada"])
        self.assertIn("antes de indicar el motivo", r["resumen"])
        self.assertIn("motivo_contacto", r["faltantes"])
        caso = preparar_borrador_caso_consulta(r)["campos_propuestos"]
        self.assertIn("La llamada finalizó anticipadamente", caso["Description"])
        self.assertIn("Campos pendientes: nombre_cliente, motivo_contacto", caso["Description"])

    def test_consulta_cortada_con_motivo_conserva_texto_cliente(self):
        r = clasificar_consulta_sofia(llamada("consulta", contacto={"email_cliente": "cliente@example.com"}, motivo="Necesito saber de mi OC"), "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertIn("Necesito saber de mi OC", r["resumen"])

    def test_consulta_sin_contacto_no_crea_caso(self):
        r = clasificar_consulta_sofia(llamada("consulta", motivo="Seguimiento"), "agente")
        self.assertEqual(r["estado"], "candidata_caso")
        self.assertIn("Seguimiento", r["resumen"])
        self.assertIsNone(r["contacto"]["telefono_cliente"])

    def test_consulta_no_cortada_sin_resumen_se_revisa(self):
        r = clasificar_consulta_sofia(llamada("consulta", contacto={"email_cliente": "cliente@example.com"}, corte="agent_hangup"), "agente")
        self.assertEqual(r["estado"], "revision")
        self.assertEqual(r["motivo"], "resumen_ausente")

    def test_otro_agente_no_entra_en_nuestros_casos(self):
        c = llamada("consulta", contacto={"telefono_cliente": "+56912345678"})
        p = llamada("postventa", contacto={"telefono_cliente": "+56912345678"})
        c["agent_id"] = p["agent_id"] = "agente_ajeno"
        self.assertEqual(clasificar_consulta_sofia(c, "agente")["estado"], "ignorar")
        self.assertEqual(clasificar_postventa_sofia(p, "agente")["estado"], "ignorar")


if __name__ == "__main__":
    unittest.main()

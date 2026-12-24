import unittest
from copy import deepcopy
from services.sofia_whatsapp_crm import preparar_borradores_crm
from services.sofia.cotizaciones_sandbox import preparar_registros_cotizacion_sandbox
from services.sofia_whatsapp_analysis import AGENTE


def chat(**extra):
    datos = {
        "solicita_cotizacion": True, "solicita_postventa": False,
        "solicita_consulta": False, "empresa": "Empresa de prueba",
        "rut_cliente": "76-102-711-5", "nombre_cliente": "Ana Ejemplo",
        "email_cliente": "ana@example.com", "telefono_cliente": "+56912345678",
        "direccion_entrega": "Santiago",
        "productos_solicitados": "Producto 1 | Descripcion: Contactor | Marca: Schneider | Cantidad: 2",
    }
    datos.update(extra)
    return {
        "agent_id": AGENTE, "chat_id": "chat_ejemplo",
        "chat_status": "ended", "start_timestamp": 1798000000000,
        "metadata": {"source": "salesiq", "channel": "whatsapp",
                     "salesiq_conversation_id": "SOFIA_TEST_317", "test": True},
        "chat_analysis": {"custom_analysis_data": datos, "chat_summary": "Prueba"},
    }


class TestCRMWhatsApp(unittest.TestCase):
    def test_negocio(self):
        r = preparar_borradores_crm(chat())
        s = r["registros"][0]
        d = s["campos"]["negocio"]
        self.assertEqual(r["escrituras"], 0)
        self.assertEqual(s["responsable"], "PATRICIO")
        self.assertEqual(d["Type"], "Whatsapp")
        self.assertEqual(d["Lead_Source"], "Chat Whatsapp")
        self.assertEqual(d["Retell_Call_ID"], s["clave_solicitud"])
        self.assertTrue(d["Registro_de_prueba_Sof_a"])
        self.assertIn("Chat ID: chat_ejemplo", d["Description"])
        self.assertNotIn("Call ID:", d["Description"])
        self.assertEqual(s["campos"]["cuenta"]["Billing_Code"], "76102711-5")

    def test_casos(self):
        r = preparar_borradores_crm(chat(
            solicita_postventa=True, solicita_consulta=True,
            descripcion_problema="Equipo defectuoso", motivo_contacto="Horario",
            productos_solicitados="",
        ))
        s = r["registros"]
        self.assertEqual([x["responsable"] for x in s], ["PATRICIO", "DEIVYS", "LUIS"])
        self.assertEqual(len({x["clave_solicitud"] for x in s}), 3)
        for item in s:
            self.assertEqual(item["modulo"], "Cases")
            self.assertEqual(item["campos"]["Case_Origin"], "WhatsApp")
            self.assertTrue(item["campos"]["Registro_de_prueba_Sof_a"])
            self.assertEqual(item["campos"]["ID_de_llamada_Retell"], item["clave_solicitud"])

    def test_clave_estable(self):
        c = chat()
        original = deepcopy(c)
        self.assertEqual(preparar_borradores_crm(c), preparar_borradores_crm(c))
        self.assertEqual(c, original)
        clave = preparar_borradores_crm(c)["registros"][0]["clave_solicitud"]
        incompleta = preparar_borradores_crm(chat(productos_solicitados=""))["registros"][0]
        self.assertEqual(incompleta["clave_solicitud"], clave)

    def test_clave_manipulada(self):
        b = preparar_borradores_crm(chat())["registros"][0]["borrador"]
        b["clave_solicitud"] = "call_falsa"
        self.assertEqual(preparar_registros_cotizacion_sandbox(b)["estado"], "bloqueado")

    def test_no_finalizado(self):
        c = chat()
        c["chat_status"] = "ongoing"
        self.assertEqual(preparar_borradores_crm(c)["registros"], [])

    def test_telefono_conservado(self):
        b = preparar_borradores_crm(chat())["registros"][0]["borrador"]
        b.pop("canal")
        b["call_id"] = "call_prueba"
        d = preparar_registros_cotizacion_sandbox(b)["negocio"]
        self.assertEqual(d["Type"], "Llamada telefónica")
        self.assertEqual(d["Lead_Source"], "Llamada entrante")
        self.assertEqual(d["Retell_Call_ID"], "call_prueba")

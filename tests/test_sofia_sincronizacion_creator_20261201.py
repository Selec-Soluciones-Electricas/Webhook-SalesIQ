"""Pruebas aisladas, sin credenciales ni tráfico real a Zoho."""

import ast
from pathlib import Path
import unittest
from urllib.parse import urlsplit
from copy import deepcopy
from unittest.mock import patch

from services.sofia.sincronizacion_creator_produccion import (
    _buscar_creator, _datos_licitacion, _filas_productos, sincronizar_licitacion_sofia,
)

DEAL_ID = "4358923000104680333"
ACCOUNT_ID = "4358923000104680444"
CONTACT_ID = "4358923000104680555"
CREATOR_ACCOUNT_ID = "4710567000008506001"
CREATOR_LIC_ID = "4710567000008506002"
CALL_ID = "call_sofia_prueba_123"


class R:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return deepcopy(self.body)


class ServicioFalso:
    def __init__(self, *, cliente_existente=False, licitacion_existente=False):
        self.calls = []
        self.account = {
            "id": ACCOUNT_ID, "Account_Name": "Prueba SELEC",
            "Billing_Code": "12345678-5", "Industry": "Por definir",
            "Region1": "Por definir", "Ciudad_I": "Por definir",
            "Website": "www.pordefinir.com", "Phone": "+56911111111",
            "Owner": None,
            "Cliente_Selec": "NO",
        }
        self.deal = {
            "id": DEAL_ID, "Retell_Call_ID": CALL_ID,
            "Account_Name": {"id": ACCOUNT_ID},
            "Contact_Name": {"id": CONTACT_ID},
            "Deal_Name": "Cotizacion telefonica - Prueba SELEC",
            "Lead_Source": "Llamada entrante", "Type": "Llamada telefónica",
            "Stage": "Pendiente por cotizar", "Closing_Date": "2026-12-09",
            "Fecha_hora_1": "2026-12-02T13:00:00+00:00",
            "Description": "Solicitud telefonica", "Asignado_a": {"name": "Patricio Cifuentes"},
            "Owner": {"name": "Luis Hurtado"}, "Probability": 0,
            "Zoho_One_Negocio": None,
        }
        self.clients = ([{"ID": CREATOR_ACCOUNT_ID, "ID_REGISTRO_CLIENTES": ACCOUNT_ID,
                          "Nombre_de_Cuenta": "Prueba SELEC"}] if cliente_existente else [])
        self.lics = ([{"ID": CREATOR_LIC_ID, "ID_Deals_CRM": DEAL_ID,
                       "Listado_de_productos": _filas_productos(BORRADOR["productos"])}]
                     if licitacion_existente else [])
        self.raise_creator_lic = False

    def crm_get(self, url, **kwargs):
        self.calls.append(("crm_get", url, kwargs))
        if url.endswith("/Deals/" + DEAL_ID):
            return R(200, {"data": [self.deal]})
        if url.endswith("/Accounts/" + ACCOUNT_ID):
            return R(200, {"data": [self.account]})
        return R(404, {"code": "INVALID_DATA"})

    def creator_get(self, url, **kwargs):
        self.calls.append(("creator_get", url, kwargs))
        if "/report/" not in url:
            raise ValueError(url)
        report_path = urlsplit(url).path.split("/report/", 1)[1]
        reporte = report_path.split("/", 1)[0]
        filas = self.clients if reporte == "Clientes_Report" else self.lics
        if "/" in report_path:
            ident = report_path.rsplit("/", 1)[1]
            coinciden = [row for row in filas if row.get("ID") == ident]
            if coinciden:
                return R(200, {"code": 3000, "data": coinciden[0]})
            return R(400, {"code": 9290})
        criterio = kwargs.get("params", {}).get("criteria", "")
        campo, buscado = criterio.split(' == "')
        buscado = buscado.rstrip('"')
        coinciden = [r for r in filas if str(r.get(campo) or "") == buscado]
        if not coinciden:
            return R(400, {"code": 9280})
        return R(200, {"code": 3000, "data": coinciden})

    def creator_post(self, url, **kwargs):
        self.calls.append(("creator_post", url, kwargs))
        if url.endswith("/form/Clientes"):
            data = dict(kwargs["json"]["data"])
            data["ID"] = CREATOR_ACCOUNT_ID
            self.clients.append(data)
            return R(200, {"code": 3000, "result": [
                {"code": 3000, "data": {"ID": CREATOR_ACCOUNT_ID}},
            ]})
        if url.endswith("/form/Licitaci_n"):
            if self.raise_creator_lic:
                raise TimeoutError("simulacion de timeout")
            data = dict(kwargs["json"]["data"])
            data["ID"] = CREATOR_LIC_ID
            self.lics.append(data)
            return R(200, {"code": 3000, "result": [
                {"code": 3000, "data": {"ID": CREATOR_LIC_ID}},
            ]})
        raise ValueError(url)

    def crm_put(self, url, **kwargs):
        self.calls.append(("crm_put", url, kwargs))
        self.deal["Zoho_One_Negocio"] = kwargs["json"]["data"][0]["Zoho_One_Negocio"]
        return R(200, {"data": [{"code": "SUCCESS", "status": "success"}]})

    def sync(self, borrador=None):
        if borrador is None:
            borrador = BORRADOR
        return sincronizar_licitacion_sofia(
            deal_id=DEAL_ID, call_id=CALL_ID, borrador=borrador, crm_token="fake_crm",
            conexion={"base": "https://www.zohoapis.com", "http_get": self.crm_get},
            creator_token="fake_creator", creator_get=self.creator_get,
            creator_post=self.creator_post, crm_put=self.crm_put,
        )


BORRADOR = {"productos": [
    {"descripcion": "Motor eléctrico", "marca": "ABB", "numero_parte": "M-2026", "cantidad": 5},
    {"descripcion": "Sensor de presión", "marca": "IFM", "numero_parte": "", "cantidad": 3},
]}


class PruebasCreator(unittest.TestCase):
    def test_dos_productos_cliente_nuevo_y_enlace(self):
        fake = ServicioFalso()
        result = fake.sync()
        self.assertEqual(result["estado"], "sincronizado")
        self.assertEqual(len(fake.clients), 1)
        self.assertEqual(len(fake.lics), 1)
        self.assertEqual(len(fake.lics[0]["Listado_de_productos"]), 2)
        self.assertEqual(fake.lics[0]["Listado_de_productos"][0]["Cantidadsub"], "5")
        for producto in fake.lics[0]["Listado_de_productos"]:
            self.assertNotIn("Cantidad", producto)
        self.assertIn("M-2026", fake.lics[0]["Listado_de_productos"][0]["Descripcion"])
        self.assertIn("recLinkID=" + CREATOR_LIC_ID, fake.deal["Zoho_One_Negocio"])
        self.assertEqual(fake.lics[0]["Asignado_a"], "Patricio Cifuentes")
        self.assertEqual(fake.lics[0]["Licitacion_Trabajada"], "NO")
        self.assertEqual(fake.lics[0]["Listado_de_productos"][0]["Codigo_Producto"],
                         "4710567000001934003")
        self.assertEqual([c[2]["json"]["trigger"] for c in fake.calls if c[0] == "crm_put"], [[]])
        self.assertTrue(all(c[2]["params"].get("max_records") == 200
                            for c in fake.calls if c[0] == "creator_get" and "/report/" in c[1]
                            and not c[1].endswith("/" + CREATOR_ACCOUNT_ID)
                            and not c[1].endswith("/" + CREATOR_LIC_ID)))

    def test_cliente_obligatorio_faltante(self):
        fake = ServicioFalso()
        fake.account.pop("Cliente_Selec")
        resultado = fake.sync()
        self.assertEqual(
            resultado["motivo"],
            "cliente_creator_campos_obligatorios_faltantes",
        )
        self.assertFalse(fake.clients)
        self.assertFalse(fake.lics)

    def test_probabilidad_faltante_usa_valor_confirmado(self):
        fake = ServicioFalso()
        fake.deal["Probability"] = None
        resultado = fake.sync()
        self.assertEqual(resultado["estado"], "sincronizado")
        self.assertEqual(fake.lics[0]["Probabilidad"], 10)

    def test_probabilidad_existente_se_conserva(self):
        fake = ServicioFalso()
        fake.deal["Probability"] = 25
        resultado = fake.sync()
        self.assertEqual(resultado["estado"], "sincronizado")
        self.assertEqual(fake.lics[0]["Probabilidad"], 25)

    def test_probabilidad_invalida_bloquea(self):
        fake = ServicioFalso()
        fake.deal["Probability"] = 101
        resultado = fake.sync()
        self.assertEqual(resultado["motivo"], "licitacion_datos_incompletos")
        self.assertFalse(fake.clients)
        self.assertFalse(fake.lics)

    def test_asignacion_incorrecta_no_crea_registros(self):
        fake = ServicioFalso()
        fake.deal["Asignado_a"] = {"name": "Otro"}
        resultado = fake.sync()
        self.assertEqual(resultado["motivo"], "licitacion_datos_incompletos")
        self.assertFalse(fake.clients)
        self.assertFalse(fake.lics)

    def test_enlace_previo_sin_licitacion_bloquea(self):
        fake = ServicioFalso()
        fake.deal["Zoho_One_Negocio"] = "https://creatorapp.zoho.com/prueba"
        resultado = fake.sync()
        self.assertEqual(
            resultado["motivo"],
            "enlace_crm_sin_licitacion_verificable",
        )
        self.assertFalse(fake.clients)
        self.assertFalse(fake.lics)

    def test_repeticion_no_duplica_y_no_hace_nuevo_put(self):
        fake = ServicioFalso()
        self.assertEqual(fake.sync()["estado"], "sincronizado")
        n_post = len([c for c in fake.calls if c[0] == "creator_post"])
        self.assertEqual(fake.sync()["estado"], "sincronizado")
        self.assertEqual(len([c for c in fake.calls if c[0] == "creator_post"]), n_post)
        self.assertEqual(len(fake.lics), 1)
        self.assertEqual(len([c for c in fake.calls if c[0] == "crm_put"]), 1)

    def test_cliente_existente_no_recrear(self):
        fake = ServicioFalso(cliente_existente=True)
        self.assertEqual(fake.sync()["estado"], "sincronizado")
        forms = [c[1] for c in fake.calls if c[0] == "creator_post"]
        self.assertEqual(forms, ["https://www.zohoapis.com/creator/v2.1/data/selecspa/selec/form/Licitaci_n"])

    def test_licitacion_existente_no_recrear(self):
        fake = ServicioFalso(licitacion_existente=True)
        self.assertEqual(fake.sync()["estado"], "sincronizado")
        self.assertEqual([c for c in fake.calls if c[0] == "creator_post"], [])

    def test_producto_count_distinto_bloquea_sin_modificar(self):
        fake = ServicioFalso(licitacion_existente=True)
        fake.lics[0]["Listado_de_productos"] = [{}]
        self.assertEqual(fake.sync()["motivo"], "productos_creator_no_verificables")
        self.assertEqual([c for c in fake.calls if c[0] == "crm_put"], [])

    def test_deal_incorrecto_no_escribe(self):
        fake = ServicioFalso()
        fake.deal["Retell_Call_ID"] = "call_otra"
        self.assertEqual(fake.sync()["motivo"], "deal_crm_no_verificable")
        self.assertEqual([c for c in fake.calls if c[0] in ("creator_post", "crm_put")], [])

    def test_licitacion_duplicada_bloquea(self):
        fake = ServicioFalso(licitacion_existente=True)
        fake.lics.append({"ID": "4710567000008506023", "ID_Deals_CRM": DEAL_ID})
        self.assertEqual(fake.sync()["motivo"], "duplicados_creator")
        self.assertEqual([c for c in fake.calls if c[0] == "creator_post"], [])

    def test_cliente_nombre_coincidente_sin_id_bloquea(self):
        fake = ServicioFalso()
        fake.clients = [{"ID": CREATOR_ACCOUNT_ID, "Nombre_de_Cuenta": "Prueba SELEC"}]
        self.assertEqual(fake.sync()["motivo"], "cliente_creator_mismo_nombre_revisar")
        self.assertEqual([c for c in fake.calls if c[0] == "creator_post"], [])

    def test_timeout_creator_no_reintenta_post_licitacion(self):
        fake = ServicioFalso()
        fake.raise_creator_lic = True
        self.assertEqual(fake.sync()["estado"], "resultado_incierto")
        self.assertEqual(len([c for c in fake.calls if c[0] == "creator_post" and
                              c[1].endswith("/Licitaci_n")]), 1)
        self.assertEqual([c for c in fake.calls if c[0] == "crm_put"], [])

    def test_codigo_inconcluso_no_es_ausencia(self):
        def get(*args, **kwargs):
            return R(200, {"code": 3090})
        res = _buscar_creator(get, "fake_creator", "Clientes_Report", "ID_REGISTRO_CLIENTES", ACCOUNT_ID)
        self.assertEqual(res["estado"], "bloqueado")

    def test_fecha_chile_y_datos(self):
        fake = ServicioFalso()
        datos = _datos_licitacion(fake.deal, BORRADOR, ACCOUNT_ID, CONTACT_ID, CREATOR_ACCOUNT_ID)
        self.assertEqual(datos["fecha_limite_oferta"], "02-Dec-2026 10:00:00")
        self.assertEqual(datos["Fecha_Limite_Oferta_Fecha1"], "02-Dec-2026")
        self.assertEqual(datos["CRM_Negocios"], DEAL_ID)

    def test_enlace_ya_existente_mismo_id_se_acepta(self):
        fake = ServicioFalso(licitacion_existente=True)
        fake.deal["Zoho_One_Negocio"] = (
            "https://creatorapp.zoho.com/selecspa/selec#Form:Licitaci_n?recLinkID="
            + CREATOR_LIC_ID + "&viewLinkName=OtroReporte"
        )
        self.assertEqual(fake.sync()["estado"], "sincronizado")
        self.assertEqual([c for c in fake.calls if c[0] == "crm_put"], [])

    def test_writer_creator_desactivado_no_modifica_resultado(self):
        archivo = Path(__file__).resolve().parents[1] / "services/sofia/registro_negocios_comerciales.py"
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        nodo = next(n for n in arbol.body if isinstance(n, ast.FunctionDef)
                    and n.name == "_con_creator")
        contexto = {"_encendido": lambda _variable: False}
        exec(compile(ast.Module(body=[nodo], type_ignores=[]), str(archivo), "exec"), contexto)
        base = {"estado": "creado", "deal_id": DEAL_ID}
        resultado = contexto["_con_creator"](base, BORRADOR, CALL_ID, "fake", {})
        self.assertIs(resultado, base)

    def test_writer_creator_activado_adjunta_estado_sin_cambiar_creacion(self):
        archivo = Path(__file__).resolve().parents[1] / "services/sofia/registro_negocios_comerciales.py"
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        nodo = next(n for n in arbol.body if isinstance(n, ast.FunctionDef)
                    and n.name == "_con_creator")
        from types import SimpleNamespace

        contexto = {
            "_encendido": lambda _variable: True,
            "os": SimpleNamespace(getenv=lambda _variable: None),
        }
        exec(compile(ast.Module(body=[nodo], type_ignores=[]), str(archivo), "exec"), contexto)
        with patch("services.sofia.sincronizacion_creator_produccion.sincronizar_licitacion_sofia",
                   return_value={"estado": "sincronizado", "creator_id": CREATOR_LIC_ID}):
            resultado = contexto["_con_creator"](
                {"estado": "creado", "deal_id": DEAL_ID}, BORRADOR, CALL_ID, "fake", {}
            )
        self.assertEqual(resultado["estado"], "creado")
        self.assertEqual(resultado["creator_estado"], "sincronizado")
        self.assertEqual(resultado["creator_id"], CREATOR_LIC_ID)

    def test_enlace_otro_id_bloquea(self):
        fake = ServicioFalso(licitacion_existente=True)
        fake.deal["Zoho_One_Negocio"] = "https://creatorapp.zoho.com/x?recLinkID=4710567000008506999"
        self.assertEqual(fake.sync()["motivo"], "enlace_crm_diferente")
        self.assertEqual([c for c in fake.calls if c[0] == "crm_put"], [])


if __name__ == "__main__":
    unittest.main()

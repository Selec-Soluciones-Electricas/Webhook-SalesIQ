"""Pruebas de numeración, completamente offline."""
import os
from unittest.mock import Mock, patch

import pytest

from services.sofia import numeracion_nombres as n
from services.sofia.casos_comerciales import registrar_caso_comercial
from services.sofia.registro_negocios_comerciales import registrar_negocio_comercial
from services.sofia.notificaciones_casos_comerciales import notificar_caso_comercial_creado
from services.sofia.notificaciones_negocios_comerciales import notificar_negocio_comercial_creado
from test_sofia_casos_comerciales_lunes_20261128 import ENV as ENV_CASE, CLASIFICACION
from test_sofia_registro_negocios_comerciales_20261127 import ENV as ENV_DEAL, llamada
from test_sofia_correos_negocios_20261127 import ENV_MAIL, CALL_ID, DEAL_ID

FLAG = {"SOFIA_PROD_NUMERACION_NOMBRES_ENABLED": "true"}


def resp(status=204, body=None):
    r = Mock(status_code=status)
    r.json.return_value = body
    return r


def pagina(campo, nombres, more=False):
    return resp(200, {"data": [{"id": str(i), campo: nombre} for i, nombre in nombres],
                      "info": {"more_records": more}})


def conexion(*respuestas):
    return {"base": "https://www.zohoapis.com", "obtener_token": lambda: "falso",
            "http_get": Mock(side_effect=respuestas)}


@pytest.fixture(autouse=True)
def limpiar():
    with patch.dict(n._reservados, {}, clear=True):
        yield


@pytest.mark.parametrize("tipo,inicio,etiqueta", [
    ("cotizacion", 1000, "Cotización telefónica"),
    ("postventa", 2000, "Postventa telefónica"),
    ("consulta", 3000, "Consulta general"),
    ("cotizacion_incompleta", 4000, "Llamada incompleta"),
])
def test_primera_referencia(tipo, inicio, etiqueta):
    c = conexion(resp(), resp())
    assert n.nombre_siguiente(tipo, c, "falso") == f"{inicio} - {etiqueta}"
    assert n.numero_visible(tipo, f"{inicio} - {etiqueta}") == inicio
    assert c["http_get"].call_count == 2


def test_reinicio_y_paginacion_mas_lectura_reciente():
    c = conexion(pagina("Subject", [(1, "2000 - Postventa telefónica")], True),
                 pagina("Subject", [(2, "2008 - Postventa telefónica")]),
                 pagina("Subject", [(3, "2010 - Postventa telefónica"), (4, "3000 - Consulta general")]))
    assert n.nombre_siguiente("postventa", c, "falso") == "2011 - Postventa telefónica"
    assert c["http_get"].call_args_list[1].kwargs["params"]["page"] == 2


def test_reserva_ante_retraso_de_indexacion():
    assert n.nombre_siguiente("consulta", conexion(resp(), resp()), "falso").startswith("3000")
    assert n.nombre_siguiente("consulta", conexion(resp(), resp()), "falso").startswith("3001")


@pytest.mark.parametrize("respuestas", [
    [resp(403)],
    [pagina("Subject", [(1, "2000 - Postventa telefónica")], True), resp()],
    [resp(), resp(500)],
    [pagina("Subject", [(1, "2000 - Postventa telefónica"), (2, "2000 - Postventa telefónica")])],
    [pagina("Subject", [(1, "2999 - Postventa telefónica")]), resp()],
])
def test_falla_lectura_duplicado_o_serie_agotada(respuestas):
    assert n.nombre_siguiente("postventa", conexion(*respuestas), "falso") is None


def test_alta_caso_con_nombre_y_call_id_intacto():
    c = conexion(resp(), resp(), resp(), resp(200, {"data": [{
        "id": "100", "ID_de_llamada_Retell": CLASIFICACION["call_id"],
        "Subject": "2000 - Postventa telefónica", "Owner": {"id": "4358923000005305004"}}]}))
    post = Mock(return_value=resp(201, {"data": [{"code": "SUCCESS", "status": "success", "details": {"id": "100"}}]}))
    with patch.dict(os.environ, {**ENV_CASE, **FLAG}, clear=True):
        result = registrar_caso_comercial(CLASIFICACION, autorizar=True, conexion=c,
                                          http_post=post, diagnosticar=lambda: {"estado": "listo"})
    assert result["estado"] == "creado"
    data = post.call_args.kwargs["json"]["data"][0]
    assert data["Subject"] == "2000 - Postventa telefónica"
    assert data["ID_de_llamada_Retell"] == CLASIFICACION["call_id"]


def test_alta_deal_con_nombre_y_call_id_intacto():
    c = conexion(resp(), resp(), resp(), resp())
    post = Mock(return_value=resp(201, {"data": [{"code": "SUCCESS", "status": "success", "details": {"id": "300"}}]}))
    with patch.dict(os.environ, {**ENV_DEAL, **FLAG}, clear=True), patch(
            "services.sofia.registro_negocios_comerciales.resolver_clientes_cotizacion_comercial",
            return_value={"estado": "resueltos", "account_id": "100", "contact_id": "200"}):
        result = registrar_negocio_comercial(llamada(), autorizar=True, conexion=c, http_post=post)
    assert result["estado"] == "creado"
    data = post.call_args.kwargs["json"]["data"][0]
    assert data["Deal_Name"] == "1000 - Cotización telefónica"
    assert data["Retell_Call_ID"] == llamada()["call_id"]


def test_caso_no_escribe_si_numeracion_inconclusa():
    c = conexion(resp(), resp(403))
    post = Mock()
    with patch.dict(os.environ, {**ENV_CASE, **FLAG}, clear=True):
        result = registrar_caso_comercial(CLASIFICACION, autorizar=True, conexion=c,
                                          http_post=post, diagnosticar=lambda: {"estado": "listo"})
    assert result["motivo"] == "numeracion_no_disponible"
    post.assert_not_called()


def test_correo_caso_usa_numero_visible():
    call_id = CLASIFICACION["call_id"]
    c = conexion(resp(200, {"data": [{"id": "100", "Subject": "2003 - Postventa telefónica",
                  "Description": "[PRUEBA SOFIA] " + call_id, "Registro_de_prueba_Sof_a": True,
                  "ID_de_llamada_Retell": call_id, "Case_Number": "876543"}]}))
    post = Mock(return_value=resp(200, {"data": [{"code": "SUCCESS", "status": "success"}]}))
    env = {**ENV_CASE, **FLAG, "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true",
           "SOFIA_PROD_REAL_CASES_MAIL_TEST_TO": "ederth@selec.cl",
           "SOFIA_PROD_REAL_CASES_MAIL_FROM": "sender@example.com"}
    with patch.dict(os.environ, env, clear=True):
        result = notificar_caso_comercial_creado({"estado": "creado", "case_id": "100", "prueba": True},
                                                  CLASIFICACION, conexion=c, http_post=post)
    assert result["estado"] == "enviado"
    mail = post.call_args.kwargs["json"]["data"][0]
    assert mail["subject"] == "[PRUEBA SOFIA] 2003 - Postventa telefónica"
    assert "2003" in mail["content"] and "876543" not in mail["content"]


def test_correo_deal_usa_nombre_visible():
    c = conexion(resp(200, {"data": [{"id": DEAL_ID, "Retell_Call_ID": CALL_ID,
        "Account_Name": {"id": "100"}, "Contact_Name": {"id": "200"},
        "Deal_Name": "1005 - Cotización telefónica", "Description": "Producto de prueba"}]}))
    post = Mock(return_value=resp(200, {"data": [{"code": "SUCCESS", "status": "success"}]}))
    with patch.dict(os.environ, {**ENV_MAIL, **FLAG}, clear=True):
        result = notificar_negocio_comercial_creado({"estado": "creado", "deal_id": DEAL_ID,
            "account_id": "100", "contact_id": "200"}, {"call_id": CALL_ID}, conexion=c, http_post=post)
    assert result["estado"] == "enviado"
    assert post.call_args.kwargs["json"]["data"][0]["subject"] == "[PRUEBA CORREO SOFIA] 1005 - Cotización telefónica"

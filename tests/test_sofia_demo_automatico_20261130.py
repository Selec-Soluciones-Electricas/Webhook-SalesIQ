
import os
from datetime import datetime, timezone
from unittest.mock import patch

from services.sofia.casos_comerciales import (
    configuracion_casos_comerciales,
)

def entorno():
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    return {
        "SOFIA_PROD_REAL_CASES_ENABLED": "true",
        "SOFIA_PROD_REAL_CASES_WRITES_ENABLED": "true",
        "SOFIA_PROD_REAL_CASES_CRON_ENABLED": "true",
        "SOFIA_PROD_REAL_CASES_TEST_ONLY": "true",
        "SOFIA_PROD_REAL_CASES_DEMO_AUTO_ENABLED": "true",
        "SOFIA_PROD_REAL_CASES_START_MS": str(ahora - 60000),
        "SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS": str(ahora + 1800000),
        "SOFIA_PROD_REAL_CASES_MAX_PER_RUN": "1",
        "SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID": "",
        "SOFIA_PROD_REAL_CASES_ALL_CALLS_APPROVED": "false",
        "SOFIA_PROD_REAL_CASES_MAILS_ENABLED": "true",
        "SOFIA_PROD_REAL_CASES_MAIL_TEST_TO": "ederth@selec.cl",
        "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED": "false",
        "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED": "false",
    }

def evaluar(cambios=None):
    valores = entorno()
    valores.update(cambios or {})
    with patch.dict(os.environ, valores, clear=True):
        return configuracion_casos_comerciales()

def test_demo_automatico_autorizado():
    r = evaluar()
    assert r["estado"] == "autorizado"
    assert r["prueba"] is True
    assert r["permitido"] == ""
    assert r["maximo"] == 1

def test_sin_flag_demo_exige_call_id():
    r = evaluar({"SOFIA_PROD_REAL_CASES_DEMO_AUTO_ENABLED": "false"})
    assert r["estado"] == "bloqueado"
    assert r["motivo"] == "prueba_requiere_call_id"

def test_demo_no_acepta_modo_real():
    r = evaluar({"SOFIA_PROD_REAL_CASES_TEST_ONLY": "false"})
    assert r["estado"] == "bloqueado"

def test_demo_no_acepta_destinatarios_reales():
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED": "true"
    })
    assert r["estado"] == "bloqueado"

def test_demo_no_acepta_mas_de_un_caso():
    r = evaluar({"SOFIA_PROD_REAL_CASES_MAX_PER_RUN": "2"})
    assert r["estado"] == "bloqueado"

def test_demo_no_acepta_otro_destinatario():
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_MAIL_TEST_TO": "otro@example.com"
    })
    assert r["estado"] == "bloqueado"

def test_demo_requiere_vencimiento():
    r = evaluar({"SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS": ""})
    assert r["estado"] == "bloqueado"

def test_demo_no_acepta_ventana_excesiva():
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS":
            str(ahora + 31 * 24 * 60 * 60 * 1000)
    })
    assert r["estado"] == "bloqueado"

def test_demo_no_acepta_call_id_manual():
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_ALLOWED_CALL_ID": "call_prueba_manual"
    })
    assert r["estado"] == "bloqueado"


def test_demo_acepta_ventana_mensual():
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS":
            str(ahora + 29 * 24 * 60 * 60 * 1000)
    })
    assert r["estado"] == "autorizado"


def test_demo_rechaza_ventana_vencida():
    ahora = int(datetime.now(timezone.utc).timestamp() * 1000)
    r = evaluar({
        "SOFIA_PROD_REAL_CASES_DEMO_EXPIRES_MS":
            str(ahora - 1000)
    })
    assert r["estado"] == "bloqueado"

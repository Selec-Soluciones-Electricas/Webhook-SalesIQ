import pytest

from flask import Flask
from unittest.mock import patch, Mock

from routes.sofia_whatsapp import bp


TOKEN = "a" * 40
URL = "/sofia/whatsapp/message"

DATOS = {
    "conversation_id": "123",
    "message_id": "m1",
    "text": "Hola",
}


@pytest.fixture
def cliente(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(bp)

    monkeypatch.setenv("SOFIA_WHATSAPP_ENABLED", "true")
    monkeypatch.setenv("SOFIA_WHATSAPP_TOKEN", TOKEN)
    monkeypatch.setenv("SOFIA_WHATSAPP_PILOT_CONVERSATION_ID", "123")

    return app.test_client()


def enviar(cliente, datos=None, auth=True):
    headers = {"Authorization": "Bearer " + TOKEN} if auth else {}
    return cliente.post(
        URL, json=DATOS if datos is None else datos,
        headers=headers
    )


def test_desactivado(cliente, monkeypatch):
    monkeypatch.setenv("SOFIA_WHATSAPP_ENABLED", "false")
    with patch("routes.sofia_whatsapp.obtener_motor") as motor:
        assert enviar(cliente).status_code == 503
        motor.assert_not_called()


def test_sin_token(cliente):
    assert enviar(cliente, auth=False).status_code == 401


def test_otro_cliente(cliente):
    datos = dict(DATOS, conversation_id="456")
    assert enviar(cliente, datos).status_code == 403


def test_respuesta_correcta(cliente):
    motor = Mock()
    motor.responder.return_value = {"respuesta": "Hola, soy Sofia"}

    with patch("routes.sofia_whatsapp.obtener_motor", return_value=motor):
        r = enviar(cliente)

    assert r.status_code == 200
    assert r.json["replies"] == ["Hola, soy Sofia"]
    motor.responder.assert_called_once_with("123", "m1", "Hola")


def test_mensaje_vacio(cliente):
    assert enviar(cliente, dict(DATOS, text="")).status_code == 400


def test_error_aislado(cliente):
    with patch("routes.sofia_whatsapp.obtener_motor", side_effect=RuntimeError):
        assert enviar(cliente).status_code == 503


def test_piloto_sin_configurar(cliente, monkeypatch):
    monkeypatch.delenv("SOFIA_WHATSAPP_PILOT_CONVERSATION_ID")
    assert enviar(cliente).status_code == 403

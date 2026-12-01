"""OAuth independiente de Sofía: pruebas sin solicitudes reales a Zoho."""

import os
import unittest
from unittest.mock import patch

from services.sofia.sincronizacion_creator_produccion import _token_creator_sofia


class Respuesta:
    def __init__(self, codigo=200, data=None):
        self.status_code = codigo
        self._data = data or {}

    def json(self):
        return self._data


class PruebasOAuthSofia(unittest.TestCase):
    def test_sin_credenciales_no_hay_peticion(self):
        with patch.dict(os.environ, {
            "SOFIA_CREATOR_CLIENT_ID": "",
            "SOFIA_CREATOR_CLIENT_SECRET": "",
            "SOFIA_CREATOR_REFRESH_TOKEN": "",
        }):
            self.assertIsNone(_token_creator_sofia(lambda *a, **k: self.fail("No debe llamar")))

    def test_refresh_correcto_usa_variables_exclusivas(self):
        llamadas = []

        def post(url, **kw):
            llamadas.append((url, kw))
            return Respuesta(data={"access_token": "solo_sofia", "api_domain": "https://www.zohoapis.com"})

        with patch.dict(os.environ, {
            "SOFIA_CREATOR_CLIENT_ID": "sof-id",
            "SOFIA_CREATOR_CLIENT_SECRET": "sof-secreto",
            "SOFIA_CREATOR_REFRESH_TOKEN": "sof-refresh",
            "ZOHO_CREATOR_CLIENT_ID": "web-id",
            "ZOHO_CREATOR_CLIENT_SECRET": "web-secreto",
            "ZOHO_CREATOR_REFRESH_TOKEN": "web-refresh",
        }):
            self.assertEqual(_token_creator_sofia(post), "solo_sofia")
        self.assertEqual(len(llamadas), 1)
        self.assertEqual(llamadas[0][1]["data"]["client_id"], "sof-id")
        self.assertEqual(llamadas[0][1]["data"]["refresh_token"], "sof-refresh")
        self.assertEqual(llamadas[0][1]["data"]["grant_type"], "refresh_token")
        self.assertFalse(llamadas[0][1]["allow_redirects"])

    def test_error_oauth_bloquea(self):
        with patch.dict(os.environ, {
            "SOFIA_CREATOR_CLIENT_ID": "x",
            "SOFIA_CREATOR_CLIENT_SECRET": "y",
            "SOFIA_CREATOR_REFRESH_TOKEN": "z",
        }):
            self.assertIsNone(_token_creator_sofia(lambda *a, **k: Respuesta(401, {"error": "invalid_code"})))

    def test_api_domain_incorrecto_bloquea(self):
        with patch.dict(os.environ, {
            "SOFIA_CREATOR_CLIENT_ID": "x",
            "SOFIA_CREATOR_CLIENT_SECRET": "y",
            "SOFIA_CREATOR_REFRESH_TOKEN": "z",
        }):
            self.assertIsNone(_token_creator_sofia(lambda *a, **k: Respuesta(200, {"access_token": "q", "api_domain": "https://wrong.example"})))

    def test_excepcion_bloquea(self):
        with patch.dict(os.environ, {
            "SOFIA_CREATOR_CLIENT_ID": "x",
            "SOFIA_CREATOR_CLIENT_SECRET": "y",
            "SOFIA_CREATOR_REFRESH_TOKEN": "z",
        }):
            def explota(*a, **k):
                raise RuntimeError("fallo")
            self.assertIsNone(_token_creator_sofia(explota))


if __name__ == "__main__":
    unittest.main()


from unittest.mock import patch

from services.sofia.cron_casos_comerciales import (
    procesar_cron_casos_comerciales,
)


def test_excepcion_correo_no_interrumpe_cron():
    config = {
        "estado": "autorizado",
        "inicio": 0,
        "permitido": "",
        "prueba": True,
        "maximo": 1,
    }

    llamada = {
        "call_id": "call_prueba_excepcion_correo",
        "start_timestamp": 1,
        "tipo": "postventa",
    }

    def correo_con_error(*args, **kwargs):
        raise RuntimeError("Error simulado de correo")

    with patch(
        "services.sofia.cron_casos_comerciales.configuracion_casos_comerciales",
        return_value=config,
    ), patch(
        "services.sofia.cron_casos_comerciales._clasificacion_valida",
        return_value=True,
    ):
        resultado = procesar_cron_casos_comerciales(
            {
                "estado": "simulacion",
                "postventas_detectadas": [llamada],
                "consultas_detectadas": [],
            },
            diagnosticar=lambda: {"estado": "listo"},
            escribir=lambda *args, **kwargs: {
                "estado": "creado",
                "case_id": "123",
                "prueba": True,
            },
            notificar=correo_con_error,
        )

    assert resultado["estado"] == "casos_comerciales_ejecutados"
    assert resultado["recuento"]["creados"] == 1
    assert resultado["correos"]["resultado_incierto"] == 1

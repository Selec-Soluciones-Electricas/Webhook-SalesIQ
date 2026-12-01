from services.sofia import numeracion_nombres as num
from services.sofia import casos_comerciales as casos
from services.sofia.cotizaciones_interrumpidas import (
    clasificar_cotizacion_interrumpida,
    preparar_borrador_caso_cotizacion_interrumpida,
)
from services.retell_postventas import clasificar_postventa_sofia


def llamada(tipo):
    return {
        "call_id": "call_prueba123",
        "agent_id": "agente_prueba",
        "call_type": "phone_call",
        "call_status": "ended",
        "direction": "inbound",
        "from_number": "+56912345678",
        "start_timestamp": 1796040000000,
        "disconnection_reason": "user_hangup",
        "call_analysis": {
            "call_summary": "Solicitud de prueba",
            "custom_analysis_data": {
                "tipo_solicitud": tipo,
                "nombre_cliente": "Cliente Prueba",
                "descripcion_problema": "Equipo no funciona",
                "prioridad_caso": "Medio",
                "resultado_atencion": "incompleto",
            },
        },
    }


def test_telefono_entrante():
    c = clasificar_cotizacion_interrumpida(
        llamada("cotizacion"), "agente_prueba", ["empresa"]
    )
    assert c["estado"] == "candidata_caso"
    assert c["contacto"]["telefono_cliente"] == "+56912345678"
    assert c["telefono_desde_llamada"] is True

    b = preparar_borrador_caso_cotizacion_interrumpida(c)
    assert "Telefono entrante (sin confirmar)" in (
        b["campos_propuestos"]["Description"]
    )


def test_telefono_declarado_prevalece():
    l = llamada("cotizacion")
    l["call_analysis"]["custom_analysis_data"]["telefono_cliente"] = (
        "+56987654321"
    )
    c = clasificar_cotizacion_interrumpida(
        l, "agente_prueba", ["empresa"]
    )
    assert c["contacto"]["telefono_cliente"] == "+56987654321"
    assert not c.get("telefono_desde_llamada")


def test_prioridad_postventa():
    l = llamada("postventa")
    l["call_analysis"]["custom_analysis_data"]["telefono_cliente"] = (
        "+56912345678"
    )
    c = clasificar_postventa_sofia(l, "agente_prueba")
    assert c["estado"] == "candidata_caso"
    assert c["prioridad_caso"] == "Medio"


def test_numeracion_negocios_existentes(monkeypatch):
    monkeypatch.setattr(num, "_reservados", {})

    class Respuesta:
        status_code = 200

        def json(self):
            return {
                "data": [{
                    "id": "12345",
                    "Deal_Name": "1000 - Cotizaci\u00f3n telef\u00f3nica",
                }],
                "info": {"more_records": False},
            }

    def get(url, **kwargs):
        if url.endswith("/search"):
            assert "and" in kwargs["params"]["criteria"]
            assert "equals:" in kwargs["params"]["criteria"]
        return Respuesta()

    nombre = num.nombre_siguiente(
        "cotizacion", {"http_get": get}, "token_simulado"
    )
    assert num.numero_visible("cotizacion", nombre) == 1001


def test_referencia_caso(monkeypatch):
    monkeypatch.setenv("SOFIA_PROD_CASE_REFERENCE_ENABLED", "true")
    monkeypatch.setenv("SOFIA_PROD_NUMERACION_NOMBRES_ENABLED", "true")
    monkeypatch.setattr(casos, "_clasificacion_valida", lambda *a: True)

    monkeypatch.setattr(
        casos, "_resolver_clave_caso",
        lambda c, t, i, tipo: ({"estado": "no_encontrado"}, i)
    )
    monkeypatch.setattr(
        num, "nombre_siguiente",
        lambda *a: "4002 - Llamada incompleta"
    )
    monkeypatch.setattr(
        "services.sofia.notificaciones_casos_comerciales._url_retell",
        lambda i: "https://dashboard.retellai.com/"
    )

    enviados = {}

    class Respuesta:
        status_code = 200

        def __init__(self, datos):
            self.datos = datos

        def json(self):
            return {"data": [self.datos]}

    def post(url, **kwargs):
        enviados.update(kwargs["json"]["data"][0])
        assert enviados["N_mero_de_Caso_Sof_a"] == 4002
        assert kwargs["json"]["trigger"] == []
        return Respuesta({
            "code": "SUCCESS", "status": "success",
            "details": {"id": "12345"},
        })

    def get(url, **kwargs):
        return Respuesta(dict(enviados, id="12345"))

    c = clasificar_cotizacion_interrumpida(
        llamada("cotizacion"), "agente_prueba", ["empresa"]
    )

    resultado = casos.registrar_caso_comercial(
        c, autorizar=True,
        conexion={
            "base": "https://www.zohoapis.com",
            "obtener_token": lambda: "token_simulado",
            "http_get": get,
        },
        http_post=post,
        diagnosticar=lambda: {"estado": "listo"},
        configuracion={"estado": "autorizado", "prueba": True},
    )

    assert resultado["estado"] == "creado"
    assert enviados["Owner"]["id"] == "4358923000098163001"

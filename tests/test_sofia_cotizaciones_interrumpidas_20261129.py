"""Cotizaciones interrumpidas: revisión segura, Caso de seguimiento y cero Negocios.

Pruebas locales exclusivamente: no se consulta Retell ni se escribe a Zoho.
"""
import os
import unittest
from unittest.mock import Mock, patch

from services.retell_recuperacion import clasificar_llamada_recuperacion
from services.retell_validacion import preparar_cotizacion_desde_llamada_retell
# El procesador no utiliza escritor CRM en simulación. Sustituir solo esa
# dependencia para probar la ruta completa sin importar Flask ni usar Zoho.
import sys
from types import ModuleType
_cotizaciones_sin_red = ModuleType('services.retell_cotizaciones')
_cotizaciones_sin_red.registrar_cotizacion_retell = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('escritura CRM en simulacion'))
with patch.dict(sys.modules, {'services.retell_cotizaciones': _cotizaciones_sin_red}):
    from services.retell_procesador import procesar_pendientes_sofia
from services.sofia.cotizaciones_interrumpidas import (
    clasificar_cotizacion_interrumpida,
    preparar_borrador_caso_cotizacion_interrumpida,
)
from services.sofia.casos_comerciales import _clasificacion_valida, registrar_caso_comercial
from services.sofia.cron_casos_comerciales import procesar_cron_casos_comerciales
from services.sofia.notificaciones_casos_comerciales import _destinatarios

AGENT = 'agent_sofia_prueba'
CALL_ID = 'call_cotizacion_interrumpida_001'
FECHA = 1795803059681


def llamada(datos=None, **cambios):
    valor = {
        'call_id': CALL_ID,
        'agent_id': AGENT,
        'call_type': 'phone_call',
        'call_status': 'ended',
        'disconnection_reason': 'user_hangup',
        'start_timestamp': FECHA,
        'call_analysis': {
            'custom_analysis_data': {
                'tipo_solicitud': 'cotizacion',
                'nombre_cliente': 'Contacto de prueba',
                'telefono_cliente': '+56987654321',
                'empresa': 'Empresa de prueba',
                'productos_solicitados': 'Producto 1 | Descripción: Monitor | Marca: ASUS | Cantidad: 2',
            },
            'call_summary': 'Cliente pidió monitor, luego terminó la llamada.',
        },
    }
    if datos:
        valor['call_analysis']['custom_analysis_data'].update(datos)
    valor.update(cambios)
    return valor


def cls():
    return clasificar_cotizacion_interrumpida(
        llamada(), AGENT, ['rut_cliente', 'email_cliente', 'direccion_entrega'],
    )


def config():
    return {'estado': 'autorizado', 'inicio': FECHA - 1000,
            'ahora': FECHA + 1000, 'maximo': 1, 'prueba': True,
            'permitido': CALL_ID}


class DetectarInterrupcion(unittest.TestCase):
    def test_sin_rut_no_es_cotizacion_valida(self):
        result = preparar_cotizacion_desde_llamada_retell(llamada())
        self.assertFalse(result['lista'])
        self.assertIn('rut_cliente', result['faltantes'])

    def test_call_id_con_rut_incompleto_es_revision(self):
        r = clasificar_llamada_recuperacion(llamada(), AGENT)
        self.assertEqual(r['estado'], 'revision')
        self.assertEqual(r['motivo'], 'datos_incompletos')

    def test_contacto_y_corte_generan_caso(self):
        r = cls()
        self.assertEqual(r['estado'], 'candidata_caso')
        self.assertEqual(r['tipo'], 'cotizacion_incompleta')
        self.assertEqual(r['contacto']['telefono_cliente'], '+56987654321')
        self.assertTrue(r['finalizacion_anticipada'])
        self.assertEqual(r['call_id'], CALL_ID)

    def test_corte_con_rut_invalido_no_inventa_rut(self):
        r = clasificar_llamada_recuperacion(llamada({'rut_cliente': '76.111.111-1',
            'email_cliente': 'cliente@example.com', 'direccion_entrega': 'Santiago'}), AGENT)
        self.assertEqual(r['estado'], 'revision')
        self.assertIn('rut_cliente (RUT invalido)', r['faltantes'])
        parcial = clasificar_cotizacion_interrumpida(llamada(), AGENT, r['faltantes'])
        self.assertEqual(parcial['estado'], 'candidata_caso')

    def test_correo_valido_sin_telefono_es_contacto_util(self):
        l = llamada({'telefono_cliente': '', 'email_cliente': 'cliente@example.com'})
        r = clasificar_cotizacion_interrumpida(l, AGENT, ['telefono_cliente'])
        self.assertEqual(r['estado'], 'candidata_caso')
        self.assertEqual(r['contacto']['email_cliente'], 'cliente@example.com')

    def test_no_contacto_no_caso(self):
        l = llamada({'telefono_cliente': '', 'email_cliente': ''})
        self.assertEqual(clasificar_cotizacion_interrumpida(l, AGENT, ['rut_cliente'])['estado'], 'candidata_caso')

    def test_telefono_invalido_no_es_contacto(self):
        l = llamada({'telefono_cliente': '111111111', 'email_cliente': ''})
        r = clasificar_cotizacion_interrumpida(l, AGENT, ['rut_cliente'])
        self.assertEqual(r['estado'], 'candidata_caso')
        self.assertIsNone(r['contacto']['telefono_cliente'])

    def test_fin_normal_incompleto_genera_seguimiento(self):
        l = llamada(disconnection_reason='agent_hangup')
        resultado = clasificar_cotizacion_interrumpida(
            l, AGENT, ['rut_cliente']
        )
        self.assertEqual(resultado['estado'], 'candidata_caso')
        self.assertIs(resultado['finalizacion_anticipada'], False)

    def test_otro_agente_no_caso(self):
        self.assertEqual(clasificar_cotizacion_interrumpida(llamada(), 'agent_otro', ['rut_cliente'])['estado'], 'revision')

    def test_sin_tipo_explicito_no_infiere(self):
        l = llamada({'tipo_solicitud': ''})
        self.assertEqual(clasificar_cotizacion_interrumpida(l, AGENT, ['rut_cliente'])['estado'], 'revision')

    def test_sin_analisis_no_infiere(self):
        l = llamada(call_analysis=None)
        self.assertEqual(clasificar_cotizacion_interrumpida(l, AGENT, ['rut_cliente'])['estado'], 'revision')

    def test_sin_faltantes_no_es_caso(self):
        self.assertEqual(clasificar_cotizacion_interrumpida(llamada(), AGENT, [])['estado'], 'revision')

    def test_codigo_de_caso_incluye_faltantes_y_datos_no_validados(self):
        caso = preparar_borrador_caso_cotizacion_interrumpida(cls())
        campos = caso['campos_propuestos']
        self.assertEqual(campos['Status'], 'New')
        self.assertEqual(campos['Case_Origin'], 'Phone')
        self.assertEqual(campos['ID_de_llamada_Retell'], CALL_ID)
        self.assertTrue(campos['Subject'].startswith('SOFIA_COTIZACION_INCOMPLETA_'))
        self.assertIn('RUT', campos['Description'].upper())
        self.assertIn('Productos declarados', campos['Description'])
        self.assertIn('REQUIERE SEGUIMIENTO', campos['Description'])

    def test_clasificacion_acepta_caso_con_fin_normal(self):
        dato = {**cls(), 'finalizacion_anticipada': False}
        self.assertTrue(_clasificacion_valida(dato, config()))

    def test_ruta_real_de_procesador_separa_de_negocios(self):
        historial = {'llamadas': [llamada()], 'paginas': 1, 'completa': True}
        with patch.dict(os.environ, {'RETELL_SOFIA_AGENT_ID': AGENT}, clear=True):
            with patch.dict(procesar_pendientes_sofia.__globals__, {'obtener_historial_retell': lambda *args, **kwargs: historial}):
                r = procesar_pendientes_sofia(AGENT, simulacion=True)
        self.assertEqual(r['estado'], 'simulacion')
        self.assertEqual(r['candidatas'], 0)
        self.assertEqual(r['total_cotizaciones_interrumpidas_detectadas'], 1)
        self.assertEqual(r['cotizaciones_interrumpidas_detectadas'][0]['call_id'], CALL_ID)
        self.assertEqual(r['resultados'], [])

    def test_una_llamada_completa_cortada_es_negocio_no_caso(self):
        from services.retell_validadores import validar_rut_chileno
        rut = next(f'{n}-{d}' for n in range(76111110, 76111120) for d in '0123456789K' if validar_rut_chileno(f'{n}-{d}'))
        completa = llamada({'rut_cliente': rut, 'email_cliente': 'cliente@example.com',
            'direccion_entrega': 'Santiago de prueba'})
        historial = {'llamadas': [completa], 'paginas': 1, 'completa': True}
        with patch.dict(os.environ, {'RETELL_SOFIA_AGENT_ID': AGENT}, clear=True):
            with patch.dict(procesar_pendientes_sofia.__globals__, {'obtener_historial_retell': lambda *args, **kwargs: historial}):
                r = procesar_pendientes_sofia(AGENT, simulacion=True)
        self.assertEqual(r['candidatas'], 1)
        self.assertEqual(r['total_cotizaciones_interrumpidas_detectadas'], 0)


class CasosSeparados(unittest.TestCase):
    def test_cron_procesa_una_interrupcion_y_notifica(self):
        escribir = Mock(return_value={'estado': 'creado', 'case_id': '123', 'prueba': True})
        notificar = Mock(return_value={'estado': 'enviado'})
        resultado = {'estado': 'simulacion', 'postventas_detectadas': [],
                     'consultas_detectadas': [], 'cotizaciones_interrumpidas_detectadas': [cls()]}
        with patch('services.sofia.cron_casos_comerciales.configuracion_casos_comerciales', return_value=config()):
            r = procesar_cron_casos_comerciales(resultado, diagnosticar=lambda: {'estado': 'listo'},
                escribir=escribir, notificar=notificar)
        self.assertEqual(r['estado'], 'casos_comerciales_ejecutados')
        self.assertEqual(r['recuento']['creados'], 1)
        self.assertEqual(r['correos']['enviados'], 1)
        self.assertEqual(escribir.call_count, 1)
        self.assertEqual(notificar.call_count, 1)

    def test_cron_no_repite_casos_ya_registrados(self):
        escribir = Mock(return_value={'estado': 'ya_registrado', 'case_id': '123'})
        avisador = Mock(return_value={'estado': 'enviado'})
        res = {'estado': 'simulacion', 'postventas_detectadas': [], 'consultas_detectadas': [],
               'cotizaciones_interrumpidas_detectadas': [cls()]}
        with patch('services.sofia.cron_casos_comerciales.configuracion_casos_comerciales', return_value=config()):
            r = procesar_cron_casos_comerciales(res, diagnosticar=lambda: {'estado': 'listo'},
                escribir=escribir, notificar=avisador)
        self.assertEqual(r['recuento']['ya_registrados'], 1)
        avisador.assert_not_called()

    def test_cron_bloquea_caso_sin_destinatario_comercial_real(self):
        cfg = {**config(), 'prueba': False}
        res = {'estado': 'simulacion', 'postventas_detectadas': [], 'consultas_detectadas': [],
               'cotizaciones_interrumpidas_detectadas': [cls()]}
        escribir = Mock(return_value={'estado': 'creado', 'case_id': '123'})
        with patch.dict(os.environ, {}, clear=True):
            with patch('services.sofia.cron_casos_comerciales.configuracion_casos_comerciales', return_value=cfg):
                r = procesar_cron_casos_comerciales(res, diagnosticar=lambda: {'estado': 'listo'},
                    escribir=escribir)
        self.assertEqual(r['motivo'], 'comercial_sin_destinatario')
        escribir.assert_not_called()

    def test_destino_de_prueba_y_destino_real_diferentes(self):
        with patch.dict(os.environ, {'SOFIA_PROD_REAL_CASES_MAIL_TEST_TO': 'ederth@selec.cl'}, clear=True):
            self.assertEqual(_destinatarios('cotizacion_incompleta', True)[0]['email'], 'ederth@selec.cl')
            self.assertIsNone(_destinatarios('cotizacion_incompleta', False))
        env = {'SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_ENABLED': 'true',
               'SOFIA_PROD_REAL_CASES_MAIL_REAL_RECIPIENTS_APPROVED': 'true',
               'SOFIA_MAIL_PATRICIO': 'patricio@example.com',
               'SOFIA_MAIL_ELIAN': 'elian@example.com',
               'SOFIA_MAIL_CAROLINA': 'carolina@example.com',
               'SOFIA_MAIL_LUIS': 'luis@example.com'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(_destinatarios('cotizacion_incompleta', False)[0]['email'], 'patricio@example.com')

    def test_notificacion_caso_interrumpido_incluye_enlaces_y_destino_de_prueba(self):
        from services.sofia.notificaciones_casos_comerciales import (
            notificar_caso_comercial_creado,
        )
        borrador = preparar_borrador_caso_cotizacion_interrumpida(cls())
        texto = '[PRUEBA SOFIA]\n' + borrador['campos_propuestos']['Description']
        def resp(status, body):
            r = Mock(status_code=status)
            r.json.return_value = body
            return r
        caso = {'data': [{
            'id': '123456', 'Subject': borrador['asunto_control'],
            'Description': texto, 'ID_de_llamada_Retell': CALL_ID,
            'Registro_de_prueba_Sof_a': True, 'Case_Number': 'AB-123',
        }]}
        conexion = {
            'base': 'https://www.zohoapis.com',
            'obtener_token': lambda: 'token_prueba',
            'http_get': Mock(return_value=resp(200, caso)),
        }
        http_post = Mock(return_value=resp(200, {'data': [
            {'code': 'SUCCESS', 'status': 'success'},
        ]}))
        env = {
            'SOFIA_PROD_REAL_CASES_MAILS_ENABLED': 'true',
            'SOFIA_PROD_REAL_CASES_MAIL_TEST_TO': 'ederth@selec.cl',
            'SOFIA_PROD_REAL_CASES_MAIL_FROM': 'remitente@example.com',
            'SOFIA_RETELL_CALL_URL_TEMPLATE':
                'https://app.retellai.com/calls/{call_id}',
        }
        with patch.dict(os.environ, env, clear=True):
            r = notificar_caso_comercial_creado(
                {'estado': 'creado', 'case_id': '123456', 'prueba': True},
                cls(), conexion=conexion, http_post=http_post,
            )
        self.assertEqual(r['estado'], 'enviado')
        payload = http_post.call_args.kwargs['json']['data'][0]
        self.assertEqual(payload['to'][0]['email'], 'ederth@selec.cl')
        self.assertIn('crm.zoho.com', payload['content'])
        self.assertIn('app.retellai.com', payload['content'])
        self.assertIn('Nuevo Caso de cotizacion_incompleta', payload['subject'])

    def test_api_no_recrea_caso_existente_con_igual_call_id(self):
        def resp(status, body):
            r = Mock(status_code=status)
            r.json.return_value = body
            return r
        encontrado = resp(200, {
            'data': [{'id': '123456', 'ID_de_llamada_Retell': CALL_ID}],
            'info': {'more_records': False},
        })
        conexion = {'base': 'https://www.zohoapis.com',
                    'obtener_token': lambda: 'token_prueba',
                    'http_get': Mock(return_value=encontrado)}
        post = Mock()
        r = registrar_caso_comercial(cls(), autorizar=True, conexion=conexion,
                http_post=post, diagnosticar=lambda: {'estado': 'listo'},
                configuracion=config())
        self.assertEqual(r['estado'], 'ya_registrado')
        post.assert_not_called()

    def test_preparado_caso_idempotente_api_real_falsa(self):
        import hashlib
        asunto = 'SOFIA_COTIZACION_INCOMPLETA_' + hashlib.sha256(CALL_ID.encode()).hexdigest()[:24].upper()
        def resp(status, body=None):
            r = Mock(status_code=status)
            r.json.return_value = {} if body is None else body
            return r
        respuestas = [resp(204), resp(200, {'data': [{
            'id': '123456', 'ID_de_llamada_Retell': CALL_ID, 'Subject': asunto,
            'Owner': {'id': '4358923000098163001'}
        }]})]
        conexion = {'base': 'https://www.zohoapis.com', 'obtener_token': lambda: 'token_prueba',
                    'http_get': Mock(side_effect=respuestas)}
        post = Mock(return_value=resp(201, {'data': [{'code': 'SUCCESS',
            'status': 'success', 'details': {'id': '123456'}}]}))
        with patch.dict(os.environ, {"SOFIA_RETELL_CALL_URL_TEMPLATE": "https://app.retellai.com/calls/{call_id}"}):
            r = registrar_caso_comercial(cls(), autorizar=True,
                conexion=conexion, http_post=post, diagnosticar=lambda: {'estado': 'listo'}, configuracion=config())
        self.assertEqual(r['estado'], 'creado')
        payload = post.call_args.kwargs['json']['data'][0]
        self.assertEqual(payload['Subject'], asunto)
        self.assertEqual(payload['Status'], 'New')
        self.assertEqual(payload['Case_Origin'], 'Phone')
        self.assertTrue(payload['Registro_de_prueba_Sof_a'])
        self.assertIn('[PRUEBA SOFIA]', payload['Description'])

if __name__ == '__main__':
    unittest.main()

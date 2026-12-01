"""Pruebas preventivas para la jornada de validación. Sin red ni escrituras."""
import os
import unittest
from unittest.mock import Mock, patch

from services.retell_validacion import preparar_cotizacion_retell
from services.retell_productos import convertir_productos_retell
from services.sofia.casos_comerciales import (
    _ajustar_prioridad_caso,
    configuracion_casos_comerciales,
    diagnosticar_campos_casos_comerciales,
    registrar_caso_comercial,
)
from services.sofia.notificaciones_casos_comerciales import _destinatarios


def _resp(status, body=None):
    r = Mock(status_code=status)
    r.json.return_value = body if body is not None else {}
    return r


DATOS_COTIZACION = {
    'tipo_solicitud': 'cotizacion', 'empresa': 'Empresa de ensayo',
    'rut_cliente': '76.111.111-6', 'nombre_cliente': 'Cliente de ensayo',
    'email_cliente': 'contacto@example.com', 'telefono_cliente': '+56987654321',
    'direccion_entrega': 'Dirección de prueba, Santiago',
    'productos_solicitados': 'Producto 1 | Descripción: Monitor 27 pulgadas | Marca: ASUS | Cantidad: 2',
}

OPCIONES = {
    'Priority': [
        {'interno': 'High', 'visible': 'Alta'},
        {'interno': 'Medium', 'visible': 'Media'},
        {'interno': 'Low', 'visible': 'Baja'},
    ],
}


class CotizacionEsquema(unittest.TestCase):
    def test_cotizacion_completa_con_rut_y_productos(self):
        r = preparar_cotizacion_retell(DATOS_COTIZACION)
        self.assertTrue(r['lista'], r)
        self.assertEqual(r['cotizacion']['productos'][0]['cantidad'], '2')

    def test_rut_incorrecto_no_se_registra_en_modo_real(self):
        r = preparar_cotizacion_retell({**DATOS_COTIZACION, 'rut_cliente': '76.111.111-1'})
        self.assertFalse(r['lista'])
        self.assertTrue(any('rut_cliente' in x for x in r['faltantes']))

    def test_marcador_rut_ficticio_solo_en_pruebas(self):
        r = preparar_cotizacion_retell({**DATOS_COTIZACION, 'rut_cliente': '76.111.111-1'}, permitir_rut_ficticio=True)
        self.assertTrue(r['lista'], r)

    def test_telefono_y_correo_son_ambos_obligatorios(self):
        for campo in ('telefono_cliente', 'email_cliente'):
            with self.subTest(campo=campo):
                datos = dict(DATOS_COTIZACION)
                datos.pop(campo)
                self.assertIn(campo, preparar_cotizacion_retell(datos)['faltantes'])

    def test_direccion_entrega_es_obligatoria(self):
        datos = dict(DATOS_COTIZACION)
        datos.pop('direccion_entrega')
        self.assertIn('direccion_entrega', preparar_cotizacion_retell(datos)['faltantes'])

    def test_producto_con_tamano_es_aceptado(self):
        p = convertir_productos_retell('Producto 1 | Descripción: Monitor | Marca: ASUS | Tamaño: 27 pulgadas | Cantidad: 2')
        self.assertIn('27 pulgadas', p[0]['descripcion'])
        self.assertEqual(p[0]['cantidad'], '2')

    def test_dos_productos_en_una_linea_son_aceptados(self):
        p = convertir_productos_retell(
            'Producto 1 | Descripción: Pantalla | Marca: ASUS | Cantidad: 2 '
            'Producto 2 | Descripción: Cable | Marca: GENERICA | Cantidad: 5'
        )
        self.assertEqual(len(p), 2)
        self.assertEqual([x['cantidad'] for x in p], ['2', '5'])

    def test_productos_no_se_inventan_si_faltan_campos(self):
        with self.assertRaises(ValueError):
            convertir_productos_retell('Producto 1 | Descripción: Monitor | Cantidad: 2')


class CasosEsquema(unittest.TestCase):
    def test_casos_apagados_por_defecto(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configuracion_casos_comerciales()['estado'], 'desactivado')

    def test_prioridades_se_traducen_solo_con_opciones_confirmadas(self):
        for origen, destino in [('Alto', 'High'), ('Medio', 'Medium'), ('Bajo', 'Low')]:
            with self.subTest(origen=origen):
                campos = {'Subject': 'Prueba', 'Priority': origen}
                _ajustar_prioridad_caso(campos, {'opciones': OPCIONES})
                self.assertEqual(campos['Priority'], destino)
                self.assertEqual(campos['Subject'], 'Prueba')

    def test_prioridad_no_verificada_se_omite_sin_perder_descripcion(self):
        campos = {'Description': 'Prioridad detectada: Alto', 'Priority': 'Alto'}
        _ajustar_prioridad_caso(campos, {'estado': 'listo'})
        self.assertNotIn('Priority', campos)
        self.assertIn('Alto', campos['Description'])

    def test_prioridad_adaptable_si_zoho_usa_valores_espanoles(self):
        campos = {'Priority': 'Alto'}
        _ajustar_prioridad_caso(campos, {'opciones': {'Priority': [{'interno': 'Alta', 'visible': 'Alta'}]}})
        self.assertEqual(campos['Priority'], 'Alta')

    def test_diagnostico_devuelve_prioridad_status_origen(self):
        nombres = ['Subject', 'Status', 'Case_Origin', 'Priority', 'Description', 'ID_de_llamada_Retell', 'Owner']
        fields = []
        for n in nombres:
            fields.append({'api_name': n, 'operation_type': {'api_create': True},
                          'unique': n == 'ID_de_llamada_Retell',
                          'pick_list_values': (
                              [{'display_value': 'Nuevo', 'actual_value': 'New'}] if n == 'Status' else
                              [{'display_value': 'Teléfono', 'actual_value': 'Phone'}] if n == 'Case_Origin' else
                              [{'display_value': 'Alta', 'actual_value': 'High'}] if n == 'Priority' else []
                          )})
        c = {'base': 'https://www.zohoapis.com', 'obtener_token': lambda: 'token_prueba',
             'http_get': Mock(return_value=_resp(200, {'fields': fields}))}
        with patch.dict(os.environ, {}, clear=True):
            r = diagnosticar_campos_casos_comerciales(conexion=c)
        self.assertEqual(r['estado'], 'listo')
        self.assertEqual(r['opciones']['Priority'][0]['interno'], 'High')
        self.assertEqual(r['opciones']['Case_Origin'][0]['interno'], 'Phone')

    def test_notificaciones_solo_buzon_de_prueba(self):
        with patch.dict(os.environ, {'SOFIA_PROD_REAL_CASES_MAIL_TEST_TO': 'ederth@selec.cl'}, clear=True):
            self.assertEqual(_destinatarios('postventa', True)[0]['email'], 'ederth@selec.cl')
            self.assertEqual(_destinatarios('consulta', True)[0]['email'], 'ederth@selec.cl')
        with patch.dict(os.environ, {'SOFIA_PROD_REAL_CASES_MAIL_TEST_TO': 'otra@example.com'}, clear=True):
            self.assertIsNone(_destinatarios('postventa', True))

    def test_caso_real_no_se_activa_sin_aprobacion(self):
        env = {'SOFIA_PROD_REAL_CASES_ENABLED': 'true',
               'SOFIA_PROD_REAL_CASES_WRITES_ENABLED': 'true',
               'SOFIA_PROD_REAL_CASES_CRON_ENABLED': 'true',
               'SOFIA_PROD_REAL_CASES_TEST_ONLY': 'false',
               'SOFIA_PROD_REAL_CASES_START_MS': '1795802721628',
               'SOFIA_PROD_REAL_CASES_MAX_PER_RUN': '1'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(configuracion_casos_comerciales()['motivo'], 'sin_aprobacion_produccion')


if __name__ == '__main__':
    unittest.main()

class CasoCreacionPrioridad(unittest.TestCase):
    def test_creacion_de_caso_envia_valor_interno_de_prioridad(self):
        import hashlib
        ident = 'call_prioridad_prueba'
        asunto = 'SOFIA_CONSULTA_' + hashlib.sha256(ident.encode()).hexdigest()[:24].upper()
        cls = {
            'estado': 'candidata_caso', 'tipo': 'consulta', 'tipo_solicitud': 'consulta',
            'call_id': ident, 'start_timestamp': 1795803059681,
            'contacto': {'telefono_cliente': '+56987654321'},
            'resumen': 'Necesito saber el estado de la solicitud',
            'prioridad_caso': 'Alto',
        }
        cfg = {'estado': 'autorizado', 'prueba': True, 'permitido': ident,
               'inicio': 1795802721628, 'ahora': 1795803100000, 'maximo': 1}
        respuestas = [
            _resp(204),
            _resp(200, {'data': [{'id': '123456', 'ID_de_llamada_Retell': ident,
                                  'Subject': asunto, 'Owner': {'id': '4358923000098163001'}}]})
        ]
        c = {'base': 'https://www.zohoapis.com', 'obtener_token': lambda: 'token_prueba',
             'http_get': Mock(side_effect=respuestas)}
        post = Mock(return_value=_resp(201, {'data': [{'code': 'SUCCESS', 'status': 'success',
                                                      'details': {'id': '123456'}}]}))
        with patch.dict(os.environ, {"SOFIA_RETELL_CALL_URL_TEMPLATE": "https://app.retellai.com/calls/{call_id}"}):
            r = registrar_caso_comercial(cls, autorizar=True, conexion=c,
                http_post=post, diagnosticar=lambda: {'estado': 'listo', 'opciones': OPCIONES},
                configuracion=cfg)
        self.assertEqual(r['estado'], 'creado')
        payload = post.call_args.kwargs['json']['data'][0]
        self.assertEqual(payload['Priority'], 'High')
        self.assertEqual(payload['Status'], 'New')
        self.assertEqual(payload['Case_Origin'], 'Phone')
        self.assertTrue(payload['Registro_de_prueba_Sof_a'])
        self.assertIn('Prioridad detectada: Alto', payload['Description'])

    def test_bloqueo_no_imprime_datos_privados_en_motivo(self):
        from services.sofia.cron_casos_comerciales import _motivo_seguro
        self.assertEqual(_motivo_seguro({'motivo': 'correo cliente@example.com'}), 'sin_codigo')
        self.assertEqual(_motivo_seguro({'motivo': 'datos_por_revisar'}), 'datos_por_revisar')

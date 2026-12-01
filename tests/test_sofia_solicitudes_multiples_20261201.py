import os
import sys
from types import ModuleType
from unittest.mock import Mock, patch
from services.sofia.solicitudes_multiples import separar, clave_secundaria
from services.sofia.casos_comerciales import _resolver_clave_caso
from services.sofia.audio_correo import adjuntar_audio, _audio, MAX_BYTES

FLAG = {"SOFIA_PROD_MULTI_REQUEST_ENABLED": "true"}
CALL = "call_mixta_prueba"


def llamada(**extra):
    return {"call_id": CALL, "agent_id": "agente", "call_type": "phone_call", "call_status": "ended", "start_timestamp": 1795803059681,
            "disconnection_reason": "agent_hangup", "call_analysis": {"call_summary": "Solicita cotizar y postventa", "custom_analysis_data": {
            "tipo_solicitud": "postventa", "solicita_cotizacion": True, "solicita_postventa": True, "solicita_consulta": False,
            "nombre_cliente": "Prueba", "empresa": "Empresa prueba", "rut_cliente": "12345678-5", "email_cliente": "cliente@example.com", "telefono_cliente": "+56912345678",
            "direccion_entrega": "Santiago", "productos_solicitados": "Producto 1 | Descripcion: Interruptor | Marca: Legrand | Cantidad: 10 | Numero de parte: 38436", "numero_factura": "2582", "descripcion_problema": "Camara no enciende", "motivo_contacto": "Seguimiento", **extra}}}


def test_separar_no_modifica_original():
    original = llamada()
    with patch.dict(os.environ, FLAG, clear=True):
        partes = separar(original)
    assert [p['call_analysis']['custom_analysis_data']['tipo_solicitud'] for p in partes] == ['cotizacion', 'postventa']
    assert all(p['call_id'] == CALL for p in partes)
    assert original['call_analysis']['custom_analysis_data']['tipo_solicitud'] == 'postventa'
    assert 'productos_solicitados' not in partes[1]['call_analysis']['custom_analysis_data']


def test_bandera_apagada_y_llamada_antigua():
    original = llamada()
    with patch.dict(os.environ, {}, clear=True):
        assert separar(original) == [original]
    original['call_analysis']['custom_analysis_data'].pop('solicita_cotizacion')
    with patch.dict(os.environ, FLAG, clear=True):
        assert separar(original) == [original]


def procesador():
    # Igual que las pruebas existentes: simulación no debe cargar ni usar escritores.
    stub = ModuleType("services.retell_cotizaciones")
    stub.registrar_cotizacion_retell = Mock(side_effect=AssertionError("escritura en simulacion"))
    with patch.dict(sys.modules, {"services.retell_cotizaciones": stub}):
        from services.retell_procesador import procesar_pendientes_sofia
    return procesar_pendientes_sofia


def test_procesador_mixta_completa():
    procesar_pendientes_sofia = procesador()
    historial = {'llamadas': [llamada()], 'completa': True, 'paginas': 1}
    with patch.dict(os.environ, {**FLAG, 'RETELL_SOFIA_AGENT_ID': 'agente'}, clear=True), patch.dict(procesar_pendientes_sofia.__globals__, {'obtener_historial_retell': lambda *a, **k: historial}):
        r = procesar_pendientes_sofia('agente', simulacion=True, incluir_cotizaciones_sandbox=True)
    assert len(r['cotizaciones_sandbox_candidatas']) == 1
    assert len(r['postventas_detectadas']) == 1
    assert not r['cotizaciones_interrumpidas_detectadas']


def test_procesador_mixta_incompleta_y_consulta():
    procesar_pendientes_sofia = procesador()
    historial = {'llamadas': [llamada(direccion_entrega='', solicita_consulta=True)], 'completa': True, 'paginas': 1}
    with patch.dict(os.environ, {**FLAG, 'RETELL_SOFIA_AGENT_ID': 'agente'}, clear=True), patch.dict(procesar_pendientes_sofia.__globals__, {'obtener_historial_retell': lambda *a, **k: historial}):
        r = procesar_pendientes_sofia('agente', simulacion=True, incluir_cotizaciones_sandbox=True)
    assert not r['cotizaciones_sandbox_candidatas']
    assert len(r['postventas_detectadas']) == 1
    assert len(r['cotizaciones_interrumpidas_detectadas']) == 1
    assert len(r['consultas_detectadas']) == 1


def test_claves_casos_existentes():
    ausente = {'estado': 'no_encontrado'}
    postventa = {'estado': 'ya_registrado', 'case_id': '123', 'asunto': '2000 - Postventa telefónica'}
    consulta = {'estado': 'ya_registrado', 'case_id': '124', 'asunto': '3000 - Consulta general'}
    with patch.dict(os.environ, FLAG, clear=True), patch('services.sofia.casos_comerciales._buscar_caso_unico', side_effect=[postventa, ausente, postventa, ausente, postventa, consulta]):
        assert _resolver_clave_caso(None, '', CALL, 'postventa') == (postventa, CALL)
        assert _resolver_clave_caso(None, '', CALL, 'consulta') == (ausente, clave_secundaria(CALL, 'consulta'))
        assert _resolver_clave_caso(None, '', CALL, 'consulta') == (consulta, clave_secundaria(CALL, 'consulta'))


def test_clave_ambigua_bloqueada():
    with patch.dict(os.environ, FLAG, clear=True), patch('services.sofia.casos_comerciales._buscar_caso_unico', side_effect=[{'estado': 'ya_registrado', 'case_id': '1', 'asunto': 'Renombrado'}, {'estado': 'no_encontrado'}]):
        assert _resolver_clave_caso(None, '', CALL, 'consulta')[0]['estado'] == 'bloqueado'


def response(status=200, body=None, chunks=(), headers=None):
    r = Mock(status_code=status, headers=headers or {})
    r.json.return_value = body
    r.iter_content.return_value = iter(chunks)
    r.__enter__ = Mock(return_value=r)
    r.__exit__ = Mock(return_value=False)
    return r


def test_audio_pequeno_y_adjunto():
    wav = b'RIFF' + b'1234WAVE' + b'0'*40
    meta = response(body={**llamada(), 'recording_url': 'https://retellai.s3.us-west-2.amazonaws.com/prueba/recording.wav'})
    audio = response(chunks=[wav], headers={'Content-Length': str(len(wav))})
    upload = response(201, {'data': [{'code':'SUCCESS','status':'success','details':{'id':'encrypted123'}}]})
    payload = {'data':[{}]}
    with patch.dict(os.environ, {'SOFIA_PROD_MAIL_AUDIO_ENABLED':'true', 'RETELL_API_KEY':'fake', 'RETELL_SOFIA_AGENT_ID':'agente'}, clear=True), patch('services.sofia.audio_correo.requests.get', side_effect=[meta,audio]) as get, patch('services.sofia.audio_correo.requests.post', return_value=upload) as post:
        adjuntar_audio(payload,CALL,'fake_crm')
    assert payload['data'][0]['attachments'] == [{'id':'encrypted123'}]
    assert 'headers' not in get.call_args.kwargs
    assert post.call_args.kwargs['files']['file'][1] == wav


def test_audio_grande_sin_carga():
    meta = response(body={**llamada(), 'recording_url': 'https://retellai.s3.us-west-2.amazonaws.com/prueba/recording.wav'})
    audio = response(chunks=[b'X'*(MAX_BYTES+1)])
    payload = {'data':[{}]}
    with patch.dict(os.environ, {'SOFIA_PROD_MAIL_AUDIO_ENABLED':'true', 'RETELL_API_KEY':'fake', 'RETELL_SOFIA_AGENT_ID':'agente'}, clear=True), patch('services.sofia.audio_correo.requests.get', side_effect=[meta,audio]), patch('services.sofia.audio_correo.requests.post') as post:
        adjuntar_audio(payload,CALL,'fake_crm')
    assert payload == {'data':[{}]}
    post.assert_not_called()


def test_audio_sin_permiso_no_bloquea_correo():
    payload = {'data':[{}]}
    with patch.dict(os.environ, {'SOFIA_PROD_MAIL_AUDIO_ENABLED':'true'}, clear=True), patch('services.sofia.audio_correo._audio', return_value=b'fake'), patch('services.sofia.audio_correo.requests.post', return_value=response(401)):
        adjuntar_audio(payload,CALL,'fake_crm')
    assert payload == {'data':[{}]}


def test_audio_url_externa_bloqueada():
    meta = response(body={**llamada(), 'recording_url':'https://evil.example/recording.wav'})
    with patch.dict(os.environ, {'RETELL_API_KEY':'fake','RETELL_SOFIA_AGENT_ID':'agente'}, clear=True), patch('services.sofia.audio_correo.requests.get', return_value=meta) as get:
        assert _audio(CALL) is None
    assert get.call_count == 1


def test_segundo_caso_con_clave_y_enlace_original():
    from services.sofia.casos_comerciales import registrar_caso_comercial
    from services.sofia.notificaciones_casos_comerciales import notificar_caso_comercial_creado
    cls = {'estado':'candidata_caso','tipo':'consulta','tipo_solicitud':'consulta','call_id':CALL,
           'start_timestamp':1795803059681,'contacto':{'nombre_cliente':'Prueba','email_cliente':'cliente@example.com','motivo_contacto':'Seguimiento'},'resumen':'Seguimiento'}
    cfg = {'estado':'autorizado','inicio':1795803059680,'ahora':1795803059682,'permitido':'','prueba':True}
    clave = clave_secundaria(CALL,'consulta')
    creado = {}
    def post(url, **kwargs):
        creado.update(kwargs['json']['data'][0], id='1234')
        return response(201, {'data':[{'code':'SUCCESS','status':'success','details':{'id':'1234'}}]})
    def get(url, **kwargs):
        if url.endswith('/search'):
            if kwargs['params']['criteria'] == f'(ID_de_llamada_Retell:equals:{CALL})':
                return response(body={'data':[{'id':'123','ID_de_llamada_Retell':CALL,'Subject':'2000 - Postventa telefónica'}], 'info':{'more_records':False}})
            return response(204)
        return response(body={'data':[creado]})
    c = {'base':'https://www.zohoapis.com','obtener_token':lambda:'fake','http_get':get}
    env = {**FLAG, 'SOFIA_RETELL_CALL_URL_TEMPLATE':'https://dashboard.retellai.com/calls/{call_id}', 'SOFIA_PROD_REAL_CASES_MAILS_ENABLED':'true','SOFIA_PROD_REAL_CASES_MAIL_TEST_TO':'ederth@selec.cl','SOFIA_PROD_REAL_CASES_MAIL_FROM':'ederth@selec.cl'}
    enviar = Mock(return_value=response(body={'data':[{'code':'SUCCESS','status':'success'}]}))
    with patch.dict(os.environ, env, clear=True):
        r = registrar_caso_comercial(cls, autorizar=True, conexion=c, http_post=post, diagnosticar=lambda:{'estado':'listo'}, configuracion=cfg)
        assert r['estado'] == 'creado'
        assert r['clave_caso'] == clave
        assert creado['ID_de_llamada_Retell'] == clave
        assert creado['Owner']['id'] == '4358923000098163001'
        assert 'Call ID: '+CALL in creado['Description']
        assert notificar_caso_comercial_creado(r,cls,conexion=c,http_post=enviar)['estado']=='enviado'
    assert CALL in enviar.call_args.kwargs['json']['data'][0]['content']
    assert clave not in enviar.call_args.kwargs['json']['data'][0]['content']


def test_cron_misma_llamada_distintas_categorias():
    from services.sofia.cron_casos_comerciales import procesar_cron_casos_comerciales
    c = {'estado':'candidata_caso','tipo':'postventa','tipo_solicitud':'postventa','call_id':CALL,'start_timestamp':1795803059681,'contacto':{'nombre_cliente':'Prueba','email_cliente':'cliente@example.com','descripcion_problema':'Falla'}}
    consulta = dict(c,tipo='consulta',tipo_solicitud='consulta')
    cfg = {'estado':'autorizado','inicio':1795803059680,'ahora':1795803059682,'permitido':'','prueba':True,'maximo':1}
    escritor = Mock(side_effect=[{'estado':'ya_registrado'},{'estado':'creado'}])
    correo = Mock(return_value={'estado':'enviado'})
    with patch.dict(os.environ, FLAG, clear=True), patch('services.sofia.cron_casos_comerciales.configuracion_casos_comerciales', return_value=cfg):
        r = procesar_cron_casos_comerciales({'estado':'simulacion','postventas_detectadas':[c],'consultas_detectadas':[consulta]}, diagnosticar=lambda:{'estado':'listo'}, escribir=escritor, notificar=correo)
    assert r['recuento']['ya_registrados']==1
    assert r['recuento']['creados']==1
    assert correo.call_count==1

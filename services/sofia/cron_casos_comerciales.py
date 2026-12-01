"""Despacho separado y protegido de Casos reales de Sofia.

Se activa solo con 3 flags, cutoff y lista única o aprobación explícita.
El motor de casos piloto/auto-test permanece sin cambios.
"""

import logging
import re

from services.sofia.casos_comerciales import (
    configuracion_casos_comerciales, diagnosticar_campos_casos_comerciales,
    registrar_caso_comercial, _clasificacion_valida,
)


def _motivo_seguro(respuesta):
    motivo = respuesta.get("motivo") if isinstance(respuesta, dict) else None
    return motivo if isinstance(motivo, str) and re.fullmatch(r"[a-z0-9_]{1,80}", motivo) else "sin_codigo"


def procesar_cron_casos_comerciales(resultado, *, diagnosticar=None, escribir=None, notificar=None):
    cfg = configuracion_casos_comerciales()
    if cfg.get("estado") != "autorizado":
        return cfg
    if not isinstance(resultado, dict) or resultado.get("estado") != "simulacion":
        return {"estado": "bloqueado", "motivo": "resultado_invalido"}
    postventas = resultado.get("postventas_detectadas")
    consultas = resultado.get("consultas_detectadas")
    # Compatible con procesadores previos que aun no entregaban esta lista.
    cotizaciones_interrumpidas = resultado.get("cotizaciones_interrumpidas_detectadas", [])
    if not all(isinstance(x, list) for x in (
        postventas, consultas, cotizaciones_interrumpidas,
    )):
        return {"estado": "bloqueado", "motivo": "listas_invalidas"}
    lista = []
    vistos = set()
    for c in postventas + consultas + cotizaciones_interrumpidas:
        if not isinstance(c, dict):
            return {"estado": "bloqueado", "motivo": "caso_invalido"}
        fecha = c.get("start_timestamp")
        if type(fecha) is not int or fecha < cfg["inicio"]:
            continue
        if cfg["permitido"] and c.get("call_id") != cfg["permitido"]:
            continue
        if not _clasificacion_valida(c, cfg):
            return {"estado": "bloqueado", "motivo": "caso_no_autorizado"}
        # Sin destinatario comercial aprobado, no crear Casos de este tipo
        # en modo definitivo: nunca dejar una oportunidad sin aviso.
        if c["tipo"] == "cotizacion_incompleta" and not cfg["prueba"]:
            from services.sofia.notificaciones_casos_comerciales import _destinatarios
            if not _destinatarios("cotizacion_incompleta", False):
                return {"estado": "bloqueado", "motivo": "comercial_sin_destinatario"}
        from services.sofia.solicitudes_multiples import activa
        clave = (c["call_id"], c["tipo"]) if activa() else c["call_id"]
        if clave in vistos:
            return {"estado": "bloqueado", "motivo": "duplicado_en_lote"}
        vistos.add(clave)
        lista.append(c)
    if not lista:
        return {"estado": "casos_sin_nuevas", "recuento": {"creados": 0, "ya_registrados": 0}}
    try:
        preflight = (diagnosticar or diagnosticar_campos_casos_comerciales)()
    except Exception:
        return {"estado": "bloqueado", "motivo": "metadatos_inconclusos"}
    if not isinstance(preflight, dict) or preflight.get("estado") != "listo":
        return {"estado": "bloqueado", "motivo": "metadatos_casos_no_listos"}
    lista.sort(key=lambda c: (c["start_timestamp"], c["call_id"]))
    escritor = escribir or registrar_caso_comercial
    avisador = notificar
    resultado_mail = {"enviados": 0, "bloqueados": 0, "resultado_incierto": 0}
    recuento = {"creados": 0, "ya_registrados": 0, "bloqueados": 0, "resultado_incierto": 0}
    intentos = 0
    pendientes = 0
    for i, c in enumerate(lista):
        if intentos >= cfg["maximo"]:
            pendientes = len(lista) - i
            break
        try:
            decision = escritor(c, autorizar=True, diagnosticar=lambda: preflight, configuracion=cfg)
            estado = decision.get("estado") if isinstance(decision, dict) else "resultado_incierto"
        except Exception:
            decision = {}
            estado = "resultado_incierto"
        if estado == "ya_registrado":
            recuento["ya_registrados"] += 1
            continue
        intentos += 1
        if estado == "creado":
            recuento["creados"] += 1
            aviso = {}
            try:
                if avisador is None:
                    from services.sofia.notificaciones_casos_comerciales import notificar_caso_comercial_creado
                    aviso = notificar_caso_comercial_creado(decision, c)
                else:
                    aviso = avisador(decision, c)
                estado_mail = aviso.get("estado") if isinstance(aviso, dict) else "resultado_incierto"
            except Exception:
                estado_mail = "resultado_incierto"
            if estado_mail == "enviado":
                resultado_mail["enviados"] += 1
            elif estado_mail == "resultado_incierto":
                resultado_mail["resultado_incierto"] += 1
                logging.getLogger(__name__).warning(
                    "[SOFIA CASOS CORREO] resultado_incierto motivo=%s",
                    _motivo_seguro(aviso),
                )
            elif estado_mail != "desactivado":
                resultado_mail["bloqueados"] += 1
                logging.getLogger(__name__).warning(
                    "[SOFIA CASOS CORREO] bloqueado motivo=%s",
                    _motivo_seguro(aviso),
                )
        elif estado == "resultado_incierto":
            recuento["resultado_incierto"] += 1
            logging.getLogger(__name__).warning(
                "[SOFIA CASOS BLOQUEO] resultado_incierto motivo=%s",
                _motivo_seguro(decision),
            )
            break
        else:
            recuento["bloqueados"] += 1
            logging.getLogger(__name__).warning(
                "[SOFIA CASOS BLOQUEO] bloqueado motivo=%s",
                _motivo_seguro(decision),
            )
    return {"estado": "casos_comerciales_ejecutados", "recuento": recuento,
            "correos": resultado_mail, "pendientes_por_continuar": pendientes}

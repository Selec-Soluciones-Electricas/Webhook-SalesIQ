import hmac
import os
from threading import Lock

from flask import Blueprint, jsonify, request

from services.retell_chat_client import RetellChatClient
from services.sofia_whatsapp_sessions import RetellChatSearch
from services.sofia_whatsapp_conversation import WhatsAppConversation


bp = Blueprint("sofia_whatsapp", __name__)

AGENT_ID = "agent_3870e8d629fa8ac32a77e07f73"

_motor = None
_lock = Lock()


def obtener_motor():
    global _motor

    with _lock:
        if _motor is None:
            client = RetellChatClient()
            _motor = WhatsAppConversation(
                client, AGENT_ID,
                RetellChatSearch(client, AGENT_ID)
            )

    return _motor


@bp.post("/sofia/whatsapp/message")
def mensaje_whatsapp():

    if os.getenv("SOFIA_WHATSAPP_ENABLED", "false").lower() != "true":
        return jsonify({"error": "desactivado"}), 503

    token = os.getenv("SOFIA_WHATSAPP_TOKEN", "")
    recibido = request.headers.get("Authorization", "")

    if len(token) < 32 or not hmac.compare_digest(
        recibido.encode(), ("Bearer " + token).encode()
    ):
        return jsonify({"error": "no_autorizado"}), 401

    if not request.content_length or request.content_length > 16384:
        return jsonify({"error": "payload_invalido"}), 400

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "payload_invalido"}), 400

    conversation_id = data.get("conversation_id")
    message_id = data.get("message_id")
    texto = data.get("text")

    permitido = os.getenv("SOFIA_WHATSAPP_PILOT_CONVERSATION_ID", "")

    if not permitido or conversation_id != permitido:
        return jsonify({"error": "fuera_del_piloto"}), 403

    if not all(
        isinstance(v, str) and v.strip()
        for v in (conversation_id, message_id, texto)
    ):
        return jsonify({"error": "datos_incompletos"}), 400

    try:
        resultado = obtener_motor().responder(
            conversation_id, message_id, texto
        )
    except Exception:
        return jsonify({"error": "respuesta_no_confirmada"}), 503

    return jsonify({
        "action": "reply",
        "replies": [resultado["respuesta"]],
    })


@bp.post("/cron/sofia/whatsapp")
def cron_whatsapp():
    from utils.security import cron_autorizado
    # No admitir secretos en la URL para esta nueva ruta.
    if not request.headers.get("X-Cron-Secret") or not cron_autorizado():
        return jsonify({"error": "no_autorizado"}), 401
    from services.sofia_whatsapp_produccion import procesar_whatsapp
    resultado = procesar_whatsapp(
        autorizar=True,
        permitir_alta=request.headers.get("X-Sofia-Whatsapp-Operation") == "create",
    )
    return jsonify(resultado), 200 if resultado["estado"] in ("procesado", "desactivado") else 409


@bp.post("/cron/sofia/whatsapp/recovery")
def cron_whatsapp_recovery():
    """Ruta separada del cron telefónico y del alta comercial manual."""
    from utils.security import cron_autorizado
    if not request.headers.get("X-Cron-Secret") or not cron_autorizado():
        return jsonify({"error": "no_autorizado"}), 401
    if request.headers.get("X-Sofia-Whatsapp-Operation"):
        return jsonify({"error": "solo_lectura"}), 400
    from services.sofia_whatsapp_recovery import recuperar_whatsapp
    resultado = recuperar_whatsapp(autorizar=True)
    return jsonify(resultado), 409 if resultado["estado"] == "bloqueado" else 200

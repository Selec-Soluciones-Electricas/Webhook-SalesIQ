import re


class WhatsAppIdentityError(ValueError):
    pass


def validar_conversation_id(value):
    if not isinstance(value, str):
        raise WhatsAppIdentityError("ID de conversacion invalido")

    value = value.strip()

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise WhatsAppIdentityError("ID de conversacion invalido")

    return value


def obtener_conversation_id(payload):
    if not isinstance(payload, dict):
        raise WhatsAppIdentityError("Payload invalido")

    visitor = payload.get("visitor")

    if not isinstance(visitor, dict):
        raise WhatsAppIdentityError("Visitor invalido")

    return validar_conversation_id(
        visitor.get("active_conversation_id")
    )


def crear_metadata(conversation_id):
    return {
        "channel": "whatsapp",
        "source": "salesiq",
        "salesiq_conversation_id": validar_conversation_id(
            conversation_id
        ),
    }


def corresponde_conversacion(chat, conversation_id, agent_id):
    esperado = crear_metadata(conversation_id)

    if not isinstance(chat, dict):
        return False

    if not agent_id or chat.get("agent_id") != agent_id:
        return False

    metadata = chat.get("metadata")

    if not isinstance(metadata, dict):
        return False

    return all(
        metadata.get(key) == value
        for key, value in esperado.items()
    )

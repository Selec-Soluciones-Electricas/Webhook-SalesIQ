from services.sofia_whatsapp_identity import (
    crear_metadata,
    corresponde_conversacion,
)


class SessionRecoveryError(Exception):
    pass


class WhatsAppSessionManager:

    def __init__(self, client, agent_id, buscar_chats):
        self.client = client
        self.agent_id = agent_id
        self.buscar_chats = buscar_chats

    def recuperar(self, conversation_id):
        metadata = crear_metadata(conversation_id)

        try:
            chats = self.buscar_chats(metadata)
        except Exception:
            raise SessionRecoveryError(
                "Busqueda no confirmada"
            ) from None

        if not isinstance(chats, list):
            raise SessionRecoveryError(
                "Resultado de busqueda invalido"
            )

        if any(not isinstance(chat, dict) for chat in chats):
            raise SessionRecoveryError(
                "Registro de conversacion invalido"
            )

        coincidencias = [
            chat for chat in chats
            if corresponde_conversacion(
                chat, conversation_id, self.agent_id
            )
        ]

        if len(coincidencias) > 1:
            raise SessionRecoveryError(
                "Multiples conversaciones asociadas"
            )

        if not coincidencias:
            return None

        chat = coincidencias[0]

        if not isinstance(chat.get("chat_id"), str):
            raise SessionRecoveryError(
                "Chat recuperado sin identificador valido"
            )

        if not chat["chat_id"].strip():
            raise SessionRecoveryError(
                "Identificador de chat vacio"
            )

        return chat

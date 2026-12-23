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


class RetellChatSearch:

    def __init__(self, client, agent_id):
        self.client = client
        self.agent_id = agent_id

    def __call__(self, metadata):
        coincidencias = []
        vistos = set()
        cursores = set()
        cursor = None

        for _ in range(100):
            payload = {
                "filter_criteria": {
                    "agent": [
                        {"agent_id": self.agent_id}
                    ]
                },
                "limit": 100,
                "sort_order": "descending",
            }

            if cursor:
                payload["pagination_key"] = cursor

            data = self.client.request(
                "POST", "/v3/list-chats", payload
            )

            items = data.get("items")
            has_more = data.get("has_more")

            if not isinstance(items, list) or type(has_more) is not bool:
                raise SessionRecoveryError("Listado invalido")

            for chat in items:
                if not isinstance(chat, dict):
                    raise SessionRecoveryError("Registro invalido")

                chat_id = chat.get("chat_id")

                if not isinstance(chat_id, str) or not chat_id:
                    raise SessionRecoveryError("Chat ID invalido")

                if chat.get("agent_id") != self.agent_id:
                    raise SessionRecoveryError("Agente inesperado")

                if chat_id in vistos:
                    raise SessionRecoveryError("Duplicado en paginacion")

                vistos.add(chat_id)

                datos = chat.get("metadata")

                if isinstance(datos, dict) and all(
                    datos.get(k) == v for k, v in metadata.items()
                ):
                    coincidencias.append(chat)

            if not has_more:
                return coincidencias

            cursor = data.get("pagination_key")

            if not cursor or cursor in cursores:
                raise SessionRecoveryError("Paginacion inconclusa")

            cursores.add(cursor)

        raise SessionRecoveryError("Limite de paginacion alcanzado")

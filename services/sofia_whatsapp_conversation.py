import hashlib
from threading import RLock

from services.sofia_whatsapp_identity import (
    crear_metadata,
    corresponde_conversacion,
    validar_conversation_id,
)
from services.sofia_whatsapp_sessions import (
    WhatsAppSessionManager,
    SessionRecoveryError,
)


class WhatsAppConversation:

    def __init__(self, client, agent_id, buscar):
        self.client = client
        self.agent_id = agent_id
        self.manager = WhatsAppSessionManager(client, agent_id, buscar)
        self.locks = [RLock() for _ in range(64)]
        self.conocidos = {}
        self.inciertos = set()

    def responder(self, conversation_id, message_id, texto):
        conversation_id = validar_conversation_id(conversation_id)

        if not isinstance(message_id, str) or not message_id.strip():
            raise ValueError("Message ID obligatorio")

        if not isinstance(texto, str) or not texto.strip():
            raise ValueError("Mensaje vacio")

        clave = hashlib.sha256(
            (conversation_id + "|" + message_id).encode()
        ).hexdigest()

        lock = self.locks[hash(conversation_id) % len(self.locks)]

        with lock:
            conocido = self.conocidos.get(conversation_id)

            if conocido:
                chat = self.client.get_chat(conocido)
            else:
                chat = self.manager.recuperar(conversation_id)

            if chat is None:
                if conversation_id in self.inciertos:
                    raise SessionRecoveryError("Creacion anterior incierta")

                self.inciertos.add(conversation_id)

                creado = self.client.create_chat(
                    self.agent_id,
                    crear_metadata(conversation_id)
                )

                chat = self.client.get_chat(creado["chat_id"])

            if not corresponde_conversacion(
                chat, conversation_id, self.agent_id
            ):
                raise SessionRecoveryError("Identidad no verificada")

            if chat.get("chat_status") != "ongoing":
                raise SessionRecoveryError("Conversacion finalizada")

            chat_id = chat["chat_id"]

            self.conocidos[conversation_id] = chat_id
            self.inciertos.discard(conversation_id)

            respuesta = self.client.request(
                "POST",
                "/create-chat-completion",
                {
                    "chat_id": chat_id,
                    "content": texto,
                    "idempotency_key": clave,
                }
            )

            items = respuesta.get("messages")

            if not isinstance(items, list):
                raise SessionRecoveryError("Respuesta invalida")

            mensajes = [
                m["content"] for m in items
                if isinstance(m, dict)
                and m.get("role") == "agent"
                and isinstance(m.get("content"), str)
                and m["content"].strip()
            ]

            if not mensajes:
                raise SessionRecoveryError("Respuesta sin texto")

            return {
                "chat_id": chat_id,
                "respuesta": chr(10).join(mensajes),
            }

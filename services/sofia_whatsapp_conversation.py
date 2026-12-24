import hashlib
import re
import time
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
        self.cierres_intentados = set()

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
            if conversation_id in self.cierres_intentados:
                raise SessionRecoveryError("Cierre solicitado")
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

    def finalizar(self, conversation_id, end_ms, cutoff_ms, fijado=""):
        """Cierre de una conversación existente, nunca crea un chat.
        Comparte el mismo lock de responder. Tras un PATCH incierto
        se consulta el estado, sin repetirlo dentro de este proceso.
        """
        conversation_id = validar_conversation_id(conversation_id)
        ahora = int(time.time() * 1000)
        if (type(end_ms) is not int or type(cutoff_ms) is not int
                or not 10**12 <= cutoff_ms <= end_ms <= ahora
                or (fijado and not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", fijado))):
            raise SessionRecoveryError("Fecha o chat no autorizado")

        def estado(valor, motivo, **extra):
            return {"estado": valor, "motivo": motivo, **extra}

        lock = self.locks[hash(conversation_id) % len(self.locks)]
        with lock:
            conocido = self.conocidos.get(conversation_id)
            listado = (self.client.get_chat(conocido) if conocido
                       else self.manager.recuperar(conversation_id))
            if listado is None:
                return estado("pendiente", "chat_no_encontrado")
            cid = listado.get("chat_id")
            if (not isinstance(cid, str) or not re.fullmatch(r"chat_[A-Za-z0-9_-]{1,123}", cid)
                    or (fijado and fijado != cid) or (conocido and conocido != cid)):
                raise SessionRecoveryError("Chat no autorizado")

            def verificar(chat):
                if (not corresponde_conversacion(chat, conversation_id, self.agent_id)
                        or chat.get("chat_id") != cid
                        or type(chat.get("start_timestamp")) is not int
                        or not cutoff_ms <= chat["start_timestamp"] <= end_ms):
                    raise SessionRecoveryError("Identidad o ventana no verificada")

            chat = self.client.get_chat(cid)
            verificar(chat)
            if chat.get("chat_status") == "ended":
                self.cierres_intentados.add(conversation_id)
                return estado("finalizado", "ya_finalizado", chat_id=cid)
            if chat.get("chat_status") != "ongoing":
                return estado("revision", "estado_no_procesable")
            if conversation_id in self.cierres_intentados:
                return estado("revision", "cierre_anterior_no_confirmado", chat_id=cid)
            self.cierres_intentados.add(conversation_id)
            self.conocidos[conversation_id] = cid
            try:
                self.client.end_chat(cid)
            except Exception:
                # Incluso si la respuesta falló, confirmar por GET.
                pass
            try:
                confirmado = self.client.get_chat(cid)
                verificar(confirmado)
                if confirmado.get("chat_status") == "ended":
                    return estado("finalizado", "cierre_confirmado", chat_id=cid)
            except Exception:
                pass
            return estado("revision", "cierre_no_confirmado", chat_id=cid)

import os

import requests


class RetellChatError(Exception):
    pass


class RetellChatClient:
    BASE_URL = "https://api.retellai.com"

    def __init__(self, api_key=None, transport=None):
        self.api_key = api_key or os.getenv("RETELL_API_KEY")
        if not self.api_key:
            raise RetellChatError("API Key no configurada")

        self.transport = transport or requests.Session()

    def request(self, method, path, payload=None):
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Content-Type": "application/json",
        }

        try:
            response = self.transport.request(
                method,
                self.BASE_URL + path,
                headers=headers,
                json=payload,
                timeout=(5, 25),
                allow_redirects=False,
            )
        except requests.RequestException:
            raise RetellChatError(
                "Error de transporte: resultado no confirmado"
            ) from None

        if not 200 <= response.status_code < 300:
            raise RetellChatError(
                f"Retell HTTP {response.status_code}"
            )

        if response.status_code == 204:
            return {}

        try:
            data = response.json()
        except ValueError:
            raise RetellChatError(
                "Respuesta JSON invalida"
            ) from None

        if not isinstance(data, dict):
            raise RetellChatError(
                "Formato de respuesta inesperado"
            )

        return data


    @staticmethod
    def _identifier(value):
        import re

        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,200}", value
        ):
            raise RetellChatError("Identificador invalido")

        return value

    def create_chat(self, agent_id, metadata=None):
        payload = {
            "agent_id": self._identifier(agent_id),
        }

        if metadata is not None:
            if not isinstance(metadata, dict):
                raise RetellChatError("Metadata invalida")
            payload["metadata"] = metadata

        data = self.request("POST", "/create-chat", payload)
        self._identifier(data.get("chat_id"))

        return data

    def send_message(self, chat_id, content):
        chat_id = self._identifier(chat_id)

        if not isinstance(content, str) or not content.strip():
            raise RetellChatError("Mensaje vacio o invalido")

        return self.request(
            "POST",
            "/create-chat-completion",
            {
                "chat_id": chat_id,
                "content": content,
            },
        )

    def get_chat(self, chat_id):
        return self.request(
            "GET",
            "/get-chat/" + self._identifier(chat_id),
        )

    def end_chat(self, chat_id):
        return self.request(
            "PATCH",
            "/end-chat/" + self._identifier(chat_id),
        )

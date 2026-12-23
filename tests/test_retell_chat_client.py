import unittest
from unittest.mock import Mock

import requests

from services.retell_chat_client import (
    RetellChatClient,
    RetellChatError,
)


class TestRetellChatClient(unittest.TestCase):

    def setUp(self):
        self.transport = Mock()
        self.response = Mock()
        self.response.status_code = 200
        self.response.json.return_value = {
            "chat_id": "chat_prueba"
        }
        self.transport.request.return_value = self.response

        self.client = RetellChatClient(
            api_key="clave_ficticia",
            transport=self.transport,
        )

    def test_create_chat(self):
        result = self.client.create_chat(
            "agent_prueba",
            {"channel": "whatsapp"},
        )
        self.assertEqual(result["chat_id"], "chat_prueba")
        args, kwargs = self.transport.request.call_args
        self.assertEqual(args[0], "POST")
        self.assertTrue(args[1].endswith("/create-chat"))
        self.assertEqual(kwargs["json"]["agent_id"], "agent_prueba")
        self.assertEqual(kwargs["json"]["metadata"]["channel"], "whatsapp")

    def test_send_message(self):
        self.client.send_message("chat_prueba", "Hola")
        args, kwargs = self.transport.request.call_args
        self.assertEqual(args[0], "POST")
        self.assertTrue(args[1].endswith("/create-chat-completion"))
        self.assertEqual(kwargs["json"]["content"], "Hola")
        self.assertEqual(kwargs["json"]["chat_id"], "chat_prueba")

    def test_get_chat(self):
        self.client.get_chat("chat_prueba")
        args, kwargs = self.transport.request.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].endswith("/get-chat/chat_prueba"))

    def test_end_chat(self):
        self.client.end_chat("chat_prueba")
        args, kwargs = self.transport.request.call_args
        self.assertEqual(args[0], "PATCH")
        self.assertTrue(args[1].endswith("/end-chat/chat_prueba"))

    def test_empty_message(self):
        with self.assertRaises(RetellChatError):
            self.client.send_message("chat_prueba", " ")
        self.transport.request.assert_not_called()

    def test_invalid_identifier(self):
        with self.assertRaises(RetellChatError):
            self.client.get_chat("../invalido")
        self.transport.request.assert_not_called()

    def test_http_errors(self):
        for status in (400, 401, 403, 404, 429, 500, 503):
            with self.subTest(status=status):
                self.response.status_code = status
                with self.assertRaises(RetellChatError):
                    self.client.get_chat("chat_prueba")

    def test_timeout_no_retry(self):
        self.transport.request.side_effect = requests.Timeout()
        with self.assertRaises(RetellChatError):
            self.client.send_message("chat_prueba", "Hola")
        self.transport.request.assert_called_once()

    def test_invalid_json(self):
        self.response.json.side_effect = ValueError()
        with self.assertRaises(RetellChatError):
            self.client.get_chat("chat_prueba")

    def test_missing_chat_id(self):
        self.response.json.return_value = {}
        with self.assertRaises(RetellChatError):
            self.client.create_chat("agent_prueba")

    def test_security(self):
        self.client.get_chat("chat_prueba")
        _, kwargs = self.transport.request.call_args
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], (5, 25))
        self.assertEqual(
            kwargs["headers"]["Authorization"],
            "Bearer clave_ficticia",
        )

    def test_empty_response(self):
        self.response.status_code = 204
        self.assertEqual(self.client.end_chat("chat_prueba"), {})

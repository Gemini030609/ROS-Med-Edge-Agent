"""Verify that Web microphone control requires the active controller."""

import unittest
from types import SimpleNamespace

from med_agent import web_ui_node as web


class MicrophoneControlTests(unittest.TestCase):
    def setUp(self):
        self.original = web.web_ui_node
        self.commands = []
        self.renewed = []
        web.web_ui_node = SimpleNamespace(
            password="test-password",
            ip_whitelist=[],
            require_control=lambda cid: cid == "owner",
            control=SimpleNamespace(renew=self.renewed.append),
            set_microphone_muted=self.commands.append,
            set_tts_volume=self.commands.append,
        )
        self.client = web.app.test_client()

    def tearDown(self):
        web.web_ui_node = self.original

    def test_auth_control_validation_and_dispatch(self):
        path = "/api/microphone/mute"
        self.assertEqual(self.client.post(path, json={"client_id": "owner", "muted": True}).status_code, 401)
        with self.client.session_transaction() as session:
            session["authenticated"] = True
        self.assertEqual(self.client.post(path, json={"client_id": "other", "muted": True}).status_code, 403)
        self.assertEqual(self.client.post(path, json={"client_id": "owner", "muted": "yes"}).status_code, 400)
        self.assertEqual(self.commands, [])
        response = self.client.post(path, json={"client_id": "owner", "muted": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["requested_muted"], True)
        self.assertEqual(self.client.post(path, json={"client_id": "owner", "muted": False}).status_code, 200)
        self.assertEqual(self.commands, [True, False])
        self.assertEqual(self.renewed, ["owner", "owner"])

    def test_volume_requires_auth_control_and_integer_range(self):
        path = "/api/tts/volume"
        self.assertEqual(self.client.post(path, json={"client_id": "owner", "percent": 40}).status_code, 401)
        with self.client.session_transaction() as session:
            session["authenticated"] = True
        self.assertEqual(self.client.post(path, json={"client_id": "other", "percent": 40}).status_code, 403)
        for invalid in (True, -1, 101, 40.5, "40"):
            self.assertEqual(self.client.post(path, json={"client_id": "owner", "percent": invalid}).status_code, 400)
        self.assertEqual(self.commands, [])
        response = self.client.post(path, json={"client_id": "owner", "percent": 40})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.commands, [40])


if __name__ == "__main__":
    unittest.main()

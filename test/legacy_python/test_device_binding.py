"""A display binding belongs to the client that registered it."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.device_registry import DeviceRegistry


class DeviceBindingTests(unittest.TestCase):
    def test_registration_and_socket_binding_require_token(self):
        registry = DeviceRegistry()
        device = registry.register("display-1", "kiosk", "home")
        self.assertNotIn("binding_token", registry.get("display-1"))
        self.assertNotIn("binding_token", registry.summary()["devices"][0])
        self.assertFalse(registry.bind_sid("display-1", "intruder"))
        self.assertEqual(registry.heartbeat("display-1")["reason"], "invalid_device_token")
        with self.assertRaises(ValueError):
            registry.register("display-1", "kiosk", "clinic")
        self.assertTrue(registry.bind_sid("display-1", "owner", device["binding_token"]))
        self.assertFalse(registry.unregister("display-1", sid="intruder"))
        self.assertEqual(registry.get("display-1")["sid"], "owner")

    def test_reconnect_keeps_token_and_old_socket_cannot_remove_new_binding(self):
        registry = DeviceRegistry()
        first = registry.register("display-1", "kiosk", "home")
        self.assertTrue(registry.bind_sid("display-1", "old", first["binding_token"]))
        second = registry.register("display-1", "kiosk", "home",
                                   token=first["binding_token"])
        self.assertEqual(second["binding_token"], first["binding_token"])
        self.assertTrue(registry.bind_sid("display-1", "new", second["binding_token"]))
        self.assertFalse(registry.unregister("display-1", sid="old"))
        self.assertEqual(registry.get("display-1")["sid"], "new")
        self.assertTrue(registry.unregister("display-1", sid="new"))


if __name__ == "__main__":
    unittest.main()

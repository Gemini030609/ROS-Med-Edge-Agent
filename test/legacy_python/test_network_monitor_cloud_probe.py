"""Cloud reachability is measured against the configured provider endpoint."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.edge_adaptive import NetworkMonitor


class NetworkMonitorCloudProbeTests(unittest.TestCase):
    def test_starts_offline_until_a_probe_succeeds(self):
        monitor = NetworkMonitor(probe_url="https://api.deepseek.com/v1")
        self.assertFalse(monitor.is_online())
        self.assertEqual(monitor.get_network_quality(), "offline")

    def test_api_path_error_still_proves_endpoint_reachable(self):
        monitor = NetworkMonitor(probe_url="https://api.deepseek.com/v1")
        with patch("utils.edge_adaptive.urllib.request.urlopen") as open_url:
            open_url.side_effect = HTTPError(
                monitor.probe_url, 404, "not found", None, None)
            monitor._probe()
            request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, monitor.probe_url)
        self.assertEqual(request.get_method(), "HEAD")
        self.assertTrue(monitor.is_online())

    def test_transport_or_provider_failure_returns_offline(self):
        monitor = NetworkMonitor()
        for error in (URLError("no route"), HTTPError(
                monitor.probe_url, 503, "unavailable", None, None)):
            with self.subTest(error=type(error).__name__):
                with patch("utils.edge_adaptive.urllib.request.urlopen",
                           side_effect=error):
                    monitor._probe()
                self.assertFalse(monitor.is_online())
                self.assertEqual(monitor.get_network_quality(), "offline")

    def test_changing_provider_invalidates_old_reachability(self):
        monitor = NetworkMonitor()
        monitor._online = True
        monitor.set_probe_url("http://127.0.0.1:18080/v1")
        self.assertEqual(monitor.probe_url, "http://127.0.0.1:18080/v1")
        self.assertFalse(monitor.is_online())
        with self.assertRaises(ValueError):
            monitor.set_probe_url("file:///tmp/not-a-cloud")


if __name__ == "__main__":
    unittest.main()

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import importlib.util
from pathlib import Path
from threading import Thread
import sys
import unittest
from unittest.mock import ANY, Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "node-admin.py"
sys.path.insert(0, str(SOURCE.parent))
SPEC = importlib.util.spec_from_file_location("node_admin", SOURCE)
admin = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admin)


class AdminAccessTest(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), admin.Handler)
        self.port = server.server_port
        server.host = f"127.0.0.1:{self.port}"
        self.origin = server.origin = f"http://{server.host}"
        self.operator = server.operator = Mock()
        server.authorization = b"Bearer fixture"
        self.auth = {"Authorization": "Bearer fixture"}
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, method, path, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()

    def test_stats_and_diagnostics_require_local_authorization(self):
        self.operator.snapshot.return_value = {"services": {}}
        self.assertEqual(self.request("GET", "/api/status"), 401)
        self.assertEqual(self.request("GET", "/api/diagnostics"), 401)
        self.assertEqual(self.request("GET", "/api/status", {**self.auth, "Host": "other.test"}), 403)
        self.operator.snapshot.assert_not_called()
        self.operator.diagnostics.assert_not_called()
        self.assertEqual(self.request("GET", "/api/status", self.auth), 200)

    def test_network_audit_requires_local_authorization(self):
        self.operator.network.return_value = {"scope": "loopback"}
        self.assertEqual(self.request("GET", "/api/network"), 401)
        self.assertEqual(self.request("GET", "/api/network", {**self.auth, "Origin": "https://other.test"}), 403)
        self.operator.network.assert_not_called()
        self.assertEqual(self.request("GET", "/api/network", self.auth), 200)
        self.operator.network.assert_called_once_with()

    def test_restart_requires_origin_authorization_and_known_service(self):
        headers = {**self.auth, "Origin": self.origin}
        gateway = "/api/restart/gateway"
        self.assertEqual(self.request("POST", gateway, self.auth), 403)
        self.assertEqual(self.request("POST", gateway, {"Origin": self.origin}), 401)
        self.assertEqual(self.request("POST", "/api/restart/unrelated", headers), 404)
        self.operator.restart.assert_not_called()
        self.assertEqual(self.request("POST", gateway, headers), 204)
        self.operator.restart.assert_called_once_with("gateway")


class RestartScopeTest(unittest.TestCase):
    def test_shared_network_owner_cannot_restart_on_its_own(self):
        operator = admin.Operator(["docker", "compose"])
        containers = {
            "wildbloom": {"state": "running", "network": "bridge", "id": "storage", "name": "/storage"},
            "spry": {"state": "running", "network": "container:storage", "id": "room", "name": "/room"},
        }
        with patch.object(operator, "containers", return_value=containers), patch.object(admin, "command") as run:
            with self.assertRaises(admin.AdminError) as refusal:
                operator.restart("wildbloom")
            self.assertEqual(refusal.exception.status, 409)
            run.assert_not_called()
            operator.restart("spry")
            run.assert_called_once_with("docker", "container", "restart", "room", timeout=45, pass_fds=(ANY,))

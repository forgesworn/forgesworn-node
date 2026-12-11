"""Exercise public verification through a disposable HTTPS gateway on loopback."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("standalone_setup", ROOT / "bin" / "setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)
HOST = "rooms.example.test"
KEY = "ab" * 32


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(401 if self.path == "/node/v1/claim" else 404)

    def do_GET(self):
        self.server.requests.append((self.headers["Host"], self.path))
        if self.path == "/node/v1/info":
            self.reply(200, self.server.profile)
        elif self.path == "/node/v1/status":
            self.reply(403 if self.server.link_home else 200, {"ready": True})
        elif self.path == "/healthz" and not self.server.link_home:
            self.reply(200)
        elif self.path in ("/events", "/fray/relay"):
            key = self.headers["Sec-WebSocket-Key"]
            self.server.nonces.append(key)
            accept = base64.b64encode(hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()).decode()
            self.send_response(101)
            for name, value in {"Connection": "keep-alive, UpGrade", "Upgrade": "WebSocket",
                                "Sec-WebSocket-Accept": accept, **self.server.overrides}.items():
                if value is not None:
                    self.send_header(name, value)
            self.end_headers()
            self.close_connection = True
        else:
            self.reply(404)

    def reply(self, code, payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class VerifyGatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.cert = Path(directory.name) / "ca.pem"
        key = Path(directory.name) / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST}",
                        "-keyout", key, "-out", cls.cert], check=True, capture_output=True)
        server = cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)

    def setUp(self):
        self.server.profile = {
            "profile": "kithmoot-node/1", "origin": f"https://{HOST}", "relay": f"wss://{HOST}/events",
            "calls": "relay-only", "files": "off", "serviceKey": KEY,
        }
        self.server.link_home = False
        self.server.requests = []
        self.server.nonces = []
        self.server.overrides = {}

    def check(self, *flags, saved=None, target=HOST, direct="127.0.0.1"):
        # Change only the fixture's port. Keep TLS/SNI, HTTP and WebSocket handling real.
        request = setup.request

        def local_request(host, port, path, **kwargs):
            self.assertEqual(port, 443)
            self.assertEqual(kwargs["connect_host"], direct)
            return request(host, self.server.server_port, path, **kwargs)

        args = ["setup.py", "verify", "--public-host", target, "--public-ip", direct,
                "--ca-file", str(self.cert), *flags]
        with mock.patch.object(sys, "argv", args), mock.patch.object(setup, "read_env", return_value=saved or {}), \
             mock.patch.object(setup, "request", side_effect=local_request), \
             mock.patch.object(setup, "verify_turn_tls") as turn, \
             mock.patch("sys.stdout", new_callable=io.StringIO) as output, \
             mock.patch("sys.stderr", new_callable=io.StringIO) as errors:
            try:
                setup.main()
            except SystemExit as error:
                return error.code, errors.getvalue()
            if "--fray-relay" not in flags:
                turn.assert_called_once_with(f"turn.{HOST}", self.cert, connect_host=direct)
            return 0, output.getvalue()

    def test_managed_and_link_home_verify_the_saved_identity_even_on_a_new_ip(self):
        for link in (False, True):
            with self.subTest(link=link):
                self.server.link_home = link
                flags = ["--link-home"] if link else []
                code, output = self.check(*flags, "--expected-service-key", KEY.upper())
                self.assertEqual(code, 0, output)
                self.assertIn(KEY, output)
                code, output = self.check(*flags, "--expected-service-key", "cd" * 32)
                self.assertEqual(code, 1, output)
                self.assertIn("does not match", output)

    def test_unpinned_managed_checks_still_require_a_well_formed_identity(self):
        self.server.link_home = True
        self.server.profile.pop("serviceKey")
        for key in (None, "ab", 1, "GG" * 32):
            if key is not None:
                self.server.profile["serviceKey"] = key
            code, output = self.check("--link-home")
            self.assertEqual(code, 1, output)
            self.assertIn("serviceKey", output)

    def test_remote_managed_profile_does_not_inherit_local_link_or_fray_settings(self):
        saved = {"PUBLIC_HOST": "home.example.test", "ROOM_BUNDLE_SHA256": "ab" * 32, "ROOM_LINK_HOME": "true",
                 "FRAY_RELAY": "true", "WINTER_GRID_RELAY": "true", "SPRY_LOCAL_TEST": "true"}
        code, output = self.check("--managed", saved=saved)
        self.assertEqual(code, 0, output)
        paths = [path for _, path in self.server.requests]
        self.assertIn("/healthz", paths)
        self.assertNotIn("/fray/relay", paths)

    def test_dual_stack_profiles_must_have_the_same_identity(self):
        request = setup.request

        def local_request(host, port, path, **kwargs):
            if kwargs["connect_host"] == "::1":
                self.server.profile["serviceKey"] = "cd" * 32
            kwargs["connect_host"] = "127.0.0.1"
            return request(host, self.server.server_port, path, **kwargs)

        with mock.patch.object(setup, "request", side_effect=local_request), \
             mock.patch.object(setup, "verify_turn_tls"), mock.patch("sys.stdout", new_callable=io.StringIO), \
             self.assertRaisesRegex(RuntimeError, "does not match"):
            setup.verify({"PUBLIC_HOST": HOST, "PUBLIC_IP": "127.0.0.1", "PUBLIC_IPV6": "::1",
                          "SPRY_LOCAL_TEST": "true"}, ca_file=self.cert, managed=True)

    def test_fray_and_managed_wok_require_fresh_matching_handshakes(self):
        for flag in ("--fray-relay", "--managed"):
            self.server.overrides = {}
            code, output = self.check(flag)
            self.assertEqual(code, 0, output)
            for header, value in (("Sec-WebSocket-Accept", None), ("Sec-WebSocket-Accept", "stale"),
                                  ("Upgrade", "http"), ("Connection", "close"),
                                  ("Sec-WebSocket-Protocol", "unsolicited"),
                                  ("Sec-WebSocket-Extensions", "permessage-deflate")):
                with self.subTest(flag=flag, header=header, value=value):
                    self.server.overrides = {header: value}
                    code, output = self.check(flag)
                    self.assertEqual(code, 1, output)
                    self.assertIn("WebSocket", output)
        self.assertEqual(len(set(self.server.nonces)), len(self.server.nonces))
        self.assertTrue(all(len(base64.b64decode(key, validate=True)) == 16 for key in self.server.nonces))

    def test_fray_roundtrip_requires_explicit_opt_in_and_a_successful_handshake(self):
        with mock.patch.object(setup.subprocess, "run") as run:
            code, output = self.check("--fray-relay")
            self.assertEqual(code, 0, output)
            run.assert_not_called()
            self.server.overrides = {"Sec-WebSocket-Accept": None}
            code, output = self.check("--fray-relay", "--fray-roundtrip")
            self.assertEqual(code, 1, output)
            run.assert_not_called()
            self.server.overrides = {}
            code, output = self.check("--fray-relay", "--fray-roundtrip")
            self.assertEqual(code, 0, output)
            command = list(map(str, run.call_args.args[0]))
            self.assertEqual(command[1:], [str(ROOT / "acceptance/fray.mjs"), "--url", f"wss://{HOST}/fray/relay",
                                           "--ca-file", str(self.cert), "--connect-ip", "127.0.0.1"])
            run.side_effect = subprocess.CalledProcessError(1, command)
            code, output = self.check("--fray-relay", "--fray-roundtrip")
            self.assertEqual(code, 1, output)
            self.assertIn("npm ci --prefix acceptance", output)

    def test_incompatible_flags_rejected_before_network_or_setup(self):
        for args in (["verify", "--expected-service-key", "xx"], ["setup", "--managed"],
                     ["verify", "--fray-relay", "--expected-service-key", KEY],
                     ["verify", "--managed", "--link-home"], ["verify", "--fray-roundtrip"],
                     ["verify", "--fray-roundtrip", "--fray-relay"],
                     ["verify", "--fray-roundtrip", "--public-host", HOST],
                     ["setup", "--fray-relay", "--fray-roundtrip", "--public-host", HOST]):
            with self.subTest(args=args), mock.patch.object(sys, "argv", ["setup.py", *args]), \
                 mock.patch.object(setup, "read_env", return_value={"PUBLIC_HOST": HOST}), \
                 mock.patch.object(setup, "preflight") as preflight, mock.patch.object(setup, "verify") as verify, \
                 mock.patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as error:
                setup.main()
            self.assertEqual(error.exception.code, 2)
            preflight.assert_not_called()
            verify.assert_not_called()

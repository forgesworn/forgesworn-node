import base64
import hashlib
import http.client
import http.server
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import sys
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("node_admin", ROOT / "bin/node-admin.py")
admin = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admin)
HOST = "rooms.example.test"
PROFILE = {"profile": "kithmoot-node/1", "origin": f"https://{HOST}", "version": "fixture",
           "serviceKey": "ab" * 32}


class LocalLinkStatusTest(unittest.TestCase):
    def test_live_status_projects_only_home_counters_and_rejects_stale_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory, "status.sock"))
            report = {"role": "home", "peerConnected": True, "activeStreams": 4, "maxStreams": 8,
                      "refusedCapacity": 2, "setupFailures": 1, "private": "discarded"}
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(path)
                listener.listen()
                def reply():
                    with listener.accept()[0] as client:
                        client.sendall(json.dumps(report).encode())
                for role in ("home", "edge"):
                    report["role"] = role
                    worker = threading.Thread(target=reply)
                    worker.start()
                    observed = admin.link_status(path)
                    worker.join()
                    if role == "edge":
                        self.assertIsNone(observed)
                    else:
                        self.assertEqual(observed, {k: v for k, v in report.items() if k not in ("private", "role")})
            self.assertIsNone(admin.optional(admin.link_status, path))

    def served(self, report):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory, "status.sock"))
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(path)
                listener.listen()
                def reply():
                    with listener.accept()[0] as client:
                        client.sendall(json.dumps(report).encode())
                worker = threading.Thread(target=reply)
                worker.start()
                try:
                    return admin.link_status(path)
                finally:
                    worker.join()

    def test_connect_failures_are_projected_and_checked(self):
        base = {"role": "home", "peerConnected": False, "activeStreams": 0, "maxStreams": 8,
                "refusedCapacity": 0, "setupFailures": 0}
        for failures, reason in ((0, None), (3, "timeout"), (1, "relay")):
            with self.subTest(reason=reason):
                observed = self.served({**base, "connectFailures": failures, "lastConnectFailure": reason})
                self.assertEqual(observed, {**{k: v for k, v in base.items() if k != "role"},
                                            "connectFailures": failures, "lastConnectFailure": reason})
        for failures, reason in ((-1, None), ("2", None), (True, None), (1, 7), (1, "<b>x</b>"),
                                 (1, "x" * 33)):
            with self.subTest(failures=failures, reason=reason):
                self.assertIsNone(self.served({**base, "connectFailures": failures,
                                               "lastConnectFailure": reason}))


class HttpProfile(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ready": True} if self.path == "/node/v1/status" else PROFILE).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def binding_reply(packet):
    if len(packet) != 20 or packet[:4] != b"\0\1\0\0":
        return b""
    attribute = struct.pack("!HHBBHI", 0x20, 8, 0, 1, 1234, 0x7f000001)
    return struct.pack("!HH", 0x101, len(attribute)) + packet[4:] + attribute


class StunDatagram(socketserver.BaseRequestHandler):
    def handle(self):
        packet, listener = self.request
        listener.sendto(binding_reply(packet), self.client_address)


class StunTcp(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(binding_reply(self.rfile.read(20)))


class GatewayServer(socketserver.ThreadingTCPServer):
    request_queue_size = 32


class Gateway(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(4)
        if self.server.require_proxy:
            header = b""
            while not header.endswith(b"\r\n") and len(header) < 108:
                byte = self.request.recv(1)
                if not byte:
                    return
                header += byte
            source_port = self.client_address[1]
            expected = f"PROXY TCP4 127.0.0.1 127.0.0.1 {source_port} {self.server.server_address[1]}\r\n"
            if header != expected.encode():
                return
        with self.server.context.wrap_socket(self.request, server_side=True) as conn:
            with conn.makefile("rb") as stream:
                if conn.sni == "turn." + HOST or self.server.turn_only:
                    conn.sendall(binding_reply(stream.read(20)))
                    return
                headers = stream.readline().split()
                if not headers:
                    return
                fields = http.client.parse_headers(stream)
                stream.read(int(fields.get("Content-Length", 0)))
                if conn.sni != HOST or fields["Host"] != HOST:
                    return
                if headers[1] == b"/events" and fields["Upgrade"] == "websocket":
                    accept = base64.b64encode(hashlib.sha1(
                        (fields["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
                    ).digest())
                    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\n"
                                 b"Upgrade: websocket\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                    return
                body = json.dumps(self.server.profile).encode()
                code = b"200 OK" if headers[1] == b"/node/v1/info" else b"404 Not Found"
                conn.sendall(b"HTTP/1.1 " + code + b"\r\nContent-Type: application/json\r\nConnection: close\r\n"
                             + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)


class GatewayProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = tempfile.TemporaryDirectory()
        cls.addClassCleanup(files.cleanup)
        cls.cert = Path(files.name, "cert.pem")
        key = Path(files.name, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST},DNS:turn.{HOST}",
                        "-keyout", key, "-out", cls.cert], check=True, capture_output=True)
        cls.backend = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HttpProfile)
        cls.gateway = GatewayServer(("127.0.0.1", 0), Gateway)
        cls.gateway.turn_only = False
        cls.turn_tls = GatewayServer(("127.0.0.1", 0), Gateway)
        cls.turn_tls.turn_only = True
        cls.turn_tls.require_proxy = False
        cls.turn_tcp = GatewayServer(("127.0.0.1", 0), StunTcp)
        cls.turn_udp = socketserver.ThreadingUDPServer(cls.turn_tcp.server_address, StunDatagram)
        cls.gateway.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.gateway.context.load_cert_chain(cls.cert, key)
        cls.gateway.context.set_servername_callback(lambda sock, name, _: setattr(sock, "sni", name))
        cls.turn_tls.context = cls.gateway.context
        for server in (cls.gateway, cls.backend, cls.turn_tls, cls.turn_tcp, cls.turn_udp):
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(thread.join)
            cls.addClassCleanup(server.shutdown)

    def probe(self, name, link, profile=None, dns=None, ipv6=None):
        self.gateway.profile = profile or PROFILE
        self.gateway.require_proxy = link
        config = {"host": HOST, "certificate": str(self.cert), "deskPort": self.backend.server_port,
                  "relayIp": "127.0.0.1", "turnPorts": {"udpTcp": self.turn_tcp.server_address[1],
                                                       "tls": self.turn_tls.server_address[1]}}
        if ipv6:
            config["publicIpv6"] = ipv6
        script = ""
        if dns is not None:
            script = f"""
import resolver from 'node:dns/promises'
import {{ syncBuiltinESMExports }} from 'node:module'
const records = {json.dumps(dns)}
resolver.lookup = async host => records[host]
syncBuiltinESMExports()
"""
        script += (ROOT / "admin/gateway-transport.mjs").read_text() + f"""
const configuration = {json.dumps(config)}
const {{ gatewayRequest, linkTls, directTurnTls }} = await gatewayTransport(configuration, {json.dumps(link)}, {self.gateway.server_address[1]})
""" + (ROOT / "admin" / name).read_text()
        result = subprocess.run(["node", "--input-type=module", "-"], text=True, input=script,
                                capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_unsigned_gateway_probes_in_both_profiles(self):
        for link in (False, True):
            with self.subTest(link=link):
                rows = self.probe("network-status.mjs", link)["surface"]
                self.assertEqual([r.get("status") for r in rows], [200] + [404] * 6)
                self.assertIn("serviceKey", rows[0]["fields"])
                self.assertNotIn(PROFILE["serviceKey"], json.dumps(rows))

    def test_http_identity_websocket_upgrade_and_turn_binding_through_proxy(self):
        checks = self.probe("link-checks.mjs", True)["checks"]
        observed = {c["name"]: c["ok"] for c in checks}
        self.assertTrue(observed["local-supervisor"])
        self.assertTrue(observed[f"STUN-TCP-{self.turn_tcp.server_address[1]}"])
        self.assertTrue(observed[f"STUN-UDP-{self.turn_tcp.server_address[1]}"])
        self.assertTrue(observed[f"STUN-TLS-{self.turn_tls.server_address[1]}"])
        self.assertEqual({k: v for k, v in observed.items() if k.startswith("link-")}, {
            "link-HTTPS-profile-and-identity": True, "link-WSS-upgrade": True, "link-STUN-TLS": True,
        })

    def test_identity_must_match_the_local_node(self):
        checks = self.probe("link-checks.mjs", True, {**PROFILE, "serviceKey": "cd" * 32})["checks"]
        self.assertFalse(next(check["ok"] for check in checks if check["name"] == "link-HTTPS-profile-and-identity"))

    def test_room_aaaa_is_checked_separately_from_both_a_records_and_ipv4_only_turn(self):
        edge = {"address": "127.0.0.1", "family": 4}
        stale = {"address": "192.0.2.1", "family": 4}
        aaaa = {"address": "2001:db8::2", "family": 6}
        for room, turn, configured, v4_ok, v6_ok in (
            ([edge, aaaa], [edge], None, True, None),
            ([aaaa, edge], [edge], "2001:db8:0:0::2", True, True),
            ([edge, aaaa], [edge], "2001:db8::3", True, False),
            ([edge], [edge], "2001:db8::2", True, False),
            ([aaaa], [edge], "2001:db8::2", False, True),
            ([edge, stale, aaaa], [edge], None, False, None),
            ([edge, aaaa], [stale], None, False, None),
            ([edge, aaaa], [edge, aaaa], None, False, None),
        ):
            with self.subTest(room=room, turn=turn, configured=configured):
                report = self.probe("link-checks.mjs", True, dns={HOST: room, "turn." + HOST: turn}, ipv6=configured)
                checks = {item["name"]: item["ok"] for item in report["checks"]}
                self.assertIs(checks["local-DNS"], v4_ok)
                self.assertIs(checks.get("local-DNS-IPv6"), v6_ok)

    def test_probe_receives_the_optional_frontend_ipv6_only(self):
        with mock.patch.object(admin, "read_env", return_value={"PUBLIC_IPV6": "2001:db8::2", "OTHER": "unrelated"}), \
             mock.patch.object(admin, "command", return_value="{}") as command:
            admin.managed_probe("container", "link-checks.mjs", True)
        script = command.call_args.kwargs["script"]
        self.assertIn("2001:db8::2", script)
        self.assertNotIn("unrelated", script)

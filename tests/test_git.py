"""Private git overlay: pinned settings, member list and the local guard checks."""
import base64
import hashlib
import importlib.util
import io
import json
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("standalone_setup_git", ROOT / "bin" / "setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)

OWNER = "11" * 32
COLLABORATOR = "22" * 32
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def frame(text):
    data = text.encode()
    return bytes([0x81, len(data)]) + data


class FakeGit(BaseHTTPRequestHandler):
    """Behaves like a healthy private instance unless `broken` names a fault."""
    broken = ""

    def log_message(self, *args):
        pass

    def reply(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        broken = type(self).broken
        if self.headers.get("Upgrade", "").lower() == "websocket":
            accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + GUID).encode()).digest())
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept.decode())
            self.end_headers()
            self.wfile.write(frame(json.dumps(["AUTH", "challenge"])))
            reply = ["EOSE", "probe"] if broken == "open" else ["CLOSED", "probe", "auth-required: authenticate first"]
            # Drain the client's masked REQ before answering.
            self.connection.settimeout(1)
            try:
                self.connection.recv(4096)
            except OSError:
                pass
            self.wfile.write(frame(json.dumps(reply)))
            return
        if self.path.endswith("/info/refs?service=git-upload-pack"):
            return self.reply(200 if broken == "open" else 401)
        if self.path == "/.well-known/nostr.json":
            names = {"_": OWNER, "secret-repo": OWNER} if broken == "names" else {"_": OWNER}
            return self.reply(200, json.dumps({"names": names}).encode())
        if self.path == "/" and "nostr+json" in self.headers.get("Accept", ""):
            grasps = ["GRASP-01", "GRASP-02", "GRASP-08"] + (["GRASP-06"] if broken == "grasp06" else [])
            return self.reply(200, json.dumps({"supported_grasps": grasps, "blossom_servers": []}).encode())
        if self.path == "/":
            page = "<h1>git.example.org</h1>" + ("<p>npub1" + "q" * 58 + "/secret.git</p>" if broken == "landing" else "")
            return self.reply(200, page.encode(), "text/html")
        self.reply(404)


class GitOverlayTest(unittest.TestCase):
    def serve(self, broken=""):
        FakeGit.broken = broken
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGit)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def run_verify(self, origin, **options):
        output = io.StringIO()
        with redirect_stdout(output):
            setup.verify_git({"OWNER_KEYS": OWNER, "GIT_HOST": "git.example.org"}, origin=origin, **options)
        return output.getvalue()

    def test_members_are_owner_keys_then_named_collaborators_as_npubs(self):
        keys, npubs = setup.git_members(OWNER, [COLLABORATOR])
        self.assertEqual(keys, [OWNER, COLLABORATOR])
        self.assertEqual(npubs, [setup.bech32_encode("npub", bytes.fromhex(key)) for key in keys])
        self.assertTrue(all(npub.startswith("npub1") for npub in npubs))
        with self.assertRaises(ValueError):
            setup.git_members(OWNER, [OWNER])

    def test_overlay_pins_private_mode_and_loopback_in_the_file_itself(self):
        text = (ROOT / "compose.git.yaml").read_text()
        for line in ('NGIT_PRIVATE_MODE: "true"', 'NGIT_GRASP06_ENABLE: "false"', 'NGIT_SYNC_PLUS_ENABLED: "false"',
                     'NGIT_MIRROR_MODE: "off"', 'NGIT_BLOSSOM_ENABLED: "false"',
                     "NGIT_BIND_ADDRESS: 127.0.0.1:7334", "NGIT_TRUSTED_PROXY_CIDRS: 127.0.0.1/32",
                     "NGIT_PRIVATE_PUBLIC_ORIGIN: https://${GIT_HOST}", "- git-state:/data",
                     "no-new-privileges:true", "pull_policy: never"):
            self.assertIn(line, text)
        code = re.sub(r"(?m)^\s*#.*$", "", text)
        for forbidden in ("0.0.0.0", "NGIT_BLOSSOM_PROXY", "NGIT_RELAY_OWNER_NSEC", "env_file", "ports:"):
            self.assertNotIn(forbidden, code)

    def test_healthy_instance_passes_and_untested_checks_say_so(self):
        output = self.run_verify(self.serve())
        for marker in ("G1 ok: an unauthenticated REQ", "G1 ok: info/refs", "G1 ok: NIP-11", "G3 ok", "G12 ok",
                       "G2 not tested", "G5 not checked"):
            self.assertIn(marker, output)

    def test_each_fault_is_caught(self):
        for broken, message in (("open", "G1"), ("grasp06", "G3"), ("landing", "G12"), ("names", "G12")):
            with self.subTest(broken=broken), self.assertRaisesRegex(RuntimeError, message):
                self.run_verify(self.serve(broken))

    def test_a_named_repository_on_the_public_surface_fails(self):
        with self.assertRaisesRegex(RuntimeError, "G12"):
            self.run_verify(self.serve(), repository_names=["git.example.org"])


if __name__ == "__main__":
    unittest.main()

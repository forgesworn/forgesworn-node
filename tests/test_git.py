"""Private git overlay: pinned settings, member list and the local guard checks."""
import base64
import hashlib
import importlib.util
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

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
    protocol_version = "HTTP/1.1"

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
            self.send_header("Sec-WebSocket-Accept", "invalid" if broken == "handshake" else accept.decode())
            self.end_headers()
            self.close_connection = True
            if broken == "handshake":
                return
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
            return self.reply(200 if broken == "http" else 401)
        if self.path == "/.well-known/nostr.json":
            names = {"_": OWNER, "secret-repo": OWNER} if broken == "names" else {"_": OWNER}
            return self.reply(200, json.dumps({"names": names}).encode())
        if self.path == "/" and "nostr+json" in self.headers.get("Accept", ""):
            grasps = ["GRASP-01", "GRASP-02", "GRASP-08"] + (["GRASP-06"] if broken == "grasp06" else [])
            return self.reply(200, json.dumps({"supported_grasps": grasps, "blossom_servers": []}).encode())
        if self.path == "/":
            page = "<h1>git.example.org</h1>" + ("<p>npub1" + "q" * 58 + "/secret.git</p>" if broken == "landing" else "")
            return self.reply(503 if broken == "unavailable" else 200, page.encode(), "text/html")
        self.reply(404)


class GitOverlayTest(unittest.TestCase):
    def configure(self, current, *args):
        argv = ["node", "setup", "--non-interactive", "--self-signed", "--skip-verify", "--git",
                "--public-host", "node.example.org", "--public-ip", "127.0.0.1", "--owner-key", OWNER,
                "--control-relays", "wss://relay.example.org", "--acme-email", "me@example.org", *args]
        with patch.object(sys, "argv", argv), patch.object(setup, "preflight"), \
                patch.object(setup, "read_env", return_value=current.copy()), \
                patch.object(setup, "write_env") as write, patch.object(setup, "run"), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            try:
                setup.main()
            except SystemExit:
                write.assert_not_called()
                raise
            return write.call_args.args[0]

    def test_member_edits_are_explicit_and_preserve_owners(self):
        with patch.object(setup, "preflight_git"):
            saved = self.configure({}, "--git-host", "git.example.org", "--git-collaborator", COLLABORATOR)
            self.assertEqual(saved["GIT_COLLABORATORS"], COLLABORATOR)
            self.assertEqual(self.configure(saved)["GIT_PRIVATE_MEMBERS"], saved["GIT_PRIVATE_MEMBERS"])
            changed = self.configure(saved, "--git-owners-only")
            self.assertEqual(changed["GIT_COLLABORATORS"], "")
            self.assertEqual(changed["GIT_PRIVATE_MEMBERS"], setup.bech32_encode("npub", bytes.fromhex(OWNER)))
            with self.assertRaises(SystemExit):
                self.configure(saved, "--git-host", "turn.node.example.org")

    def test_image_preflight_failure_keeps_saved_configuration(self):
        with patch.object(setup, "preflight_git", side_effect=RuntimeError("Missing image")), \
                self.assertRaises(SystemExit):
            self.configure({}, "--git-host", "git.example.org")

    @unittest.skipUnless(os.environ.get("FORGESWORN_TEST_DOCKER") == "1", "requires Docker Compose")
    def test_rendered_git_profiles_and_local_image_preflight(self):
        values = setup.read_node_env(ROOT / ".env.example")
        values.update(GIT_NODE="true", GIT_HOST="git.example.org",
                      GIT_PRIVATE_MEMBERS=setup.bech32_encode("npub", bytes.fromhex(OWNER)))
        run = subprocess.run

        def render(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                self.assertEqual(cmd[-1], "forgesworn/ngit-grasp:3.2.0-local")
                return subprocess.CompletedProcess(cmd, 0)
            return run(cmd, **kwargs)

        with patch.object(setup.subprocess, "run", side_effect=render):
            setup.preflight_git(values)
            setup.preflight_git(dict(values, ROOM_BUNDLE_SHA256="ab" * 32, ROOM_LINK_HOME="true"))
            with patch.dict(os.environ, GIT_PRIVATE_MEMBERS="different"), self.assertRaises(ValueError):
                setup.preflight_git(values)

    def serve(self, broken=""):
        FakeGit.broken = broken
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGit)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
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
        for broken, message in (("open", "G1"), ("http", "G1"), ("grasp06", "G3"), ("landing", "G12"),
                                ("names", "G12"), ("handshake", "handshake"), ("unavailable", "G12")):
            with self.subTest(broken=broken), self.assertRaisesRegex(RuntimeError, message):
                self.run_verify(self.serve(broken))

    def test_a_named_repository_on_the_public_surface_fails(self):
        with self.assertRaisesRegex(RuntimeError, "G12"):
            self.run_verify(self.serve(), repository_names=["git.example.org"])

    def test_verify_cannot_silently_skip_other_requested_checks(self):
        for flags in (["--managed"], ["--link-home"], ["--expected-service-key", OWNER],
                      ["--fray-relay"], ["--fray-roundtrip"], ["--git-collaborator", COLLABORATOR]):
            with self.subTest(flags=flags), patch.object(sys, "argv", ["node", "verify", "--git", *flags]), \
                    patch.object(setup, "verify_git") as verify, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    setup.main()
                self.assertEqual(error.exception.code, 2)
                verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()

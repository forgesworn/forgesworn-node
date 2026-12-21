"""Exercise the optional MLS service without starting Docker or contacting a relay."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import mls


class MLS(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = root / ".mls"
        for key, value in dict(ROOT=root, STATE=state, PROFILE=state / "profile.json",
                               CONFIG=state / "node.toml").items():
            substitute = patch.object(mls, key, value)
            substitute.start()
            self.addCleanup(substitute.stop)
        self.image = "sha256:" + "a" * 64
        self.admission = "1"
        self.label = "master-1-claimed"
        self.desktop = False
        self.volume = None
        self.running = False
        self.calls = []
        fake = patch.object(mls, "docker", self.docker)
        fake.start()
        self.addCleanup(fake.stop)
        self.enter = contextlib.redirect_stdout(io.StringIO())
        self.enter.__enter__()
        self.addCleanup(self.enter.__exit__, None, None, None)

    def docker(self, *args, env=None, capture=False):
        self.calls.append(args)
        if args[:2] == ("image", "inspect"):
            if "mls.admission" in args[3]:
                return self.admission
            if "mls.desktop" in args[3]:
                return "1"
            return self.image if args[3] == "{{.Id}}" else self.label
        if args[:2] == ("volume", "create"):
            self.volume = args[-1]
            self.assertEqual(args[-2], "dev.forgesworn.mls=" + self.volume)
            return self.volume
        if args[:2] == ("volume", "inspect"):
            return self.volume
        if args[0] == "info":
            return "Docker Desktop" if self.desktop else "Linux"
        self.assertEqual(args[:7], ("compose", "--env-file", "/dev/null", "-p", self.volume,
                                    "-f", "compose.mls.yaml"))
        self.assertEqual(env["MLS_IMAGE"], self.image)
        self.assertEqual(env["MLS_NETWORK"], "bridge" if self.desktop else "host")
        self.assertEqual(env["MLS_DESKTOP_SSH"], "1" if self.desktop else "0")
        self.assertNotIn("BOTHY_DATA_DIR", env)
        self.assertNotIn("COMPOSE_PROJECT_NAME", env)
        self.service_env = env
        if args[7] == "ps":
            return "running" if self.running else ""
        if args[-3:] == ("vmls", "init", "--require-master-claim"):
            return "bothyd witness enrol --subject test\n"
        return "witness node " + "a" * 52 + "\n"

    def run_action(self, action, **options):
        mls.run(SimpleNamespace(action=action, **options))

    def provision(self, role="witness", **changes):
        args = dict(role=role, witness="a" * 52 if role == "home" else None,
                    nostr_relay=["ws://127.0.0.1:17500"], link_relay="wss://private.example/link",
                    image="local/verified")
        args.update(changes)
        self.run_action("setup", **args)

    def test_only_loopback_plaintext_or_tls_without_credentials(self):
        for value in ["ws://outside.example", "ws://127.0.0.1.example", "ws://127.0.0.1:0",
                      "https://private.example", "wss://user@server", "wss://server?token",
                      "wss://server#key", "wss://server\n", "wss://server/$x", "wss://server:99999"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                mls.relay(value)
        for value in ["ws://[::1]:7777", "ws://localhost:10000", "wss://private.example/link"]:
            self.assertEqual(mls.relay(value), value)
        with self.assertRaises(ValueError):
            self.provision(link_relay="ws://host.docker.internal:123")

    def test_docker_desktop_keeps_the_approved_link_address(self):
        self.desktop = True
        with self.assertRaises(ValueError):
            self.provision(link_relay="ws://127.0.0.1:22")
        self.provision(link_relay="ws://127.0.0.1:17443")
        self.run_action("init")
        config = mls.CONFIG.read_text()
        self.assertIn("ws://127.0.0.1:17443", config)
        self.assertNotIn("host.docker.internal", config)

    def test_roles_need_explicit_relays_and_only_home_has_a_witness(self):
        for options in [dict(role="home", witness=None), dict(role="home", witness="xx"),
                        dict(witness="a" * 52), dict(nostr_relay=[])]:
            with self.assertRaises(ValueError):
                self.provision(**options)
        self.assertFalse(mls.STATE.exists())

    def test_grant_requires_wss_and_an_admission_image(self):
        with self.assertRaises(ValueError):
            self.provision(link_relay="ws://127.0.0.1:14433", require_link_grant=True)
        self.admission = "0"
        with self.assertRaises(ValueError):
            self.provision(require_link_grant=True)
        self.assertIsNone(self.volume)
        self.provision()
        with self.assertRaises(ValueError):
            self.run_action("set-link-grant")
        self.assertNotIn("BOTHY_LINK_ADMISSION_FILE", self.service_env)

    def test_private_grant_on_stdin_only_and_never_while_running(self):
        self.provision(require_link_grant=True)
        key = "b1" * 32
        with patch.object(mls.subprocess, "run") as run:
            with patch.object(sys, "stdin", io.StringIO(key + " extra")), self.assertRaises(ValueError):
                self.run_action("set-link-grant")
            self.running = True
            with patch.object(sys, "stdin", io.StringIO(key)), self.assertRaises(ValueError):
                self.run_action("set-link-grant")
            run.assert_not_called()
            self.running = False
            with patch.object(sys, "stdin", io.StringIO(key)):
                self.run_action("set-link-grant")
            self.assertEqual(run.call_args.kwargs["input"], "wss://private.example/link\n" + key + "\n")
            self.assertNotIn(key, str(run.call_args.args) + str(self.service_env) + mls.PROFILE.read_text() + mls.CONFIG.read_text())
            self.assertIn("--network", run.call_args.args[0])
            self.assertEqual(self.service_env["BOTHY_LINK_ADMISSION_FILE"], "/var/lib/bothy/link.grant")

    def test_image_and_volume_are_pinned(self):
        self.label = "ordinary"
        with self.assertRaises(ValueError):
            self.provision()
        self.assertIsNone(self.volume)
        self.label = "master-1-claimed"
        self.provision()
        self.assertEqual(json.loads(mls.PROFILE.read_text())["image"], self.image)
        self.volume = "wrong-owner"
        with self.assertRaises(ValueError):
            self.run_action("init")

    def test_home_keeps_the_ordinary_node_separate(self):
        standard = mls.ROOT / ".env"
        standard.write_text("unused")
        with patch.dict(os.environ, COMPOSE_PROJECT_NAME="regular", BOTHY_DATA_DIR="/wrong"):
            self.provision("home")
            config = mls.CONFIG.read_text()
            for item in ["vmls = true", "allow_direct = false", "replicate = false",
                         "min_free_bytes =", "public_hosts = []", "[events.push]\nenabled = false"]:
                self.assertIn(item, config)
            for item in ["public_url", "public_bind", "cadence", "stash", "[witness]"]:
                self.assertNotIn(item, config)
            self.run_action("init")
            self.assertIn("./bin/forgesworn-node mls enrol", (mls.STATE / "enrolment.txt").read_text())
            self.assertEqual(mls.STATE.stat().st_mode & 0o777, 0o700)
            self.assertEqual(standard.read_text(), "unused")
            with self.assertRaises(ValueError):
                self.run_action("enrol")
            with self.assertRaises(ValueError):
                self.run_action("check")
            self.running = True
            self.run_action("check")
            self.assertEqual(self.calls[-1][-2:], ("vmls", "check"))

    def test_home_claim_precedes_the_restore_gate(self):
        self.provision("home")
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True):
            self.run_action("pair")
            self.assertEqual(self.calls[-1][-3:], ("--events-vmls", "false", "--pair"))
            self.run_action("init")
            self.assertEqual(self.calls[-1][-3:], ("vmls", "init", "--require-master-claim"))
            with self.assertRaises(ValueError):
                self.run_action("pair")

    def test_pair_mailbox_only_on_active_home_in_private_terminal(self):
        self.provision("home")
        self.run_action("init")
        self.assertEqual(self.service_env["BOTHY_EVENTS_CONTROL_SOCKET"], "/run/bothy/events.sock")
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True):
            with self.assertRaises(ValueError):
                self.run_action("pair-mailbox")
            self.running = True
            with self.assertRaises(ValueError):
                self.run_action("pair-device")
            with patch.object(sys.stdout, "isatty", return_value=False), self.assertRaises(ValueError):
                self.run_action("pair-mailbox")
            with patch.object(mls, "compose", wraps=mls.compose) as compose:
                self.run_action("pair-mailbox")
                self.assertEqual(self.calls[-2][-2:], ("vmls", "check"))
                self.assertEqual(self.calls[-1][-2:], ("events", "pair"))
                self.assertNotIn("-T", self.calls[-1])
                self.assertNotIn("capture", compose.call_args.kwargs)

    def test_pair_mailbox_stops_before_mint_when_held(self):
        self.provision("home")
        self.run_action("init")
        self.running = True
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True):
            with patch.object(mls, "compose", side_effect=["running", ValueError("held")]) as compose:
                with self.assertRaisesRegex(ValueError, "held"):
                    self.run_action("pair-mailbox")
                self.assertEqual(compose.call_count, 2)
                self.assertEqual(compose.call_args.args[-2:], ("vmls", "check"))

    def test_witness_pairing_stays_separate_from_mailbox(self):
        self.provision()
        self.run_action("init")
        self.running = True
        with patch.dict(os.environ, BOTHY_EVENTS_CONTROL_SOCKET="/untrusted"), patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True):
            with self.assertRaises(ValueError):
                self.run_action("pair-mailbox")
            self.run_action("pair-device")
            self.assertNotIn("BOTHY_EVENTS_CONTROL_SOCKET", self.service_env)
            self.assertEqual(self.calls[-1][-2:], ("witness", "pair"))

    def test_witness_never_resets_or_enables_mailbox(self):
        self.provision()
        self.assertIn("vmls = false", mls.CONFIG.read_text())
        with self.assertRaises(ValueError):
            self.run_action("up")
        self.run_action("init")
        self.assertEqual(self.calls[-1][-3:], ("witness", "init", "--new-node"))
        for operation in [self.provision, lambda: self.run_action("init")]:
            with self.assertRaises(ValueError):
                operation()
        self.run_action("down")
        self.assertEqual(self.calls[-1][-1], "down")
        self.assertFalse(any("--reset" in call or "--volumes" in call for call in self.calls))

    def test_tampering_and_redirected_pairing_refused(self):
        self.provision()
        self.run_action("init")
        with patch.object(sys.stdin, "isatty", return_value=False):
            for action in ["pair", "pair-device"]:
                with self.assertRaises(ValueError):
                    self.run_action(action)
        mls.CONFIG.write_text("changed")
        with self.assertRaises(ValueError):
            self.run_action("up")

    def test_enrol_checks_every_field_and_uses_running_daemon_storage(self):
        self.provision()
        self.run_action("init")
        self.running = True
        fields = dict(subject="0" * 64, installation="1" * 64, writer="a" * 52,
                      initial_digest="2" * 64)
        for key in fields:
            with self.assertRaises(ValueError):
                self.run_action("enrol", **{**fields, key: "--reset"})
        self.run_action("enrol", **fields)
        self.assertIn("exec", self.calls[-1])
        self.assertIn("enrol", self.calls[-1])


if __name__ == "__main__":
    unittest.main()

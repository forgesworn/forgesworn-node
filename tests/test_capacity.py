"""Relay range changes use both managed configuration stores."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
from capacity import Capacity, IDLE_CHECK, change_env, change_node, digest, planned_env
from managed_profile import configuration_drift, relay_range
from operation_lock import OperationConflict, node_operation


class RangeTest(unittest.TestCase):
    def test_bounds_and_counts(self):
        self.assertEqual(relay_range("1024:1024"), (1024, 1))
        self.assertEqual(relay_range("65024:65535"), (65024, 512))
        for bad in ("1023:1024", "65025:65536", "5000:5512", "5002:5001",
                    "5002: 5100", "65535", "5001:5002:5003", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                relay_range(bad)

    def test_exact_env_rollback_including_implicit_defaults(self):
        for suffix, setting in [("", None), ("\n", None), ("\nSPRY_RELAY_PORTS=\n", ""),
                                ("\nSPRY_RELAY_PORTS=49160:49191\r\n", "49160:49191")]:
            old = "# preserve me" + suffix
            new = change_env(old, "49160:49287")
            record = dict(before=digest(old), after=digest(new), length=len(old),
                          setting=setting, ports="49160:49287")
            self.assertEqual(planned_env(old, record, False), new)
            self.assertEqual(planned_env(old, record, True), old)
            self.assertEqual(planned_env(new, record, True), old)
            with self.assertRaisesRegex(RuntimeError, "changed"):
                planned_env(new + "\n# different", record, True)
        with self.assertRaises(ValueError):
            change_env("SPRY_RELAY_PORTS=\nSPRY_RELAY_PORTS=\n", "49160:49287")

    def test_idle_probe_needs_ready_and_exactly_zero_allocations(self):
        for response, expected in [({"ready": False, "allocations": 0}, 1), ({"ready": True, "allocations": 1}, 1),
                                   ({"ready": True, "allocations": False}, 1), ({}, 1),
                                   ({"ready": True, "allocations": 0}, 0)]:
            with self.subTest(response=response):
                fetch = f"globalThis.fetch = async () => ({{ok:true, json:async () => ({json.dumps(response)})}})\n"
                run = subprocess.run(["node", "--input-type=module", "-", "127.0.0.1", "0", "0"],
                                     text=True, input=fetch + IDLE_CHECK, capture_output=True, timeout=5)
                self.assertEqual(run.returncode, expected, run.stderr)


class ResizeTest(unittest.TestCase):
    def setUp(self):
        for context in (mock.patch.dict(os.environ), mock.patch("sys.stdout", io.StringIO()),
                        mock.patch("sys.stderr", io.StringIO())):
            context.start()
            self.addCleanup(context.stop)
        os.environ.pop("SPRY_RELAY_PORTS", None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = self.root / ".env"
        self.old_env = f"PUBLIC_IP=192.0.1.250\nPUBLIC_HOST=rooms.example.org\nROOM_BUNDLE_SHA256={'ab' * 32}\n"
        self.env.write_text(self.old_env)
        self.profile = {
            "v": 1, "hosting": "rented", "relayIp": "192.0.1.250", "host": "rooms.example.org",
            "deskPort": 3745, "spryPort": 3744, "shelterPort": 7447,
            "turnPorts": {"udpTcp": 3478, "tls": 5349}, "aggregateBytesPerSecond": 100000,
            "maxBytes": 5000000, "minFreeBytes": 2000000, "maxRooms": 3,
            "origins": ["https://example.org"], "relayPortFirst": 49160, "relayPortCount": 32,
        }
        self.node = json.dumps(self.profile)
        self.identity = {"project": "test", "image": "img", "volume": "vol", "created": "today"}
        self.op = Capacity(self.root, 123)
        self.op.running = mock.Mock(return_value="id")
        self.op.layout = self.layout
        self.op.idle = mock.Mock()
        self.op.run = self.command
        self.service = "running"
        self.failures = 0

    def layout(self, **overrides):
        settings = dict(PUBLIC_IP="192.0.1.250", PUBLIC_HOST="rooms.example.org",
                        SPRY_RELAY_PORTS="49160:49287" if "49160:49287" in self.env.read_text() else "49160:49191",
                        SPRY_TURN_PORT="3478", SPRY_TLS_PORT="5349", ROOM_MAX_ROOMS="3",
                        ROOM_STORAGE_BYTES="5000000", ROOM_MIN_FREE_BYTES="2000000",
                        AGGREGATE_BYTES_PER_SECOND="100000", ALLOWED_ORIGINS="https://example.org")
        return self.identity, {**settings, **overrides}

    def command(self, *args, data=None):
        if args[1] == "exec":
            return self.node
        if args[1] == "run":
            self.assertEqual(self.service, "stopped")
            self.assertEqual(digest(data), args[-1])
            self.assertIn(digest(self.node), args[-2:])
            self.node = data
        if "stop" in args:
            self.service = "stopped"
        if "up" in args:
            if self.failures:
                self.failures -= 1
                raise RuntimeError("unhealthy")
            self.assertEqual(configuration_drift(self.layout()[1], json.loads(self.node)), [])
            self.service = "running"
        return ""

    def test_preview_no_writes_and_apply_preserves_unrelated_fields(self):
        self.op.resize("49160:49287", False)
        self.op.idle.assert_not_called()
        self.assertEqual(self.env.read_text(), self.old_env)
        self.assertEqual(self.node, json.dumps(self.profile))
        self.op.resize("49160:49287", True)
        self.op.idle.assert_called_once_with("id", "49160:49287")
        self.assertEqual(json.loads(self.node), dict(self.profile, relayPortCount=128))
        self.assertEqual(self.service, "running")
        self.assertFalse(self.op.journal.exists())

    def test_reject_wrong_installation_overlapping_listener_and_busy_relay(self):
        self.node = json.dumps(dict(self.profile, host="elsewhere.example.org"))
        with self.assertRaisesRegex(ValueError, "drift"):
            self.op.resize("49160:49287", True)
        self.node = json.dumps(self.profile)
        for port in (3744, 3745, 7447, 3478, 5349):
            with self.assertRaisesRegex(ValueError, "overlaps"):
                self.op.resize(f"{port}:{port}", True)
        self.op.idle.side_effect = RuntimeError("busy")
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.op.resize("49160:49287", True)
        self.assertEqual(self.service, "running")
        self.assertEqual(self.env.read_text(), self.old_env)
        self.assertFalse(self.op.journal.exists())
        self.env.write_text("PUBLIC_HOST=standalone.example.org")
        with self.assertRaisesRegex(ValueError, "managed-room"):
            Capacity(self.root, 123)

    def test_health_failure_restores_both_settings(self):
        self.failures = 1
        with self.assertRaisesRegex(RuntimeError, "unhealthy"):
            self.op.resize("49160:49287", True)
        self.assertEqual(self.node, json.dumps(self.profile))
        self.assertEqual(self.env.read_text(), self.old_env)
        self.assertEqual(self.service, "running")
        self.assertFalse(self.op.journal.exists())

    def test_external_edit_during_restart_requires_explicit_recovery(self):
        write = self.op.write_range

        def changed(record, rollback):
            write(record, rollback)
            self.env.write_text(self.old_env + "# new setting\n")

        with mock.patch.object(self.op, "write_range", changed), self.assertRaisesRegex(RuntimeError, "changed"):
            self.op.resize("49160:49287", True)
        self.assertIn("# new setting", self.env.read_text())
        self.assertTrue(self.op.journal.exists())
        self.env.write_text(self.old_env)
        self.op.recover()
        self.assertEqual(self.node, json.dumps(self.profile))
        self.assertEqual(self.service, "running")

    def test_interrupted_write_is_recoverable_and_blocks_other_operations(self):
        real_install = self.op.install

        def interrupted(record, rollback=False):
            if not rollback:
                self.service = "stopped"
                self.node = change_node(record["node"], record["ports"])
            raise OSError("power loss")

        self.op.install = interrupted
        with self.assertRaises(OSError):
            self.op.resize("49160:49287", True)
        self.assertEqual(self.op.journal.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("ROOM_BUNDLE_SHA256", self.op.journal.read_text())
        with self.assertRaisesRegex(OperationConflict, "capacity --recover"), node_operation(self.root):
            self.fail()
        self.op.install = real_install
        self.identity["volume"] = "wrong"
        with self.assertRaisesRegex(ValueError, "original project"):
            self.op.recover()
        self.identity["volume"] = "vol"
        self.op.recover()
        self.op.recover()
        self.assertEqual(self.node, json.dumps(self.profile))
        self.assertEqual(self.service, "running")
        self.assertFalse(self.op.journal.exists())

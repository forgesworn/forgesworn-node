"""Local call-health histories use only adjacent, comparable observations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import monitor
import link_status


def sample(at, allocations=2, forwarded=0, connected=True, refused=0, relay_start=5, link_start=6):
    return {"at": at,
            "relay": {"ready": True, "allocations": allocations, "forwardedBytes": forwarded,
                      "capacity": 32, "started": relay_start},
            "link": {"peerConnected": connected, "activeStreams": 4, "maxStreams": 32,
                     "refusedCapacity": refused, "started": link_start}}


class CallHealthTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("systemd-analyze"),
                         "requires systemd-analyze on Linux")
    def test_systemd_units(self):
        with tempfile.TemporaryDirectory() as directory:
            units = []
            for extension in ("service", "timer"):
                unit = Path(directory) / f"forgesworn-node-monitor.{extension}"
                contents = (ROOT / "certbot" / unit.name).read_text()
                if extension == "service":
                    self.assertIn("ExecStart=/opt/forgesworn-node/bin/forgesworn-node monitor --quiet", contents)
                unit.write_text(contents.replace("/opt/forgesworn-node", str(ROOT)))
                units.append(unit)
            subprocess.run(["systemd-analyze", "verify", *units], check=True, timeout=20)

    def test_summary_and_intervals_follow_counter_deltas_and_connection_transitions(self):
        report = monitor.report([sample(10, forwarded=500, refused=6),
                                 sample(30, 7, 600, False, 9), sample(40, 1, 601, False, 9),
                                 sample(60, 1, 621, True, 10)])
        self.assertEqual(report["peakAllocations"], 7)
        self.assertEqual(report["peakBytesPerSecond"], 5)
        self.assertEqual(report["observedDisconnects"], 1)
        self.assertEqual(report["observedRefusals"], 4)
        self.assertEqual(report["gaps"], 0)
        self.assertEqual([row["bytesPerSecond"] for row in report["history"]], [None, 5, 0.1, 1])

    def test_outages_clock_jumps_and_restarts_have_no_interpolated_traffic_or_refusals(self):
        first = sample(100, forwarded=50, refused=1)
        for second in (sample(100), sample(80), sample(191), sample(160, forwarded=0, refused=0),
                       sample(160, forwarded=100, refused=4, connected=False, relay_start=8, link_start=7),
                       {"at": 160, "relay": None, "link": None}):
            with self.subTest(second=second):
                report = monitor.report([first, second])
                self.assertEqual(report["gaps"], 1)
                self.assertIsNone(report["observedRefusals"])
                self.assertIsNone(report["observedDisconnects"])
                self.assertIsNone(report["peakBytesPerSecond"])

    def test_missing_link_sample_does_not_hide_local_relay_traffic(self):
        rows = [sample(10), {**sample(20, forwarded=10), "link": None}, sample(30, forwarded=30, connected=False)]
        report = monitor.report(rows)
        self.assertEqual(report["gaps"], 1)
        self.assertEqual(report["peakBytesPerSecond"], 2)
        self.assertIsNone(report["observedDisconnects"])

    def test_container_status_is_private_and_restart_during_sampling_discards_the_sample(self):
        values = {"ROOM_LINK_HOME": "true", "ROOM_BUNDLE_SHA256": "ab"*32}
        first = b"2026-12-10T14:34:56.123Z\n"
        second = b"2026-12-10T14:36:56.456Z\n"
        payload = json.dumps(dict(sample(0)["link"], role="home", setupFailures=0, extra="private")).encode()
        with patch.dict(os.environ, ROOM_LINK_STATUS_CONTAINER="my-home-1", ROOM_LINK_STATUS_SOCKET="/run/link/live"), \
             patch.object(monitor, "relay_status", return_value=sample(0)["relay"]), \
             patch.object(link_status, "docker", side_effect=[first, payload, first, first, payload, second,
                                                             subprocess.TimeoutExpired("docker", 3)]) as run:
            entry = monitor.collect(values)["link"]
            self.assertTrue(entry["peerConnected"])
            self.assertNotIn("private", json.dumps(entry))
            self.assertNotIn("my-home-1", json.dumps(entry))
            self.assertEqual(entry["started"], first.decode().strip())
            self.assertEqual(run.call_args_list[1].args, ("exec", "my-home-1", "forgesworn-room-link",
                                                         "status", "--status-socket", "/run/link/live"))
            self.assertIsNone(monitor.collect(values)["link"])
            self.assertIsNone(monitor.collect(values)["link"])
            os.environ["ROOM_LINK_STATUS_CONTAINER"] = "--invalid"
            with self.assertRaises(ValueError):
                link_status.link_status("/run/link/live")
            self.assertEqual(run.call_count, 7)

    def test_invalid_counters_are_unavailable(self):
        values = {"ROOM_BUNDLE_SHA256": "ab" * 32}
        for invalid in (-2, False, "8", 0.25, None):
            with self.subTest(invalid=invalid), patch.object(monitor.subprocess, "run") as run:
                run.return_value.stdout = json.dumps({**sample(10)["relay"], "allocations": invalid})
                self.assertIsNone(monitor.collect(values)["relay"])

    def test_bounded_history_is_owner_only_and_expired_rows_are_pruned(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(monitor, "ROOT", Path(directory)), \
             patch.object(monitor, "MAX_SAMPLES", 2), patch.object(monitor.time, "time", return_value=100000), \
             patch.object(monitor, "collect", side_effect=[sample(t) for t in (2, 99900, 99960, 100000)]):
            self.assertEqual(monitor.history({}, True), [])
            for _ in range(3):
                monitor.history({}, True)
            rows = monitor.history({}, False)
            self.assertEqual([row["at"] for row in rows], [99960, 100000])
            path = Path(directory, "backup/.monitor/history.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(json.loads(path.read_text()), rows)

    def test_cli_keeps_aggregate_data_only_and_reports_gaps_without_replaying_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "bin", root / "bin")
            (root / ".env").write_text("PUBLIC_HOST=room.example.test\n")
            script = root / "docker"
            script.write_text("""#!/bin/sh
case "$*" in
    *'exec -T spry bash -ec '*) echo '{"ready":true,"paired":true,"endpoint":"private"}';;
    *'exec -T spry /opt/kithmoot-node/runtime/bin/node '*) cat >/dev/null
        echo '{"ready":true,"capacity":64,"allocations":5,"forwardedBytes":1024,"started":100,"room":"private"}';;
    *) exit 1;;
esac
""")
            script.chmod(0o700)

            def run(*args, expected=0):
                result = subprocess.run([root / "bin/forgesworn-node", "monitor", *args], cwd=root,
                                        env={"PATH": directory + ":" + os.environ["PATH"]},
                                        capture_output=True, text=True, timeout=12)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertNotIn("private", result.stdout + result.stderr)
                return result.stdout

            standalone = json.loads(run("--json"))["latest"]
            self.assertTrue(standalone["ready"])
            self.assertIsNone(standalone["allocations"])
            (root / ".env").write_text("PUBLIC_HOST=room.example.test\nROOM_BUNDLE_SHA256=fixture\n")
            self.assertEqual(run("--quiet"), "")
            script.write_text("#!/bin/sh\nexit 1\n")
            missing = json.loads(run("--json", expected=1))["latest"]
            self.assertIsNone(missing["ready"])
            self.assertTrue(missing["gap"])
            path = root / "backup/.monitor/history.json"
            contents = path.read_text()
            self.assertNotIn("private", contents)
            self.assertNotIn("room.example.test", contents)
            self.assertNotIn("paired", contents)
            recorded = json.loads(run("--history", "--json"))
            self.assertEqual(len(recorded["history"]), 3)
            self.assertEqual(recorded["peakAllocations"], 5)
            self.assertEqual(contents, path.read_text())

"""Exercise local-only diagnostics with disposable TLS pairs and service reports."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import doctor
from upgrade import WOK_WITHOUT_PROBE

MARKER = "private-value-must-stay-local"
HOST = "rooms.example.test"


class DoctorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.certs = Path(tmp.name)
        for prefix, expiry, names in (("both", 30, f"DNS:{HOST},DNS:turn.{HOST}"),
                                      ("https", 1, f"DNS:{HOST}")):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", str(expiry),
                            "-subj", f"/CN=turn.{HOST}", "-addext", "subjectAltName=" + names,
                            "-keyout", cls.certs / f"{prefix}.key", "-out", cls.certs / f"{prefix}.pem"],
                           check=True, capture_output=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tls = self.root / "state/tls"
        self.tls.mkdir(parents=True)
        for prefix in ("", "turn-"):
            self.pair(prefix, "both")
        shutil.copyfile(ROOT / ".env.example", self.root / ".env.example")
        self.env = self.root / ".env"
        self.env.write_text(f"PUBLIC_HOST={HOST}\nACME_EMAIL={MARKER}\n")
        self.spry = {"SPRY_RELAY_PORTS": "49160:49191", "SPRY_MAX_ALLOCATIONS": "32"}
        self.services = {name: {"image": name, "environment": {"V": MARKER}}
                         for name in ("spry", "wildbloom", "wok", "gateway")}
        self.services["spry"]["environment"] = self.spry
        self.healthy = {name: "healthy" for name in self.services}
        self.relay = {"ready": True, "allocations": None}
        self.bad_image = False
        self.link = {"peerConnected": True, "activeStreams": 10, "maxStreams": 128}

    def pair(self, prefix, kind):
        shutil.copyfile(self.certs / f"{kind}.pem", self.tls / f"{prefix}fullchain.pem")
        shutil.copyfile(self.certs / f"{kind}.key", self.tls / f"{prefix}privkey.pem")

    def managed(self):
        self.env.write_text(self.env.read_text() + f"ROOM_BUNDLE_SHA256={'ab' * 32}\nROOM_LINK_HOME=true\n")
        del self.services["wok"]
        self.spry.update(PUBLIC_HOST=HOST, PUBLIC_IP="192.0.1.250", SPRY_TURN_PORT="3478",
                         SPRY_TLS_PORT="5349", ROOM_MAX_ROOMS="16", ROOM_STORAGE_BYTES="5000000",
                         ROOM_MIN_FREE_BYTES="2000000", AGGREGATE_BYTES_PER_SECOND="100000",
                         ALLOWED_ORIGINS="https://example.org")
        self.saved = {
            "v": 1, "hosting": "rented", "relayIp": "192.0.1.250", "host": HOST,
            "deskPort": 3745, "spryPort": 3744, "shelterPort": 7447,
            "turnPorts": {"udpTcp": 3478, "tls": 5349}, "aggregateBytesPerSecond": 100000,
            "maxBytes": 5000000, "minFreeBytes": 2000000, "maxRooms": 16,
            "origins": ["https://example.org"], "relayPortFirst": 49160, "relayPortCount": 32,
        }
        self.relay.update(allocations=3, capacity=32)

    def command(self, *args):
        if args[:2] == ("docker", "inspect"):
            return "\n".join(json.dumps({
                "service": name, "state": "running", "health": self.healthy[name],
                "image": MARKER if self.bad_image and name == "gateway" else service["image"],
                "environment": [f"{k}={v}" for k, v in service["environment"].items()],
            }) for name, service in self.services.items())
        if args[-3:] == ("config", "--format", "json"):
            return json.dumps({"services": self.services})
        if args[-3:] == ("ps", "--all", "--quiet"):
            return " ".join(self.services)
        if args[-3:] == ("df", "-Pk", "/data"):
            return "header\n/dev/abc 10000 2000 8000 20% /data\n"
        if args[-2:] == ("cat", "/data/managed/node.json"):
            return json.dumps(self.saved)
        self.fail(f"Unexpected Docker call {args}")

    def check(self, success, command=None):
        output = io.StringIO()
        with patch.object(doctor, "ROOT", self.root), patch.object(doctor, "run", side_effect=command or self.command), \
                patch.object(doctor, "relay_status", return_value=self.relay), \
                patch.object(doctor, "link_status", return_value=self.link), patch.object(sys, "argv", ["doctor", "--json"]), \
                contextlib.redirect_stdout(output):
            code = doctor.main()
        self.assertNotIn(MARKER, output.getvalue())
        self.assertEqual(code, 0 if success else 1, output.getvalue())
        report = json.loads(output.getvalue())
        self.assertIs(report["ok"], success)
        for item in report["checks"]:
            if item["status"] != "ok":
                self.assertTrue(item["action"])
        return {c["name"]: c for c in report["checks"]}

    def test_git_health_is_checked_only_for_an_enabled_profile(self):
        self.assertNotIn("git", self.check(True))
        self.env.write_text(self.env.read_text() + f"GIT_NODE=true\nGIT_HOST=git.test\nGIT_PRIVATE_MEMBERS={MARKER}\n")
        self.assertEqual(self.check(False)["git"]["status"], "failed")
        self.services["git"] = {"image": "local", "pull_policy": "never", "environment": {
            "NGIT_PRIVATE_MODE": "true", "NGIT_BIND_ADDRESS": "127.0.0.1:7334",
            "NGIT_PRIVATE_MEMBERS": MARKER, "NGIT_PRIVATE_PUBLIC_ORIGIN": "https://git.test",
            "NGIT_GRASP06_ENABLE": "false", "NGIT_SYNC_PLUS_ENABLED": "false",
            "NGIT_MIRROR_MODE": "off", "NGIT_BLOSSOM_ENABLED": "false",
        }}
        self.healthy["git"] = "healthy"
        self.assertEqual(self.check(True)["git"]["status"], "ok")
        self.services["git"]["environment"]["NGIT_BIND_ADDRESS"] = "127.0.0.1:7000"
        self.assertEqual(self.check(False)["git"]["status"], "failed")
        self.services["git"]["environment"]["NGIT_BIND_ADDRESS"] = "127.0.0.1:7334"
        self.healthy["git"] = "unhealthy"
        self.assertEqual(self.check(False)["git"]["status"], "failed")

    def test_healthy_standalone_and_incompatible_wok(self):
        self.assertEqual(self.check(True)["relay"]["detail"], "32 allocation slots.")
        self.services["wok"]["image"] = "ghcr.io/forgesworn/wok@sha256:524f7ec7f8dd30d5d508b747a75036f28a1f19deb22186a25821e477df1e220a"
        self.assertEqual(self.check(True)["images"]["status"], "warning")
        self.services["wok"]["image"] = WOK_WITHOUT_PROBE
        self.assertEqual(self.check(False)["images"]["status"], "failed")

    def test_gateway_config_escapes_the_literal_dollar_in_its_filter(self):
        expected = {"NGINX_ENVSUBST_FILTER": "^(PUBLIC_HOST|PUBLIC_IP)$$"}
        self.assertTrue(doctor.environment_matches(expected, ["NGINX_ENVSUBST_FILTER=^(PUBLIC_HOST|PUBLIC_IP)$"]))
        self.assertFalse(doctor.environment_matches(expected, ["NGINX_ENVSUBST_FILTER=^(PUBLIC_HOST)$"]))
        self.assertFalse(doctor.environment_matches(expected, []))

    def test_bootstrap_expiry_wrong_san_and_wrong_key(self):
        self.pair("", "https")
        self.assertEqual(self.check(True)["https"]["status"], "warning")
        self.pair("turn-", "https")
        self.assertEqual(self.check(False)["turn"]["status"], "failed")
        shutil.copyfile(self.certs / "both.key", self.tls / "privkey.pem")
        self.assertEqual(self.check(False)["https"]["status"], "failed")

    def test_unhealthy_services_drift_and_pending_recovery(self):
        self.healthy["wildbloom"] = "unhealthy"
        self.relay.update(ready=False)
        self.bad_image = True
        (self.root / "backup/.restore").mkdir(parents=True)
        report = self.check(False)
        self.assertEqual(report["wildbloom"]["status"], "failed")
        self.assertEqual(report["gateway"]["status"], "failed")
        self.assertEqual(report["relay"]["status"], "failed")
        self.assertIn("unready", report["relay"]["detail"])
        self.assertIn("restore --recover", report["maintenance"]["action"])

    def test_managed_drift_room_reserve_capacity_and_link(self):
        self.managed()
        self.assertEqual(self.check(True)["relay"]["status"], "warning")
        self.link = None
        self.saved.update(minFreeBytes=9000000, relayPortCount=128)
        report = self.check(False)
        self.assertEqual(report["link"]["status"], "unknown")
        self.assertIn("relayPortCount", report["managed-settings"]["detail"])
        self.assertEqual(report["spry-storage"]["status"], "failed")

    def test_unavailable_docker_and_invalid_profile_cli(self):
        self.assertEqual(self.check(False, OSError(MARKER))["configuration"]["status"], "unknown")
        shutil.copytree(ROOT / "bin", self.root / "bin")
        self.env.write_text(f"PUBLIC_HOST={HOST}\nROOM_LINK_HOME=true\n")
        result = subprocess.run([self.root / "bin/forgesworn-node", "doctor", "--json"], cwd=self.root,
                                text=True, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])

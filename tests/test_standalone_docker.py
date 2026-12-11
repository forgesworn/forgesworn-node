"""Exercise the pinned standalone images together, with no host listeners or outbound network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv("FORGESWORN_TEST_DOCKER") == "1" and os.uname().machine == "x86_64"
                     or os.getenv("FORGESWORN_TEST_FRAY") == "1", "requires amd64 images or emulation")
class StandaloneDockerTest(unittest.TestCase):
    def test_doctor_monitor_and_partial_upgrade(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        project = "nodeopstest" + uuid.uuid4().hex[:12]
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "COMPOSE_PROJECT_NAME": project}

        def run(*args, expected=0):
            result = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=240)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            return result.stdout

        for name in ("bin", "certbot", "gateway", "winter-grid"):
            shutil.copytree(ROOT / name, root / name)
        for name in ("compose.yaml", ".env.example", "compose.winter-grid.yaml"):
            shutil.copyfile(ROOT / name, root / name)
        values = dict(line.split("=", 1) for line in (root / ".env.example").read_text().splitlines()
                      if "=" in line and not line.startswith("#"))
        values.update(PUBLIC_HOST="relay.example.test", ADMIN_HOST="relay.example.test", PUBLIC_IP="127.0.0.1",
                      OWNER_KEYS="ab"*32, SPRY_LOCAL_TEST="true", CONTROL_RELAYS='["wss://relay.example.test"]',
                      FRAY_RELAY="true", FRAY_RELAY_FALLBACKS="wss://fallback.example.test/fray/relay")
        (root / ".env").write_text("".join(f"{key}={value}\n" for key, value in values.items()))
        names = ("wok", "spry", "wildbloom", "gateway", "winter-grid-relay")
        override = {"services": {
            name: {"network_mode": "none" if name == "spry" else "service:spry",
                   "healthcheck": {"interval": "2s"},
                   **({"platform": "linux/amd64"} if name in ("wildbloom", "winter-grid-relay") else {})}
            for name in names
        }}
        (root / "compose.override.yaml").write_text(json.dumps(override))

        cli = "./bin/forgesworn-node"
        run(cli, "init")
        compose = run("python3", "-B", "bin/compose_profile.py").split()
        services = json.loads(run(*compose, "config", "--format", "json"))["services"]
        self.assertEqual(set(services), set(names))
        self.assertTrue(all(spec["network_mode"] in ("none", "service:spry") for spec in services.values()))
        self.addCleanup(run, *compose, "down", "--volumes")
        run(cli, "up")
        report = json.loads(run(cli, "doctor", "--json"))
        self.assertTrue(report["ok"])
        checks = {c["name"]: c["status"] for c in report["checks"]}
        for name in names:
            self.assertEqual(checks[name], "ok")
        self.assertTrue(json.loads(run(cli, "monitor", "--json"))["latest"]["ready"])

        run(*compose, "stop", "winter-grid-relay")
        run(cli, "upgrade", "--apply")
        running = set(run(*compose, "ps", "--status", "running", "--services").split())
        self.assertEqual(running, set(names) - {"winter-grid-relay"})
        report = json.loads(run(cli, "doctor", "--json", expected=1))
        self.assertEqual([c["name"] for c in report["checks"] if c["status"] == "failed"], ["winter-grid-relay"])

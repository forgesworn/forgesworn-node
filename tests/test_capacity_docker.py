"""Opt in with FORGESWORN_TEST_ROOM_IMAGE=forgesworn-managed-rooms:<manifest digest>."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid


IMAGE = os.getenv("FORGESWORN_TEST_ROOM_IMAGE")
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(IMAGE, "disposable managed Spry fixture requires the local room image")
class CapacityDockerTest(unittest.TestCase):
    def command(self, *args):
        result = subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True, timeout=150)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def setUp(self):
        self.assertRegex(IMAGE, "^forgesworn-managed-rooms:[a-f0-9]{64}$")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        project = "capacitytest" + uuid.uuid4().hex[:12]
        self.env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "COMPOSE_PROJECT_NAME": project,
                    "ROOM_LINK_STATUS_SOCKET": str(self.root / "unavailable.sock")}
        shutil.copytree(ROOT / "bin", self.root / "bin")
        for name in ("compose.yaml", "compose.rooms.yaml", "compose.link-home.yaml", ".env.example"):
            shutil.copyfile(ROOT / name, self.root / name)
        tls = self.root / "state/tls"
        tls.mkdir(parents=True)
        self.command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-subj", "/CN=room.call.test", "-addext", "subjectAltName=DNS:room.call.test,DNS:turn.room.call.test",
                     "-keyout", tls / "turn-privkey.pem", "-out", tls / "turn-fullchain.pem")
        (tls / "turn-privkey.pem").chmod(0o644)
        (self.root / ".env").write_text(f"""ROOM_BUNDLE_SHA256={IMAGE.split(':')[1]}
PUBLIC_HOST=room.call.test
PUBLIC_IP=192.0.1.250
ADMIN_HOST=room.call.test
OWNER_KEYS=
CONTROL_RELAYS=
ROOM_LINK_HOME=true
SPRY_RELAY_PORTS=49160:49191
""")
        (self.root / "compose.override.yaml").write_text(f"""services:
  spry:
    network_mode: container:{project}
    healthcheck:
      interval: 1s
""")
        self.compose = ["docker", "compose", "--env-file", ".env", "-f", "compose.yaml", "-f", "compose.rooms.yaml",
                        "-f", "compose.link-home.yaml", "-f", "compose.override.yaml"]
        self.command("docker", "run", "--pull", "never", "-d", "--name", project, "--network", "none", "--cap-add", "NET_ADMIN",
                     "alpine:3", "sh", "-ec", "ip addr add 192.0.1.250/32 dev lo; exec sleep infinity")
        self.addCleanup(self.command, "docker", "rm", "-f", project)
        self.addCleanup(self.command, *self.compose, "down", "--volumes")
        self.command(*self.compose, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "45", "spry")

    def test_resize_preserves_identity_and_pair_of_settings(self):
        def read():
            return json.loads(self.command(*self.compose, "exec", "-T", "spry", "cat", "/data/managed/node.json"))

        def identity():
            script = "fetch('http://127.0.0.1:3745/node/v1/info').then(r=>r.json()).then(i=>console.log(i.serviceKey))"
            return self.command(*self.compose, "exec", "-T", "spry", "/opt/kithmoot-node/runtime/bin/node",
                                "-e", script).strip()

        original = read()
        key = identity()
        self.assertRegex(key, "^[a-f0-9]{64}$")
        cli = ("./bin/forgesworn-node", "capacity", "--ports", "49160:49287")
        self.assertIn("128 ports", self.command(*cli))
        self.assertEqual(original, read())
        self.assertIn("Installed", self.command(*cli, "--apply"))
        self.assertIn("SPRY_RELAY_PORTS=49160:49287", (self.root / ".env").read_text())
        self.assertEqual(read(), dict(original, relayPortCount=128))
        self.assertEqual(identity(), key)
        self.assertIn("already installed", self.command(*cli, "--apply"))

        # Stop this controller just after the durable on-volume change and
        # before publishing .env. Recovery must handle mismatched stores.
        crash = """
import os, sys
sys.path.insert(0, 'bin')
import capacity
write = capacity.Capacity.write_range
def interrupt(*args):
    write(*args)
    os._exit(99)
capacity.Capacity.write_range = interrupt
capacity.main()
"""
        result = subprocess.run([sys.executable, "-B", "-c", crash, "--ports", "49400:49463", "--apply"],
                                cwd=self.root, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 99, result.stderr)
        self.assertIn("Recovered", self.command(*cli[:2], "--recover"))
        self.assertEqual(read(), dict(original, relayPortCount=128))
        self.assertEqual(identity(), key)

        # This isolated project deliberately runs only the managed container.
        result = subprocess.run([cli[0], "doctor", "--json"], cwd=self.root, env=self.env,
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 1)
        report = {c["name"]: c["status"] for c in json.loads(result.stdout)["checks"]}
        for name in ("managed-settings", "relay", "spry", "spry-storage"):
            self.assertEqual(report[name], "ok", result.stdout)
        self.assertEqual(report["gateway"], "failed")
        self.assertEqual(report["link"], "unknown")

        # The direct managed profile uses the same Spry service and volume.
        env = self.root / ".env"
        env.write_text(env.read_text().replace("ROOM_LINK_HOME=true\n", ""))
        resize = (*cli[:3], "49160:49191")
        self.assertIn("firewalls", self.command(*resize))
        self.assertIn("Installed", self.command(*resize, "--apply"))
        self.assertEqual(read(), original)
        self.assertEqual(identity(), key)

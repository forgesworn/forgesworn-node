import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
from compose_profile import read_env
from upgrade import (OLD_DEFAULTS, WOK_WITHOUT_PROBE, check_fallbacks, check_up,
                     image_changes, update_lines, upgrade)

OLD_WOK = WOK_WITHOUT_PROBE
DEFAULTS = read_env(ROOT / ".env.example")


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        shutil.copy(ROOT / ".env.example", self.root)
        self.path = self.root / ".env"
        self.text = f"# keep\r\nWOK_IMAGE={OLD_WOK}\r\nSPRY_IMAGE=custom:1\r\nUNKNOWN=original"
        self.path.write_bytes(self.text.encode())

    def test_only_published_defaults_are_candidates(self):
        old = {key: next(iter(images)) for key, images in OLD_DEFAULTS.items()}
        self.assertEqual(set(image_changes(old, DEFAULTS)), set(old))
        self.assertEqual(set(image_changes(dict(old, ROOM_BUNDLE_SHA256="a"*64), DEFAULTS)), {"WILDBLOOM_IMAGE"})
        self.assertEqual(image_changes({k: v + "x" for k, v in old.items()}, DEFAULTS), {})
        self.assertEqual(image_changes(DEFAULTS, DEFAULTS), {})
        with self.assertRaises(ValueError):
            update_lines("WOK_IMAGE=x\nWOK_IMAGE=y", {"WOK_IMAGE": "a"})

    def test_up_detects_old_wok_only_for_standalone(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "predates the health probe"):
                check_up(self.root)
            self.path.write_text(f"WOK_IMAGE={OLD_WOK}\nROOM_BUNDLE_SHA256={'a' * 64}\n")
            check_up(self.root)

    def test_probe_capable_pin_can_start_and_upgrades_only_on_standalone(self):
        previous = "ghcr.io/forgesworn/wok@sha256:524f7ec7f8dd30d5d508b747a75036f28a1f19deb22186a25821e477df1e220a"
        self.path.write_text(f"WOK_IMAGE={previous}\n")
        with patch.dict(os.environ, {}, clear=True):
            check_up(self.root)
        saved = read_env(self.path)
        self.assertEqual(image_changes(saved, DEFAULTS), {"WOK_IMAGE": DEFAULTS["WOK_IMAGE"]})
        self.assertEqual(image_changes(dict(saved, ROOM_BUNDLE_SHA256="a" * 64), DEFAULTS), {})

    def test_fallback_validation_before_gateway_replacement(self):
        gateway = {"PUBLIC_HOST": "room.test", "FRAY_RELAY_FALLBACKS": "wss://other.test/fray/relay"}
        services = {"gateway": {"environment": gateway}}
        check_fallbacks(ROOT, services)
        gateway["FRAY_RELAY_FALLBACKS"] = "wss://room.test/fray/relay"
        with self.assertRaises(subprocess.CalledProcessError):
            check_fallbacks(ROOT, services)

    def test_missing_local_bundle_blocks_before_updating_files(self):
        import json
        self.path.write_text("ROOM_BUNDLE_SHA256=" + "a"*64 + "\nWILDBLOOM_IMAGE=" +
                             next(iter(OLD_DEFAULTS["WILDBLOOM_IMAGE"])) + "\n")
        original = self.path.read_bytes()
        def run(cmd, env, **kwargs):
            if "config" in cmd:
                services = {"spry": {"image": "local:bundle", "pull_policy": "never"},
                            "wildbloom": {"image": env.get("WILDBLOOM_IMAGE", read_env(self.path)["WILDBLOOM_IMAGE"])}}
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"services": services}))
            self.assertEqual(cmd[:3], ("docker", "image", "inspect"))
            raise subprocess.CalledProcessError(1, cmd)
        with patch("upgrade.subprocess.run", side_effect=run), self.assertRaises(subprocess.CalledProcessError):
            upgrade(self.root, True)
        self.assertEqual(original, self.path.read_bytes())

    def test_preflight_and_idempotent_migration(self):
        import json
        calls = []
        def run(cmd, env, **kwargs):
            calls.append(cmd)
            image = env.get("WOK_IMAGE", read_env(self.path)["WOK_IMAGE"])
            result = ""
            if "config" in cmd:
                result = json.dumps({"services": {"wok": {"image": image, "healthcheck": {"test": ["probe"]}},
                                                  "spry": {"image": "custom:1"}}})
            if "ps" in cmd:
                result = "wok\n"
            if "--help" in cmd:
                result = usage
            return subprocess.CompletedProcess(cmd, 0, stdout=result)

        with patch("upgrade.subprocess.run", side_effect=run):
            upgrade(self.root, False)
            self.assertTrue(all("config" in call for call in calls))
            usage = "wokd --config"
            with self.assertRaisesRegex(ValueError, "lacks"):
                upgrade(self.root, True)
            self.assertFalse(any("up" in call for call in calls))
            self.assertEqual(self.path.read_bytes(), self.text.encode())
            usage = "wokd probe --config <file>"
            upgrade(self.root, True)
            self.assertEqual(self.path.read_bytes(), self.text.replace(OLD_WOK, DEFAULTS["WOK_IMAGE"]).encode())
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(calls[-1][-1], "wok")
            self.assertIn("--no-deps", calls[-1])
            self.assertNotIn("spry", calls[-1])
            upgrade(self.root, True)
            self.assertEqual((self.root / "backup/pre-upgrade.env").read_bytes(), self.text.encode())

    @unittest.skipUnless(os.environ.get("FORGESWORN_TEST_DOCKER") == "1", "disposable Wok upgrade")
    def test_rc14_to_current_probe(self):
        project = "upgrade" + uuid.uuid4().hex[:12]
        self.path.write_text(f"WOK_IMAGE={OLD_WOK}\n")
        shutil.copytree(ROOT / "bin", self.root / "bin")
        shutil.copytree(ROOT / "certbot", self.root / "certbot")
        (self.root / "compose.yaml").write_text(f"""name: {project}
services:
  wok:
    image: ${{WOK_IMAGE}}
    network_mode: none
    volumes:
      - ./wokd.toml:/etc/wokd/wokd.toml:ro
      - wok-data:/data
    healthcheck:
      test: ["CMD", "/usr/local/bin/wokd", "probe", "--config", "/etc/wokd/wokd.toml"]
      interval: 1s
      retries: 5
volumes:
  wok-data: {{}}
""")
        def run(*args, check=True):
            return subprocess.run(args, cwd=self.root, capture_output=True, text=True, check=check, timeout=180,
                                  env=dict(os.environ, COMPOSE_PROJECT_NAME=project))
        config = run(sys.executable, "-B", "bin/wok-config.py", "rooms.example.org", "ab"*32)
        (self.root / "wokd.toml").write_text(config.stdout)
        (self.root / "wokd.toml").chmod(0o644)
        self.addCleanup(run, "docker", "compose", "down", "-v")
        run("docker", "compose", "up", "-d")
        run("./bin/forgesworn-node", "upgrade", "--apply")
        self.assertEqual(read_env(self.path)["WOK_IMAGE"], DEFAULTS["WOK_IMAGE"])
        run("docker", "compose", "exec", "-T", "wok", "/usr/local/bin/wokd", "probe",
            "--config", "/etc/wokd/wokd.toml")

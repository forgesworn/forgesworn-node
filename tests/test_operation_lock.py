"""Cross-process interlocks for host commands, scheduled renewal and the open dashboard."""
import importlib.util
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "bin"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, SOURCE / "bin" / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


admin = load("node_admin", "node-admin.py")
setup = load("node_setup", "setup.py")


class OperationLockTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for directory in ("bin", "caddy", "certbot"):
            shutil.copytree(SOURCE / directory, self.root / directory)
        shutil.copyfile(SOURCE / ".env.example", self.root / ".env.example")
        self.cli = self.root / "bin/forgesworn-node"
        self.env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"}
        (self.root / ".env").write_text("PUBLIC_HOST=node.example.org\nADMIN_HOST=admin.example.org\n"
                                      "ACME_EMAIL=owner@example.org\n")
        self.tls = self.root / "state/tls"
        self.tls.mkdir(parents=True)
        for name in ("fullchain.pem", "privkey.pem", "turn-fullchain.pem", "turn-privkey.pem"):
            (self.tls / name).write_text("old")
        (self.root / "state/spry-turn-secret").write_text("fixture")
        self.store = self.root / "caddy-store"
        self.store.mkdir()
        self.env["CADDY_STORE"] = str(self.store)
        for name in ("node.example.org", "turn.node.example.org"):
            for suffix in ("crt", "key"):
                (self.store / f"{name}.{suffix}").write_text("new")
        if sys.platform == "darwin":
            stat = self.root / "stat"
            stat.write_text('#!/bin/sh\ncase "$2" in %u) id -u ;; %g) id -g ;; esac\n')
            stat.chmod(0o700)
        # Synchronise with the exact moment the holder is inside a Docker command.
        docker = self.root / "docker"
        docker.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = " ".join(sys.argv[1:])
root = Path(__file__).parent
with (root / "docker.calls").open("a") as log: print(args, file=log)
if os.getenv("BLOCK_COMMAND") and os.environ["BLOCK_COMMAND"] in args:
    print("holding", flush=True)
    input()
if "config --format json" in args:
    print(json.dumps({"name":"fixture", "volumes":{k+"-state":{"name":k} for k in ("spry","wok","wildbloom")}}))
if "--filter label=com.docker.compose.service=certbot" in args and (root / "orphan-certbot").exists():
    print("fixture-id")
''')
        docker.chmod(0o700)

    def command(self, *args):
        return subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True, timeout=5)

    def blocked_by_holder(self, cmd, block):
        with subprocess.Popen(cmd, env={**self.env, "BLOCK_COMMAND": block}, cwd=self.root,
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as holder:
            try:
                self.assertTrue(select.select([holder.stdout], [], [], 5)[0])
                self.assertEqual(holder.stdout.readline().strip(), "holding")
                before = (self.root / "docker.calls").read_text()
                for op in ("backup", "restore", "up", "down", "restart"):
                    with self.subTest(op=op):
                        result = self.command(self.cli, op)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("Another node operation", result.stderr)
                with patch.object(admin, "ASSETS", self.root / "admin"):
                    with self.assertRaises(admin.AdminError) as conflict:
                        admin.Operator(["docker", "compose"]).restart("gateway")
                    self.assertEqual(conflict.exception.status, 409)
                self.assertEqual((self.root / "docker.calls").read_text(), before)
                self.assertFalse((self.root / "backup/.restore").exists())
            finally:
                _, errors = holder.communicate("\n", timeout=5)
            self.assertEqual(holder.returncode, 0, errors)

    def test_inflight_certbot_blocks_backup_restore_and_restart(self):
        self.blocked_by_holder([self.cli, "renew"], "certbot renew")

    def test_independent_caddy_timer_holds_lock_and_obeys_interrupted_restore(self):
        caddy = ["bash", str(self.root / "caddy/sync-certs.sh")]
        self.blocked_by_holder(caddy, "restart spry gateway")
        (self.root / "backup/.restore").mkdir(parents=True)
        result = self.command(*caddy)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restore --recover", result.stderr)

    def test_shared_cli_sync_takes_lock_only_in_publisher(self):
        with (self.root / ".env").open("a") as out:
            out.write("SHARED_PROXY=true\n")
        # The sudo shim stands in for an already-authorised privilege change.
        sudo = self.root / "sudo"
        sudo.write_text('#!/bin/sh\nexec "$@"\n')
        sudo.chmod(0o700)
        self.blocked_by_holder([self.cli, "renew"], "restart spry gateway")

    def test_backup_requires_idle_certbot_and_a_completed_publication(self):
        orphan = self.root / "orphan-certbot"
        orphan.touch()
        for command in ("backup", "restore"):
            args = [self.cli, command, "fixture.enc"] if command == "restore" else [self.cli, command]
            self.assertIn("Certbot container is still running", self.command(*args).stderr)
        orphan.unlink()
        (self.tls / ".restart-pending").touch()
        self.assertIn("unfinished", self.command(self.cli, "backup").stderr)
        # Recovery remains usable with failed certificate publication and no CA.
        self.assertEqual(self.command(self.cli, "restore", "--recover").returncode, 0)

    def test_setup_can_run_locked_init_and_up(self):
        args = ["setup.py", "setup", "--non-interactive", "--self-signed", "--skip-verify",
                "--public-host", "node.example.org", "--public-ip", "8.8.8.8", "--owner-key", "ab" * 32,
                "--control-relays", "wss://relay.example.test"]
        with patch.object(setup, "ROOT", self.root), patch.object(setup, "ENV", self.root / ".env"), \
             patch.object(setup, "COMMAND", self.cli), patch.object(setup, "preflight"), \
             patch.dict(os.environ, self.env), patch.object(sys, "argv", args):
            setup.main()
        calls = (self.root / "docker.calls").read_text()
        self.assertIn("config --quiet", calls)
        self.assertIn("up -d --wait", calls)

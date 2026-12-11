"""Run the disposable Docker restore tests with FORGESWORN_TEST_DOCKER=1."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid


SOURCE = Path(__file__).resolve().parents[1]
IMAGE = "debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2"
ROOM_HOST = "rooms.example.org"
OLD_RELAY_IP = "192.0.1.243"
NEW_RELAY_IP = "192.0.1.246"


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("systemd-analyze"),
                     "requires systemd-analyze on Linux")
class ScheduledBackupTest(unittest.TestCase):
    def test_systemd_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            units = []
            for extension in ("service", "timer"):
                file = Path(tmp) / f"forgesworn-node-backup.{extension}"
                template = (SOURCE / "certbot" / file.name).read_text()
                if extension == "service":
                    self.assertIn("StandardInput=file:/etc/forgesworn-node/backup-passphrase", template)
                    self.assertIn("ExecStart=/opt/forgesworn-node/bin/forgesworn-node backup", template)
                file.write_text(template.replace("/opt/forgesworn-node", str(SOURCE)))
                units.append(file)
            subprocess.run(["systemd-analyze", "verify", *units], check=True, timeout=20)


@unittest.skipUnless(os.environ.get("FORGESWORN_TEST_DOCKER") == "1", "disposable Docker fixtures")
class RestoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = "restoretest" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ, FORGESWORN_BACKUP_PASSWORD="fixture", FORGESWORN_RESTORE_YES="1")
        self.cli = self.root / "bin/forgesworn-node"
        shutil.copytree(SOURCE / "bin", self.root / "bin")
        self.compose = ["docker", "compose", "--env-file", ".env"]
        self.entries = ("spry", "wildbloom", "wok")

    def command(self, *args, check=True, env=None):
        result = subprocess.run(args, cwd=self.root, env=env or self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        if check and result.returncode:
            self.fail(f"{args} failed\n{result.stdout}")
        return result

    def install(self, managed, with_dependency=False, git=False):
        settings = f"ROOM_BUNDLE_SHA256=fixture\nPUBLIC_HOST={ROOM_HOST}\nPUBLIC_IP={NEW_RELAY_IP}\n" if managed else ""
        (self.root / ".env").write_text(settings + ("GIT_NODE=true\n" if git else ""))
        self.entries = ("spry", "wildbloom", "wok")
        self.compose = ["docker", "compose", "--env-file", ".env"]
        if managed:
            self.entries = ("spry", "wildbloom")
            (self.root / "compose.rooms.yaml").write_text("services: {}\n")
        if git:
            self.entries = (*self.entries, "git")
            (self.root / "compose.git.yaml").write_text(
                f"services:\n  git:\n    image: {IMAGE}\n    network_mode: none\n"
                "    command: [sleep, infinity]\n    volumes: [git-state:/data]\n")
            self.compose.extend(["-f", "compose.yaml", "-f", "compose.git.yaml"])
        state = self.root / "state"
        (state / "tls").mkdir(parents=True)
        for prefix in ("", "turn-"):
            for name in ("privkey", "fullchain"):
                (state / f"tls/{prefix}{name}.pem").write_text("original")
        if not managed:
            for name in ("wokd.toml", "spry-turn-secret"):
                (state / name).write_text("original")
        (state / ".original").touch()
        mounts = "".join(f"      - {entry}-state:/{entry}\n" for entry in self.entries)
        volumes = "".join(f"  {entry}-state: {{}}\n" for entry in self.entries)
        dependency = (f"  other:\n    image: {IMAGE}\n    network_mode: none\n"
                      "    command: [sleep, infinity]\n" if with_dependency else "")
        depends = "    depends_on: [other]\n" if with_dependency else ""
        (self.root / "compose.yaml").write_text(
            f"name: {self.project}\nservices:\n{dependency}  spry:\n{depends}    image: {IMAGE}\n"
            "    network_mode: none\n    command: [sleep, infinity]\n"
            "    environment:\n      PUBLIC_HOST: ${PUBLIC_HOST:-}\n      PUBLIC_IP: ${PUBLIC_IP:-}\n"
            "    healthcheck:\n      test: [CMD-SHELL, 'test -s /identity && ! test -f /spry/fail']\n"
            "      interval: 1s\n      timeout: 1s\n      retries: 1\n"
            "    volumes:\n      - ./state/tls/privkey.pem:/identity:ro\n"
            + mounts + "      - certbot-webroot:/webroot\nvolumes:\n" + volumes + "  certbot-webroot: {}\n")
        self.addCleanup(self.command, *self.compose, "down", "-v")
        self.command(*self.compose, "up", "-d", "--wait")
        script = ['echo retained > /webroot/proof']
        for entry in self.entries:
            script.append(f"echo original > /{entry}/value")
            script.append(f"touch /{entry}/.original")
            script.append(f"chmod 600 /{entry}/value && chown 1777:1999 /{entry}/value")
        if managed:
            script.append("mkdir -p /spry/managed && echo '{}' >/spry/managed/node.json")
        self.command(*self.compose, "exec", "-T", "spry", "sh", "-ec", "\n".join(script))

    def archive(self, failed=False, room_configuration=None):
        # Produce a v1 archive independently of the new restore implementation.
        path = self.root / "candidate.tar"
        with tarfile.open(path, "w") as arc:
            arc.add(self.root / "state", arcname="state", filter=lambda e: None if e.name.endswith(".original") else e)
            identity = tarfile.TarInfo("state/tls/privkey.pem")
            identity.mode, identity.size = 0o644, len(b"candidate")
            arc.addfile(identity, io.BytesIO(b"candidate"))
            for entry in self.entries:
                node = tarfile.TarInfo(entry)
                node.type = tarfile.DIRTYPE
                node.mode = 0o755
                arc.addfile(node)
                value = tarfile.TarInfo(entry + "/value")
                value.size = len(b"candidate")
                value.mode, value.uid, value.gid = 0o640, 2444, 2555
                # The recipient helper resolves these names to UID/GID 0.
                # The archived numeric owner is authoritative on restore.
                value.uname = value.gname = "root"
                arc.addfile(value, io.BytesIO(b"candidate"))
            if "wok" not in self.entries:
                node = tarfile.TarInfo("spry/managed/node.json")
                contents = json.dumps(room_configuration or {}).encode()
                node.mode, node.uid, node.gid = 0o600, 10001, 10001
                node.size = len(contents)
                arc.addfile(node, io.BytesIO(contents))
            if failed:
                arc.addfile(tarfile.TarInfo("spry/fail"))
        self.command("sh", "-ec", 'ROOT=.; . ./bin/backup.sh; backup_password; backup_encrypt candidate.tar candidate.enc')
        return self.root / "candidate.enc"

    def assert_data(self, original):
        value = "original" if original else "candidate"
        expected_stat = "600:1777:1999" if original else "640:2444:2555"
        self.assertEqual((self.root / "state/.original").exists(), original)
        script = ["test \"$(cat /webroot/proof)\" = retained", f'test "$(cat /identity)" = {value}']
        for entry in self.entries:
            script.extend([f'test "$(cat /{entry}/value)" = {value}',
                           f'test "$(stat -c %a:%u:%g /{entry}/value)" = {expected_stat}',
                           ("" if original else "! ") + f"test -f /{entry}/.original"])
        self.command(*self.compose, "exec", "-T", "spry", "sh", "-ec", "\n".join(script))
        self.assertFalse((self.root / "backup/.restore").exists())

    def test_default_healthy(self):
        self.install(managed=False)
        archive = self.archive()
        (self.root / "state/tls/.restart-pending").touch()
        self.command(self.cli, "restore", archive)
        self.assert_data(original=False)

    def test_managed_health_failure_rolls_back(self):
        self.install(managed=True)
        result = self.command(self.cli, "restore", self.archive(failed=True), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhealthy", result.stdout)
        self.assert_data(original=True)

    def test_managed_rebind_health_failure_rolls_back(self):
        self.install(managed=True)
        archive = self.archive(failed=True, room_configuration={"v": 1, "hosting": "rented",
                                                                "host": ROOM_HOST, "relayIp": OLD_RELAY_IP})
        result = self.command(self.cli, "restore", "--rebind-relay-ip", archive, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhealthy", result.stdout)
        self.assert_data(original=True)
        stored = self.command(*self.compose, "exec", "-T", "spry", "cat", "/spry/managed/node.json")
        self.assertEqual(json.loads(stored.stdout), {})

    def test_managed_restore_onto_fresh_install(self):
        self.install(managed=True)
        archive = self.archive()
        self.command(*self.compose, "down", "-v")
        shutil.rmtree(self.root / "state")
        self.command(self.cli, "restore", archive)
        result = self.command(*self.compose, "exec", "-T", "spry", "cat", "/spry/value", "/identity")
        self.assertEqual(result.stdout, "candidatecandidate")
        self.assertFalse((self.root / "backup/.restore").exists())

    def test_failed_restore_returns_destination_to_an_empty_install(self):
        self.install(managed=True)
        archive = self.archive(failed=True)
        self.command(*self.compose, "down", "-v")
        shutil.rmtree(self.root / "state")
        result = self.command(self.cli, "restore", archive, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhealthy", result.stdout)
        self.assertFalse((self.root / "backup/.restore").exists())
        self.assertFalse((self.root / "state").exists())
        self.assertFalse(self.command(*self.compose, "ps", "-aq").stdout.strip())

    def test_backup_round_trip_and_early_rejections(self):
        self.install(managed=False)
        certbot = self.command("docker", "run", "--rm", "-d", "--network", "none",
                               "--label", f"com.docker.compose.project={self.project}",
                               "--label", "com.docker.compose.service=certbot", IMAGE, "sleep", "120").stdout.strip()
        try:
            refused = self.command(self.cli, "backup", check=False)
            self.assertIn("Certbot container is still running", refused.stdout)
        finally:
            self.command("docker", "rm", "-f", certbot)
        self.command(self.cli, "backup")
        archive, = list((self.root / "backup").glob("*.tar.enc"))
        for path in (archive, archive.with_name(archive.name + ".meta")):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.stat().st_uid, os.getuid())
        result = self.command(self.cli, "restore", archive, check=False,
                              env=dict(self.env, FORGESWORN_BACKUP_PASSWORD="incorrect"))
        self.assertIn("authentication failed", result.stdout)
        self.assert_data(original=True)
        self.command(*self.compose, "exec", "-T", "spry", "sh", "-ec", "echo changed >/spry/value")
        self.command(self.cli, "restore")
        self.assert_data(original=True)

    def test_backup_preserves_a_fully_stopped_project(self):
        self.install(managed=False)
        self.command(*self.compose, "stop")
        self.command(self.cli, "backup")
        self.assertFalse(self.command(*self.compose, "ps", "--status", "running", "-q").stdout.strip())
        self.assertEqual(len(list((self.root / "backup").glob("*.tar.enc"))), 1)

    def test_backup_resumes_only_previous_writers_before_encryption(self):
        self.install(managed=True, with_dependency=True)
        self.command(*self.compose, "stop", "other")
        # Record the actual running service names as encryption begins.
        shim = self.root / "shim"
        shim.mkdir()
        wrapper = shim / "openssl"
        wrapper.write_text('#!/bin/sh\ndocker compose --env-file .env ps --status running --services > services\n'
                           f'exec "{shutil.which("openssl")}" "$@"\n')
        wrapper.chmod(0o755)
        env = {k: v for k, v in self.env.items() if k != "FORGESWORN_BACKUP_PASSWORD"}
        env["PATH"] = f"{shim}:{env['PATH']}"
        subprocess.run([self.cli, "backup"], input="fixture\n", text=True, check=True,
                       cwd=self.root, env=env, timeout=120, capture_output=True)
        self.assertEqual((self.root / "services").read_text().split(), ["spry"])
        self.assertEqual(self.command(*self.compose, "ps", "--status", "running", "--services").stdout.split(),
                         ["spry"])
        self.assert_data(original=True)
        self.assertIn("staging", self.command(self.cli, "backup-check").stdout)

    def test_snapshot_failure_and_interruption_recover_the_running_selection(self):
        self.install(managed=False, with_dependency=True)
        self.command(*self.compose, "stop", "other")
        shim = self.root / "shim"
        shim.mkdir()
        wrapper = shim / "docker"
        for interrupt in (False, True):
            failure = 'kill -KILL "$PPID"; ' if interrupt else ''
            wrapper.write_text('#!/bin/sh\ncase "$*" in *"tar -C /live -cpf /backup/bundle.tar"*) '
                               + failure + 'exit 1;; esac\n' + f'exec "{shutil.which("docker")}" "$@"\n')
            wrapper.chmod(0o755)
            result = self.command(self.cli, "backup", check=False,
                                  env=dict(self.env, PATH=f"{shim}:{self.env['PATH']}"))
            self.assertNotEqual(result.returncode, 0)
            if interrupt:
                self.assertTrue((self.root / "backup/.restore/transaction.json").exists(), result.stdout)
                self.command(self.cli, "restore", "--recover")
            self.assertEqual(self.command(*self.compose, "ps", "--status", "running", "--services").stdout.split(),
                             ["spry"])
            self.assert_data(original=True)
            self.assertFalse(list((self.root / "backup").glob("*.tar.enc*")))

    def test_backup_check_rehearses_staging_without_touching_live_services(self):
        self.install(managed=False)
        archive = self.archive()
        ident = self.command(*self.compose, "ps", "-q", "spry").stdout.strip()

        def started():
            return self.command("docker", "inspect", "--format", "{{.State.StartedAt}}", ident).stdout

        before = started()
        self.assertIn("staging", self.command(self.cli, "backup-check", archive).stdout)
        refused = self.command(self.cli, "backup-check", archive, check=False,
                               env=dict(self.env, FORGESWORN_BACKUP_PASSWORD="incorrect"))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("authentication failed", refused.stdout)
        # A correctly authenticated archive with a missing required file
        # must still fail the rehearsal.
        (self.root / "state/wokd.toml").unlink()
        incomplete = self.archive()
        (self.root / "state/wokd.toml").write_text("original")
        self.assertNotEqual(self.command(self.cli, "backup-check", incomplete, check=False).returncode, 0)
        self.assertEqual(started(), before)
        self.assert_data(original=True)

    def test_git_volume_is_backed_up_and_restored(self):
        self.install(managed=False, git=True)
        self.command(*self.compose, "stop", "git")
        self.command(self.cli, "backup")
        self.command(self.cli, "backup-check")
        self.assertEqual(self.command(*self.compose, "ps", "--status", "running", "--services").stdout.strip(), "spry")
        self.command(*self.compose, "exec", "-T", "spry", "sh", "-ec", "echo changed >/git/value")
        self.command(self.cli, "restore")
        self.assert_data(original=True)

    def test_managed_git_volume_is_backed_up_and_restored(self):
        self.install(managed=True, git=True)
        self.command(self.cli, "backup")
        self.command(self.cli, "backup-check")
        self.command(*self.compose, "exec", "-T", "spry", "sh", "-ec", "echo changed >/git/value")
        self.command(self.cli, "restore")
        self.assert_data(original=True)

    def test_archive_and_profile_must_agree_about_the_git_volume(self):
        for node_has_git in (False, True):
            with self.subTest(node_has_git=node_has_git):
                self.install(managed=False, git=node_has_git)
                node_entries = self.entries
                self.entries = ("spry", "wildbloom", "wok") + (() if node_has_git else ("git",))
                archive = self.archive()
                self.entries = node_entries
                self.assertNotEqual(self.command(self.cli, "backup-check", archive, check=False).returncode, 0)
                result = self.command(self.cli, "restore", archive, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assert_data(original=True)
                self.command(*self.compose, "down", "-v")
                shutil.rmtree(self.root / "state")
                shutil.rmtree(self.root / "backup", ignore_errors=True)

    def test_managed_restore_rebinds_only_the_relay_ip(self):
        self.install(managed=True)
        configuration = {"v": 1, "hosting": "rented", "host": ROOM_HOST, "relayIp": OLD_RELAY_IP,
                         "turnPorts": {"udpTcp": 3478, "tls": 5349}, "origins": ["https://kithmoot.app"]}
        archive = self.archive(room_configuration=configuration)
        original = archive.read_bytes()
        self.command(self.cli, "restore", "--rebind-relay-ip", archive)
        self.assert_data(original=False)
        stored = self.command(*self.compose, "exec", "-T", "spry", "cat", "/spry/managed/node.json").stdout
        self.assertEqual(json.loads(stored), dict(configuration, relayIp=NEW_RELAY_IP))
        mode = self.command(*self.compose, "exec", "-T", "spry", "stat", "-c", "%a:%u:%g",
                            "/spry/managed/node.json").stdout.strip()
        self.assertEqual(mode, "600:10001:10001")
        self.assertEqual(archive.read_bytes(), original)

    def test_managed_restore_rejects_another_hostname_before_stopping(self):
        self.install(managed=True)
        archive = self.archive(room_configuration={"v": 1, "hosting": "rented",
                                                  "host": "another.example.org", "relayIp": OLD_RELAY_IP})
        before = self.command(*self.compose, "ps", "-q").stdout
        result = self.command(self.cli, "restore", "--rebind-relay-ip", archive, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires the backup's PUBLIC_HOST", result.stdout)
        self.assertEqual(self.command(*self.compose, "ps", "-q").stdout, before)
        self.assert_data(original=True)

    def test_managed_restore_rejects_a_running_node_with_an_earlier_ip(self):
        self.install(managed=True)
        archive = self.archive(room_configuration={"v": 1, "hosting": "rented",
                                                   "host": ROOM_HOST, "relayIp": OLD_RELAY_IP})
        before = self.command(*self.compose, "ps", "-q").stdout
        result = self.command(self.cli, "restore", "--rebind-relay-ip", archive, check=False,
                              env=dict(self.env, PUBLIC_IP="192.0.1.247"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("running managed node uses a different", result.stdout)
        self.assertEqual(self.command(*self.compose, "ps", "-q").stdout, before)
        self.assert_data(original=True)

    def test_backup_refuses_a_missing_source_without_creating_an_empty_volume(self):
        self.install(managed=False)
        self.command(*self.compose, "down")
        volume = self.project + "_wildbloom-state"
        self.command("docker", "volume", "rm", volume)
        result = self.command(self.cli, "backup", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing backup source volume(s): " + volume, result.stdout)
        self.assertNotEqual(self.command("docker", "volume", "inspect", volume, check=False).returncode, 0)
        self.assertFalse(list((self.root / "backup").glob("*.tar.enc")))

    def test_failed_original_snapshot_leaves_writers_and_state_intact(self):
        self.install(managed=False)
        archive = self.archive()
        shim = self.root / "shim"
        shim.mkdir()
        docker = shutil.which("docker")
        wrapper = shim / "docker"
        wrapper.write_text('#!/bin/sh\ncase "$*" in *"tar -C /live -cpf /backup/original.tar"*) '
                           'echo "No space left on device" >&2; exit 1;; esac\n' + f'exec "{docker}" "$@"\n')
        wrapper.chmod(0o755)
        result = self.command(self.cli, "restore", archive, check=False,
                              env=dict(self.env, PATH=str(shim) + ":" + self.env["PATH"]))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No space left", result.stdout)
        self.assert_data(original=True)

    def test_killed_restore_is_recoverable(self):
        self.install(managed=False)
        archive = self.archive()
        shim = self.root / "shim"
        shim.mkdir()
        docker = shutil.which("docker")
        wrapper = shim / "docker"
        # Kill the restore controller after the replacement has been written,
        # just before Compose checks it. The recovery invocation uses real Docker.
        wrapper.write_text('#!/bin/sh\ncase " $* " in *" up -d --wait "*) kill -KILL "$PPID"; exit 1;; esac\n'
                           + f'exec "{docker}" "$@"\n')
        wrapper.chmod(0o755)
        result = self.command(self.cli, "restore", archive, check=False,
                              env=dict(self.env, PATH=str(shim) + ":" + self.env["PATH"]))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.root / "backup/.restore/original.tar").is_file(), result.stdout)
        blocked = self.command(self.cli, "backup", check=False)
        self.assertIn("restore --recover", blocked.stdout)
        self.command(self.cli, "restore", "--recover")
        self.assert_data(original=True)
        self.command(self.cli, "restore", "--recover")

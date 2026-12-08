"""Exercise the Link Home certificate command in an isolated installation."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOST = "room.example.test"
MANIFEST = "a" * 64
DESTINATIONS = ("fullchain.pem", "privkey.pem", "turn-fullchain.pem", "turn-privkey.pem")
PS = "ps --all --format {{.Service}} {{.State}}"
SPRY = "restart --no-deps spry"
GATEWAY = "restart --no-deps gateway"
ACTIVITY = "exec -T spry /opt/kithmoot-node/runtime/bin/node --input-type=module -"


class LinkTlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        certificates = tempfile.TemporaryDirectory()
        cls.addClassCleanup(certificates.cleanup)
        cls.certificates = Path(certificates.name)

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cls.certificates, check=True, capture_output=True)

        def request(name, subject=HOST):
            if name in ("ecdsa", "unsupported"):
                curve = "prime256v1" if name == "ecdsa" else "secp521r1"
                openssl("ecparam", "-name", curve, "-param_enc", "named_curve", "-genkey", "-noout",
                        "-out", f"{name}.key")
                openssl("req", "-new", "-key", f"{name}.key", "-subj", f"/CN={subject}", "-out", f"{name}.csr")
            else:
                openssl("req", "-new", "-newkey", "rsa:2048",
                        "-nodes", "-subj", f"/CN={subject}", "-keyout", f"{name}.key", "-out", f"{name}.csr")

        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-sha256", "-days", "2", "-subj", "/CN=link test root", "-keyout", "root.key", "-out", "root.pem",
                "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
                "-addext", "subjectKeyIdentifier=hash")
        request("intermediate", "link test intermediate")
        extensions = cls.certificates / "extensions"
        extensions.write_text("basicConstraints=critical,CA:TRUE,pathlen:0\n"
                              "keyUsage=critical,keyCertSign\nsubjectKeyIdentifier=hash\n"
                              "authorityKeyIdentifier=keyid,issuer\n")
        openssl("x509", "-req", "-in", "intermediate.csr", "-CA", "root.pem", "-CAkey", "root.key",
                "-set_serial", "1", "-sha256", "-days", "2", "-extfile", "extensions", "-out", "intermediate.pem")
        cases = {"first": f"DNS:{HOST},DNS:turn.{HOST}", "renewed": f"DNS:{HOST},DNS:turn.{HOST}",
                 "wildcard": f"DNS:{HOST},DNS:*.{HOST}", "wrong": f"DNS:{HOST},DNS:turn.other.test",
                 "cn-only": "DNS:turn." + HOST, "expired": f"DNS:{HOST},DNS:turn.{HOST}",
                 "ecdsa": f"DNS:{HOST},DNS:turn.{HOST}", "unsupported": f"DNS:{HOST},DNS:turn.{HOST}"}
        (cls.certificates / "ca.conf").write_text("[ca]\ndefault_ca=issuer\n[issuer]\n"
                                                 "database=index\nserial=serial\nnew_certs_dir=.\n"
                                                 "certificate=intermediate.pem\nprivate_key=intermediate.key\n"
                                                 "default_md=sha256\npolicy=leaf\n[leaf]\ncommonName=supplied\n")
        (cls.certificates / "index").touch()
        (cls.certificates / "serial").write_text("10\n")
        for serial, (name, san) in enumerate(cases.items(), 2):
            request(name)
            extensions.write_text("basicConstraints=critical,CA:FALSE\n"
                                  "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
                                  f"subjectAltName={san}\nauthorityKeyIdentifier=keyid,issuer\n")
            if name == "expired":
                openssl("ca", "-config", "ca.conf", "-batch", "-notext", "-in", f"{name}.csr",
                        "-startdate", "240101000000Z", "-enddate", "250101000000Z",
                        "-extfile", "extensions", "-out", f"{name}.pem")
            else:
                openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "intermediate.pem",
                        "-CAkey", "intermediate.key", "-set_serial", str(serial), "-sha256",
                        "-days", "2", "-extfile", "extensions", "-out", f"{name}.pem")
            (cls.certificates / f"{name} chain.pem").write_bytes(
                (cls.certificates / f"{name}.pem").read_bytes() + (cls.certificates / "intermediate.pem").read_bytes())

    def setUp(self):
        installation = tempfile.TemporaryDirectory()
        self.addCleanup(installation.cleanup)
        self.root = Path(installation.name)
        for package in ("bin", "certbot"):
            shutil.copytree(ROOT / package, self.root / package)
        self.tls = self.root / "state/tls"
        self.journal = self.tls / ".link-install.json"
        self.env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "ROOM_BUNDLE_SHA256": "wrong",
                    "SSL_CERT_FILE": str(self.certificates / "root.pem")}
        docker = self.root / "docker"
        docker.write_text(f'''#!/bin/sh
test "$ROOM_BUNDLE_SHA256" = '{MANIFEST}' || exit 3
printf '%s\\n' "$*" >> docker.arguments
shift 9
while [ "${{1:-}}" = -f ]; do shift 2; done
echo "$*" >> docker.calls
case "$*" in
    '{PS}') cat running ;;
    '{ACTIVITY}') cat >/dev/null; cat activity ;;
    'restart --no-deps '*) test "$*" != "$(cat fail-restart 2>/dev/null)" ;;
    *) exit 4 ;;
esac
''')
        docker.chmod(0o700)
        (self.root / "running").write_text("spry running\ngateway running\nwildbloom running\n")

    def run_cli(self, *args, env=None):
        return subprocess.run([self.root / "bin/forgesworn-node", *args], cwd=self.certificates,
                              env=self.env if env is None else env, capture_output=True, text=True, timeout=10)

    def install(self, name="first", *options, env=None, key=None, chain=None):
        return self.run_cli("install-tls", *options, chain or f"{name} chain.pem", key or f"{name}.key", env=env)

    def configure(self, contents=f"ROOM_LINK_HOME=true\nPUBLIC_HOST={HOST}\nROOM_BUNDLE_SHA256={MANIFEST}\n"):
        (self.root / ".env").write_text(contents)

    def calls(self):
        log = self.root / "docker.calls"
        return log.read_text().splitlines() if log.exists() else []

    def installed(self):
        return {name: ((self.tls / name).read_bytes(), (self.tls / name).stat().st_ino,
                       (self.tls / name).stat().st_mtime_ns) for name in DESTINATIONS}

    def assertPair(self, name):
        for index, destination in enumerate(DESTINATIONS):
            source = self.certificates / (f"{name} chain.pem" if index % 2 == 0 else f"{name}.key")
            self.assertEqual((self.tls / destination).read_bytes(), source.read_bytes())

    def first_install(self):
        result = self.install("first", "--public-host", HOST)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("first")

    def test_fresh_install_and_equal_files_leave_services_and_files_untouched(self):
        self.first_install()
        self.assertEqual(self.tls.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.tls.parent.stat().st_mode & 0o777, 0o700)
        initial = self.installed()
        self.assertEqual(self.install("first", "--public-host", HOST).returncode, 0)
        self.configure()
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.installed(), initial)

    def test_bad_chain_or_key_preserves_all_destinations(self):
        self.first_install()
        self.configure()
        before = self.installed()
        for name, options in [("wrong", {}), ("cn-only", {}), ("expired", {}), ("renewed", {"key": "first.key"}),
                              ("renewed", {"chain": "renewed.pem"}),
                              ("renewed", {"env": {**self.env, "SSL_CERT_FILE": os.devnull}})]:
            with self.subTest(name=name, options=set(options)):
                result = self.install(name, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Link Home TLS", result.stderr)
                self.assertEqual(self.installed(), before)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.journal.exists())
        result = self.install("wildcard")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("wildcard")

    def test_validates_spry_key_algorithm_before_publishing(self):
        self.first_install()
        self.configure()
        before = self.installed()
        result = self.install("unsupported")
        self.assertIn("Spry requires an RSA key", result.stderr)
        self.assertEqual(self.installed(), before)
        self.assertEqual(self.calls(), [])
        result = self.install("ecdsa")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("ecdsa")

    def test_configured_host_cannot_be_overridden_and_other_profiles_cannot_adopt(self):
        self.first_install()
        original = self.installed()
        self.configure()
        result = self.install("renewed", "--public-host", "other.example.test")
        self.assertIn("Use the installed Link Home hostname", result.stderr)
        for config in (f"PUBLIC_HOST={HOST}\nROOM_BUNDLE_SHA256={MANIFEST}\n",
                       f"PUBLIC_HOST={HOST}\nSHARED_PROXY=true\n", f"PUBLIC_HOST={HOST}\nSPRY_LOCAL_TEST=true\n"):
            self.configure(config)
            self.assertNotEqual(self.install("renewed", "--public-host", HOST).returncode, 0)
        self.configure(f"PUBLIC_HOST={HOST}\n")
        (self.root / "state/letsencrypt/live").mkdir(parents=True)
        self.assertNotEqual(self.install("renewed", "--public-host", HOST).returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.installed(), original)

    def test_rejects_insecure_tls_directory_before_staging_a_key(self):
        self.tls.mkdir(parents=True)
        self.tls.chmod(0o755)
        result = self.install("first", "--public-host", HOST)
        self.assertIn("state/tls must be a private directory", result.stderr)
        self.assertEqual(list(self.tls.iterdir()), [])
        self.assertEqual(self.calls(), [])

    def test_only_changed_running_service_restarts(self):
        self.first_install()
        self.configure()
        for name in ("fullchain.pem", "privkey.pem"):
            (self.tls / name).write_bytes(b"stale file")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [PS, GATEWAY])
        (self.root / "running").write_text("gateway running\n")
        result = self.install("renewed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("renewed")
        self.assertEqual(self.calls(), [PS, GATEWAY, PS, GATEWAY])

    def test_guard_checks_relay_activity_before_publication(self):
        self.first_install()
        self.configure()
        initial = self.installed()
        self.assertEqual(self.install("first", "--if-idle").returncode, 0)
        self.assertEqual(self.calls(), [])
        for status, message in [('{"ready":true,"allocations":2}', "2 active TURN allocations"),
                                ('{"ready":false,"allocations":0}', "unavailable"),
                                ('{"ready":true,"allocations":false}', "unavailable"),
                                ('invalid reply', "unavailable")]:
            with self.subTest(status=status):
                (self.root / "activity").write_text(status)
                result = self.install("renewed", "--if-idle")
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.installed(), initial)
                self.assertFalse(self.journal.exists())
        self.assertNotIn(SPRY, self.calls())
        self.assertNotIn(GATEWAY, self.calls())
        (self.root / "activity").write_text('{"ready":true,"allocations":0}')
        result = self.install("renewed", "--if-idle")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("renewed")
        self.assertEqual(self.calls()[-4:], [PS, ACTIVITY, SPRY, GATEWAY])

    def test_scheduled_install_warns_on_near_expiry_and_retries_after_a_call(self):
        self.first_install()
        self.configure(f"ROOM_LINK_HOME=true\nPUBLIC_HOST={HOST}\nROOM_BUNDLE_SHA256={MANIFEST}\nFRAY_RELAY=true\n")
        (self.root / "compose.override.yaml").touch()
        command = [self.root / "bin/renew-link-home.sh", "renewed chain.pem", "renewed.key"]
        (self.root / "activity").write_text('{"ready":true,"allocations":1}')
        busy = subprocess.run(command, cwd=self.certificates, env=self.env, capture_output=True, text=True)
        self.assertEqual(busy.returncode, 75, busy.stderr)
        self.assertIn("expires within seven days", busy.stderr)
        self.assertPair("first")
        self.assertEqual(self.calls(), [PS, ACTIVITY])

        (self.root / "activity").write_text('{"ready":true,"allocations":0}')
        idle = subprocess.run(command, cwd=self.certificates, env=self.env, capture_output=True, text=True)
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertPair("renewed")
        self.assertEqual(self.calls()[-4:], [PS, ACTIVITY, SPRY, GATEWAY])
        for args in (self.root / "docker.arguments").read_text().splitlines():
            self.assertIn("-f compose.link-home.yaml -f compose.winter-grid.yaml -f compose.override.yaml", args)

    def test_guard_preserves_pending_gateway_restart_while_busy(self):
        self.first_install()
        self.configure()
        failed = self.root / "fail-restart"
        failed.write_text(GATEWAY)
        self.assertNotEqual(self.install("renewed").returncode, 0)
        failed.unlink()
        pending = self.journal.read_bytes()
        result = self.install("renewed", "--if-idle")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("unavailable", result.stderr)
        self.assertEqual(self.journal.read_bytes(), pending)
        (self.root / "activity").write_text('{"ready":true,"allocations":1}')
        self.assertEqual(self.install("renewed", "--if-idle").returncode, 75)
        self.assertEqual(self.calls()[-4:], [PS, ACTIVITY, PS, ACTIVITY])
        (self.root / "activity").write_text('{"ready":true,"allocations":0}')
        self.assertEqual(self.install("renewed", "--if-idle").returncode, 0)
        self.assertEqual(self.calls()[-2:], [ACTIVITY, GATEWAY])
        self.assertFalse(self.journal.exists())

    def test_guard_defers_if_container_inventory_fails_or_a_reader_is_paused(self):
        self.first_install()
        self.configure()
        before = self.installed()
        running = self.root / "running"
        running.unlink()
        result = self.install("renewed", "--if-idle")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("Service status unavailable", result.stderr)
        running.write_text("spry paused\ngateway paused\n")
        result = self.install("renewed", "--if-idle")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("paused", result.stderr)
        self.assertEqual(self.calls(), [PS, PS])
        self.assertEqual(self.installed(), before)
        self.assertFalse(self.journal.exists())

    def test_guard_installs_with_both_readers_stopped(self):
        self.first_install()
        self.configure()
        (self.root / "running").write_text("spry exited\ngateway exited\n")
        result = self.install("renewed", "--if-idle")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("renewed")
        self.assertEqual(self.calls(), [PS])

    def test_retry_after_restart_failure_only_restarts_pending_reader(self):
        self.first_install()
        self.configure()
        failure = self.root / "fail-restart"
        failure.write_text(GATEWAY)
        self.assertNotEqual(self.install("renewed").returncode, 0)
        self.assertTrue(self.journal.exists())
        self.assertPair("renewed")
        for command in ("backup", "up", "restart"):
            with self.subTest(command=command):
                result = self.run_cli(command)
                self.assertIn("Interrupted Link Home TLS install", result.stderr)
        failure.unlink()
        result = self.install("renewed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [PS, SPRY, GATEWAY, GATEWAY])
        self.assertFalse(self.journal.exists())

    def test_retry_after_process_dies_during_publication(self):
        self.first_install()
        self.configure()
        script = '''import importlib.util, os, sys
from pathlib import Path
path = Path(sys.argv.pop(1))
sys.path.insert(0, str(path.parent))
spec = importlib.util.spec_from_file_location("install_tls", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
write_original = module.write_file
def write_file(path, data, mode):
    write_original(path, data, mode)
    if path.name == "turn-fullchain.pem":
        os._exit(99)
module.write_file = write_file
module.main()
'''
        killed = subprocess.run([sys.executable, "-B", "-c", script, self.root / "bin/install-tls.py",
                                 "renewed chain.pem", "renewed.key"], cwd=self.certificates, env=self.env,
                                capture_output=True, timeout=10)
        self.assertEqual(killed.returncode, 99, killed.stderr)
        self.assertTrue(self.journal.exists())
        self.assertEqual(self.calls(), [PS])
        result = self.install("renewed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertPair("renewed")
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.calls(), [PS, PS, SPRY, GATEWAY])

    def test_lock_unavailable_and_interrupted_restore_prevent_install(self):
        fd = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            result = self.install("first", "--public-host", HOST)
            self.assertIn("Another node operation", result.stderr)
        finally:
            os.close(fd)
        (self.root / "backup/.restore").mkdir(parents=True)
        result = self.install("first", "--public-host", HOST)
        self.assertIn("restore --recover", result.stderr)
        self.assertFalse(self.tls.exists())
        self.assertEqual(self.calls(), [])

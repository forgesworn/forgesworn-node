import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("standalone_setup", ROOT / "bin" / "setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


def bech32_npub(key):
    return setup.bech32_encode("npub", bytes.fromhex(key))


class BundleTest(unittest.TestCase):
    def test_fray_overlay_is_opt_in_for_standalone_and_managed_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            command = root / "bin" / "forgesworn-node"
            command.write_bytes((ROOT / "bin" / "forgesworn-node").read_bytes())
            (root / "bin" / "compose_profile.py").write_bytes((ROOT / "bin" / "compose_profile.py").read_bytes())
            docker = root / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            docker.chmod(0o700)
            override = root / "compose.override.yaml"
            manifest = f"ROOM_BUNDLE_SHA256={'ab' * 32}\n"
            for settings, files in [
                ("WINTER_GRID_RELAY=false\n", ""),
                ("WINTER_GRID_RELAY=true\n", " -f compose.yaml -f compose.winter-grid.yaml"),
                ("FRAY_RELAY=false\nWINTER_GRID_RELAY=true\n", ""),
                (manifest, " -f compose.yaml -f compose.rooms.yaml"),
                (manifest + "ROOM_LINK_HOME=true\n", " -f compose.yaml -f compose.rooms.yaml -f compose.link-home.yaml"),
                (manifest + "FRAY_RELAY=true\nROOM_LINK_HOME=true\n",
                 " -f compose.yaml -f compose.rooms.yaml -f compose.link-home.yaml -f compose.winter-grid.yaml"),
                ("GIT_NODE=false\n", ""),
                ("GIT_NODE=true\n", " -f compose.yaml -f compose.git.yaml"),
                (manifest + "FRAY_RELAY=true\nGIT_NODE=true\n",
                 " -f compose.yaml -f compose.rooms.yaml -f compose.winter-grid.yaml -f compose.git.yaml"),
            ]:
                (root / ".env").write_text(settings)
                for with_override in (False, True):
                    with self.subTest(settings=settings, with_override=with_override):
                        if with_override:
                            override.touch()
                        else:
                            override.unlink(missing_ok=True)
                        args = subprocess.check_output(
                            ["sh", str(command), "status"], env={"PATH": f"{root}:{os.environ['PATH']}"}, text=True
                        )
                        local = " -f compose.override.yaml" if files and with_override else ""
                        self.assertEqual(args.strip(), f"compose --env-file .env{files}{local} ps")

    def test_unfinished_restore_blocks_commands_that_can_change_the_node(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            command = root / "bin" / "forgesworn-node"
            command.write_bytes((ROOT / "bin" / "forgesworn-node").read_bytes())
            (root / "bin" / "compose_profile.py").write_bytes((ROOT / "bin" / "compose_profile.py").read_bytes())
            (root / "bin" / "setup.py").write_text('import sys\nprint(sys.argv[1])\n')
            (root / "bin" / "backup.sh").write_text('backup_restore() { printf "%s\\n" "$1"; }\n')
            (root / ".env").touch()
            (root / "backup" / ".restore").mkdir(parents=True)
            docker = root / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            docker.chmod(0o700)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}"}
            for subcommand in ("setup", "init", "up", "down", "admin", "pair", "restart",
                               "backup", "renew", "certify", "sync-certs", "restore"):
                with self.subTest(subcommand=subcommand):
                    result = subprocess.run(["sh", str(command), subcommand], env=env,
                                            text=True, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("restore --recover", result.stderr)
                    self.assertEqual(result.stdout, "")
            for args, expected in ((["status"], "compose --env-file .env ps"),
                                   (["verify"], "verify"), (["restore", "--recover"], "--recover")):
                result = subprocess.check_output(["sh", str(command), *args], env=env, text=True)
                self.assertEqual(result.strip(), expected)


class CertificateTest(unittest.TestCase):
    files = ("fullchain.pem", "privkey.pem", "turn-fullchain.pem", "turn-privkey.pem")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ("bin/forgesworn-node", "bin/compose_profile.py", "bin/operation_lock.py",
                     "certbot/deploy-hook.sh", "certbot/reload.sh", "caddy/sync-certs.sh"):
            destination = self.root / name
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes((ROOT / name).read_bytes())
        (self.root / ".env").write_text(
            "PUBLIC_HOST=node.example.org\nADMIN_HOST=admin.example.org\n"
            "ACME_EMAIL=owner@example.org\n"
        )
        self.tls = self.root / "state" / "tls"
        self.tls.mkdir(parents=True)
        (self.root / "state" / "spry-turn-secret").write_text("dummy secret\n")
        for name in self.files:
            (self.tls / name).write_text(f"bootstrap {name}\n")
        self.lineage = self.root / "lineage"
        self.lineage.mkdir()
        for name in self.files[:2]:
            (self.lineage / name).write_text(f"issued {name}\n")
        docker = self.root / "docker"
        docker.write_text('''#!/bin/sh
set -eu
printf '%s\\n' "$*"
case "$*" in
    *' --entrypoint '*) RENEWED_LINEAGE="$PWD/lineage" sh certbot/deploy-hook.sh "$PWD/state/tls" ;;
    *' restart spry gateway') test ! -f "$(dirname "$0")/fail-restart" ;;
esac
''')
        docker.chmod(0o700)

    def run_certificate_command(self, *args):
        return subprocess.run(
            ["sh", str(self.root / "bin" / "forgesworn-node"), *args],
            env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"},
            text=True, capture_output=True,
        )

    def test_certify_installs_the_active_lineage_before_restarting(self):
        result = self.run_certificate_command("certify")
        self.assertEqual(result.returncode, 0, result.stderr)
        acquire, install, restart = result.stdout.splitlines()
        self.assertIn("certbot certonly", acquire)
        self.assertIn("--cert-name node.example.org --keep-until-expiring", acquire)
        self.assertEqual(install, "compose --env-file .env run --rm --entrypoint "
                         "/etc/letsencrypt/renewal-hooks/deploy/forgesworn-node.sh "
                         "-e RENEWED_LINEAGE=/etc/letsencrypt/live/node.example.org certbot")
        self.assertEqual(restart, "compose --env-file .env restart spry gateway")
        for name in self.files:
            self.assertEqual((self.tls / name).read_bytes(),
                             (self.lineage / name.removeprefix("turn-")).read_bytes())

    def test_certify_can_replace_an_unexpired_certificate_after_changing_issuer(self):
        result = self.run_certificate_command("certify", "--force-renewal")
        self.assertEqual(result.returncode, 0, result.stderr)
        acquire, install, restart = result.stdout.splitlines()
        self.assertIn("--cert-name node.example.org --force-renewal", acquire)
        self.assertNotIn("--keep-until-expiring", acquire)
        self.assertIn("RENEWED_LINEAGE=/etc/letsencrypt/live/node.example.org", install)
        self.assertEqual(restart, "compose --env-file .env restart spry gateway")

    def test_forced_replacement_requires_dedicated_certify(self):
        for args in (("renew", "--force-renewal"), ("certify", "--server", "https://ca.example.org/dir")):
            with self.subTest(args=args):
                result = self.run_certificate_command(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")

        with (self.root / ".env").open("a") as config:
            config.write("SHARED_PROXY=true\n")
        result = self.run_certificate_command("certify", "--force-renewal")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Caddy", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_no_change_keeps_the_certificate_files_and_services_in_place(self):
        result = self.run_certificate_command("certify")
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = {path.name: path.stat() for path in self.tls.iterdir()}
        for command in ("renew", "certify"):
            with self.subTest(command=command):
                result = self.run_certificate_command(command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("restart", result.stdout)
                self.assertEqual({path.name: (path.stat().st_ino, path.stat().st_mtime_ns)
                                  for path in self.tls.iterdir()},
                                 {name: (stat.st_ino, stat.st_mtime_ns)
                                  for name, stat in installed.items()})

    def test_renew_retries_a_failed_restart_after_updating_the_files(self):
        failure = self.root / "fail-restart"
        failure.touch()
        result = self.run_certificate_command("renew")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restart spry gateway", result.stdout)
        for name in self.files:
            self.assertEqual((self.tls / name).read_bytes(),
                             (self.lineage / name.removeprefix("turn-")).read_bytes())

        failure.unlink()
        result = self.run_certificate_command("renew")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restart spry gateway", result.stdout)
        result = self.run_certificate_command("renew")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("restart", result.stdout)

    def test_shared_caddy_retries_a_failed_restart_and_leaves_matching_files_in_place(self):
        with (self.root / ".env").open("a") as env_file:
            env_file.write("SHARED_PROXY=true\nFRAY_RELAY=true\n")
        (self.root / "compose.override.yaml").touch()
        store = self.root / "caddy-store"
        store.mkdir()
        for host in ("node.example.org", "turn.node.example.org"):
            for suffix in ("crt", "key"):
                (store / f"{host}.{suffix}").write_text(f"issued {host}.{suffix}\n")
        stat = self.root / "stat"
        stat.write_text('#!/bin/sh\ncase "$2" in %u) id -u ;; %g) id -g ;; *) exit 2 ;; esac\n')
        stat.chmod(0o700)
        env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "CADDY_STORE": str(store)}
        cmd = ["bash", str(self.root / "caddy" / "sync-certs.sh")]
        failure = self.root / "fail-restart"
        failure.touch()
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-f compose.winter-grid.yaml -f compose.override.yaml restart spry gateway", result.stdout)
        installed = {name: (self.tls / name).stat().st_mtime_ns for name in self.files}
        self.assertEqual((self.tls / "turn-fullchain.pem").read_bytes(),
                         (store / "turn.node.example.org.crt").read_bytes())

        failure.unlink()
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restart spry gateway", result.stdout)
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual({name: (self.tls / name).stat().st_mtime_ns for name in self.files}, installed)


class GatewayTest(unittest.TestCase):
    def test_dedicated_gateway_routes_to_the_configured_turn_listener(self):
        stream = (ROOT / "gateway" / "stream.conf.template").read_text()
        compose = (ROOT / "compose.yaml").read_text()
        gateway = compose.split("\n  gateway:\n", 1)[1].split("\n  certbot:\n", 1)[0]
        self.assertIn("server ${PUBLIC_IP}:${SPRY_TLS_PORT};", stream)
        self.assertIn("PUBLIC_IP: ${PUBLIC_IP}", gateway)
        self.assertIn("SPRY_TLS_PORT: ${SPRY_TLS_PORT:-5349}", gateway)
        self.assertRegex(gateway, r"NGINX_ENVSUBST_FILTER: .*PUBLIC_IP.*SPRY_TLS_PORT")

    def test_every_service_caps_its_container_log(self):
        text = (ROOT / "compose.yaml").read_text()
        self.assertIn(
            'x-logging: &logging\n  driver: local\n  options:\n'
            '    max-size: "1m"\n    max-file: "1"\n    compress: "false"\n', text)
        services = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
        blocks = re.split(r"(?m)^  (?=[a-z][a-z0-9-]*:$)", services)[1:]
        self.assertGreaterEqual(len(blocks), 5)
        for block in blocks:
            self.assertIn("\n    logging: *logging\n", block, block.splitlines()[0])

    def test_the_gateway_logs_only_what_stops_it_starting(self):
        for name in ("nginx.conf", "nginx.shared.conf"):
            text = (ROOT / "gateway" / name).read_text()
            self.assertEqual(re.findall(r"(?m)^error_log .*$", text), ["error_log /dev/stderr emerg;"])
            self.assertIn("access_log off;", text)


class ValidationTest(unittest.TestCase):
    def test_verify_warns_about_the_stored_link_home_range_without_changing_settings(self):
        digest = "ab" * 32
        host = "node.example.org"
        profile = f"PUBLIC_HOST={host}\nROOM_LINK_HOME=true\nROOM_BUNDLE_SHA256={digest}\n"
        cases = (
            (49160, 32, "49160:49287", "32 Spry relay ports (49160:49191)"),
            (49500, 64, "49500:49563", "64 Spry relay ports (49500:49563)"),
            (49160, 128, "49160:49191", ""),
            (49500, 256, "49500:49755", ""),
            (65535, 2, "49160:49191", ""),
            (49160, True, "49160:49191", ""),
        )
        for first, count, setting, warning in cases:
            with self.subTest(first=first, count=count), tempfile.TemporaryDirectory() as directory:
                env = Path(directory) / ".env"
                original = profile + f"SPRY_RELAY_PORTS={setting}\n"
                env.write_text(original)
                stored = json.dumps({"host": host, "relayPortFirst": first, "relayPortCount": count})
                with mock.patch.object(sys, "argv", ["setup.py", "verify", "--public-host", host]), \
                     mock.patch.object(setup, "ENV", env), mock.patch.object(setup, "verify") as verify, \
                     mock.patch.object(setup.subprocess, "check_output", return_value=stored) as read_config, \
                     mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    setup.main()

                read_config.assert_called_once()
                self.assertEqual(read_config.call_args.args[0][-5:],
                                 ("exec", "-T", "spry", "cat", "/data/managed/node.json"))
                verify.assert_called_once_with({
                    "PUBLIC_HOST": host, "ROOM_LINK_HOME": "true", "ROOM_BUNDLE_SHA256": digest,
                    "SPRY_RELAY_PORTS": setting,
                }, ca_file=None, connect_ip=None, connect_ipv6=None, relay_path=None, managed=False,
                    expected_service_key=None, check_owner=True, roundtrip=False)
                self.assertEqual(env.read_text(), original)
                if warning:
                    self.assertIn(warning, stderr.getvalue())
                    self.assertIn("capacity --ports 49160:49287", stderr.getvalue())
                    self.assertIn("between calls", stderr.getvalue())
                else:
                    self.assertEqual(stderr.getvalue(), "")

    def test_verify_does_not_infer_link_home_capacity_for_remote_or_non_link_hosts(self):
        digest = "ab" * 32
        profiles = (
            ("", "remote.example.org"),
            (f"PUBLIC_HOST=local.example.org\nROOM_LINK_HOME=true\nROOM_BUNDLE_SHA256={digest}\n",
             "remote.example.org"),
            (f"PUBLIC_HOST=remote.example.org\nROOM_BUNDLE_SHA256={digest}\n", "remote.example.org"),
        )
        for profile, target in profiles:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                env = Path(directory) / ".env"
                if profile:
                    env.write_text(profile + "SPRY_RELAY_PORTS=49160:49191\n")
                argv = ["setup.py", "verify", "--link-home", "--public-host", target]
                with mock.patch.object(sys, "argv", argv), mock.patch.object(setup, "ENV", env), \
                     mock.patch.object(setup, "verify") as verify, \
                     mock.patch.object(setup.subprocess, "check_output") as read_config, \
                     mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    setup.main()

                read_config.assert_not_called()
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(verify.call_args.args[0]["PUBLIC_HOST"], target)
                self.assertEqual(verify.call_args.args[0]["ROOM_LINK_HOME"], "true")

    def test_verify_keeps_checking_the_route_when_local_capacity_is_unavailable(self):
        host = "node.example.org"
        results = (subprocess.TimeoutExpired("docker", 5),
                   subprocess.CalledProcessError(1, "docker"),
                   FileNotFoundError("docker"), "not JSON",
                   '{"host":"another.example.org","relayPortFirst":49160,"relayPortCount":32}')
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            env.write_text(f"PUBLIC_HOST={host}\nROOM_LINK_HOME=true\nROOM_BUNDLE_SHA256={'ab' * 32}\n")
            for result in results:
                with self.subTest(result=result), mock.patch.object(sys, "argv", ["setup.py", "verify"]), \
                     mock.patch.object(setup, "ENV", env), mock.patch.object(setup, "verify") as verify, \
                     mock.patch.object(setup.subprocess, "check_output",
                                       side_effect=result if isinstance(result, Exception) else None,
                                       return_value=result) as read_config, \
                     mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    setup.main()

                read_config.assert_called_once()
                verify.assert_called_once()
                self.assertEqual(stderr.getvalue(), "")

    def test_link_home_setup_sizes_spry_before_initialisation(self):
        digest = "ab" * 32
        legacy = {"ROOM_BUNDLE_SHA256": digest, "ROOM_LINK_HOME": "true"}
        cases = (
            ({}, "49160:49287"),
            ({"SPRY_RELAY_PORTS": ""}, "49160:49287"),
            ({"SPRY_RELAY_PORTS": "49500:49563"}, "49500:49563"),
            (legacy, "49160:49191"),
            ({**legacy, "SPRY_RELAY_PORTS": "49160:49287"}, "49160:49287"),
        )
        for profile, expected_range in cases:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                env = Path(directory) / ".env"
                if profile:
                    env.write_text("".join(f"{key}={value}\n" for key, value in profile.items()))
                argv = ["setup.py", "setup", "--non-interactive", "--public-host", "node.example.org",
                        "--public-ip", "8.8.4.4", "--owner-key", digest]
                if "ROOM_BUNDLE_SHA256" not in profile:
                    argv.extend(["--link-home", "--room-bundle", directory, "--room-bundle-sha256", digest])
                with mock.patch.object(sys, "argv", argv), mock.patch.object(setup, "ENV", env), \
                     mock.patch.object(setup, "preflight"), mock.patch.object(setup, "build_room_image"), \
                     mock.patch.object(setup, "check_dns") as check_dns, \
                     mock.patch.object(setup, "check_link_home") as check_home, \
                     mock.patch.object(setup, "run") as run, mock.patch.object(setup, "verify") as verify, \
                     mock.patch("sys.stdout", new_callable=io.StringIO):
                    setup.main()
                    values = setup.read_env()

                check_dns.assert_called_once_with("node.example.org", "8.8.4.4")
                check_home.assert_called_once_with("8.8.4.4")
                self.assertEqual(values["ROOM_LINK_HOME"], "true")
                self.assertEqual(values["SPRY_RELAY_PORTS"], expected_range)
                self.assertEqual(run.call_args_list, [mock.call("init"), mock.call("up")])
                verify.assert_not_called()

    def test_link_home_verifier_refuses_a_public_wildbloom_health_route(self):
        configuration = {"ROOM_LINK_HOME": "true", "PUBLIC_HOST": "node.example.org"}

        def response(_host, _port, path, **_kwargs):
            return 200 if path == "/healthz" else 404

        with mock.patch.object(setup, "request", side_effect=response), \
             self.assertRaisesRegex(RuntimeError, "exposed the private Wildbloom path /healthz"):
            setup.verify(configuration)

    def test_verify_selects_trust_for_https_and_turn(self):
        host = "node.example.org"
        tls = ROOT / "state" / "tls"
        private_ca = Path("/operator/root-ca.pem")
        cases = (
            ({}, None, None, None),
            ({"ROOM_LINK_HOME": "true"}, None, None, None),
            ({"SPRY_LOCAL_TEST": "true"}, None, tls / "fullchain.pem", tls / "turn-fullchain.pem"),
            ({"SPRY_LOCAL_TEST": "true"}, private_ca, private_ca, private_ca),
        )
        for profile, ca_file, https_ca, turn_ca in cases:
            with self.subTest(profile=profile, ca_file=ca_file):
                configuration = {
                    **profile, "PUBLIC_HOST": host, "ROOM_BUNDLE_SHA256": "ab" * 32,
                }
                responses = {"/v1/pairings/claim": 404, "/node/v1/claim": 401, "/events": 101}
                if profile.get("ROOM_LINK_HOME") == "true":
                    responses["/node/v1/status"] = 403
                else:
                    responses["/healthz"] = 200

                def response(_host, _port, path, **kwargs):
                    if "expected_json" in kwargs:
                        return {**kwargs["expected_json"], "serviceKey": "ab" * 32}
                    return responses.get(path, 404)

                with mock.patch.object(setup, "request", side_effect=response) as request, \
                     mock.patch.object(setup, "verify_turn_tls") as turn, \
                     mock.patch("sys.stdout", new_callable=io.StringIO):
                    setup.verify(configuration, ca_file=ca_file)

                self.assertTrue(request.call_args_list)
                self.assertTrue(all(call.kwargs["ca_file"] == https_ca for call in request.call_args_list))
                turn.assert_called_once_with("turn." + host, turn_ca, connect_host=None)

    def test_remote_verify_does_not_use_the_local_fixture_certificates(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            env.write_text("PUBLIC_HOST=local.example.org\nSPRY_LOCAL_TEST=true\nPUBLIC_IPV6=::1\n"
                           "ROOM_LINK_HOME=true\nROOM_BUNDLE_SHA256=ab\nWINTER_GRID_RELAY=true\n")
            argv = ["setup.py", "verify", "--public-host", "remote.example.org"]
            with mock.patch.object(sys, "argv", argv), \
                 mock.patch.object(setup, "ENV", env), mock.patch.object(setup, "verify") as verify:
                setup.main()
            self.assertEqual(verify.call_args.args[0], {"PUBLIC_HOST": "remote.example.org"})
            self.assertFalse(verify.call_args.kwargs["check_owner"])

    def test_verify_can_check_the_same_hostnames_at_a_replacement_address(self):
        host, target = "node.example.org", "192.0.2.25"
        ca_file = Path("/operator/ca.pem")
        profile = f"PUBLIC_HOST={host}\nPUBLIC_IP=192.0.2.10\nROOM_BUNDLE_SHA256={'ab' * 32}\n"
        statuses = {"/healthz": 200, "/node/v1/info": 200, "/node/v1/status": 200,
                    "/node/v1/claim": 401, "/events": 101}

        def response(_host, _port, path, *_args, **_kwargs):
            if "expected_json" in _kwargs:
                return {**_kwargs["expected_json"], "serviceKey": "ab" * 32}
            return statuses.get(path, 404)

        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            env.write_text(profile)
            argv = ["setup.py", "verify", "--public-ip", target, "--ca-file", str(ca_file)]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(setup, "ENV", env), \
                 mock.patch.object(setup, "request", side_effect=response) as request, \
                 mock.patch.object(setup, "verify_turn_tls") as turn, \
                 mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
                setup.main()

            self.assertEqual(env.read_text(), profile)
        self.assertTrue(request.call_args_list)
        for call in request.call_args_list:
            self.assertEqual(call.args[:2], (host, 443))
            self.assertEqual(call.kwargs["connect_host"], target)
            self.assertEqual(call.kwargs["ca_file"], ca_file)
        turn.assert_called_once_with("turn." + host, ca_file, connect_host=target)
        self.assertIn(target, stdout.getvalue())

    def test_verify_rejects_non_ipv4_overrides_before_probing(self):
        for address in ("replacement.example.org", "2001:db8::1", "192.0.2.300"):
            with self.subTest(address=address):
                argv = ["setup.py", "verify", "--public-host", "node.example.org", "--public-ip", address]
                with mock.patch.object(sys, "argv", argv), mock.patch.object(setup, "read_env", return_value={}), \
                     mock.patch.object(setup, "verify") as verify, \
                     mock.patch("sys.stderr", new_callable=io.StringIO) as stderr, self.assertRaises(SystemExit):
                    setup.main()
                verify.assert_not_called()
                self.assertIn("IPv4 address", stderr.getvalue())

    def test_fray_verify_checks_the_selected_game_route_at_the_ipv6_address(self):
        host, address = "node.example.org", "2001:db8::82"
        for flag, path in (("--fray-relay", "/fray/relay"), ("--winter-grid", "/winter-grid/relay")):
            with self.subTest(flag=flag):
                argv = ["setup.py", "verify", "--public-host", host, "--public-ipv6", address, flag]
                with mock.patch.object(sys, "argv", argv), \
                     mock.patch.object(setup, "read_env", return_value={}), \
                     mock.patch.object(setup, "request", return_value=101) as request, \
                     mock.patch.object(setup, "verify_turn_tls") as turn, \
                     mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
                    setup.main()

                request.assert_called_once_with(host, 443, path, ca_file=None,
                                                connect_host=address, websocket=True)
                turn.assert_not_called()
                self.assertIn(address, stdout.getvalue())

    def test_verify_of_a_dual_stack_node_checks_the_ipv6_path_separately(self):
        host, address, address_v4 = "node.example.org", "2606:4700::1111", "192.0.2.82"
        values = {"PUBLIC_HOST": host, "PUBLIC_IP": address_v4, "PUBLIC_IPV6": address,
                  "WINTER_GRID_RELAY": "true"}

        def respond(_host, _port, path, *_args, **kwargs):
            if path == "/fray/relay":
                return 502 if kwargs["connect_host"] == address else 101
            return {"/": 200 if _port == 8443 else 404, "/healthz": 200,
                    "/events": 200, "/v1/pairings/claim": 401}.get(path, 404)

        with mock.patch.object(setup, "request", side_effect=respond) as request, \
             mock.patch.object(setup, "check_ipv6_dns") as dns_ipv6, \
             mock.patch.object(setup, "check_dns") as dns_ipv4, \
             mock.patch.object(setup, "verify_turn_tls") as turn, \
             mock.patch("sys.stdout", new_callable=io.StringIO), \
             self.assertRaisesRegex(RuntimeError, r"fray/relay returned HTTP 502"):
            setup.verify(values)
        dns_ipv6.assert_called_once_with(host, address)
        dns_ipv4.assert_called_once_with(host, address_v4)
        turn.assert_called_once_with("turn." + host, None, connect_host=address_v4)
        self.assertEqual([call.kwargs["connect_host"] for call in request.call_args_list
                          if call.args[2] == "/fray/relay"], [address_v4, address])

    def test_turn_verification_checks_stun_over_the_tls_connection(self):
        host = "turn.relay.example.org"
        transaction = bytes(range(12))
        request = bytes.fromhex("000100002112a442") + transaction
        success = bytes.fromhex("0101000c2112a442") + transaction + bytes.fromhex("00200008000198215e12a443")
        with mock.patch.object(setup.os, "urandom", return_value=transaction), \
             mock.patch.object(setup.socket, "create_connection") as connect, \
             mock.patch.object(setup.ssl, "create_default_context") as context:
            tls = context.return_value.wrap_socket.return_value.__enter__.return_value
            tls.makefile.return_value = io.BytesIO(success)
            setup.verify_turn_tls(host, "ca.pem")
            connect.assert_called_once_with((host, 443), timeout=10)
            tls.sendall.assert_called_once_with(request)

            for response in (b"HTTP/1.1 400 Bad Request\r\n", success[:-1]):
                with self.subTest(response=response):
                    tls.makefile.return_value = io.BytesIO(response)
                    with self.assertRaisesRegex(RuntimeError, "STUN Binding"):
                        setup.verify_turn_tls(host, "ca.pem")

    def test_owner_accepts_hex_and_rejects_unknown_keys(self):
        key = "ab" * 32
        self.assertEqual(setup.owner_keys(key), key)
        with self.assertRaises(ValueError):
            setup.owner_keys("not-a-key")
        with self.assertRaises(ValueError):
            setup.owner_keys(f"{key},{key}")

    def test_owner_accepts_an_npub_and_checks_its_checksum(self):
        self.assertEqual(bech32_npub("01" * 32), "npub1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs8j9gdm")
        self.assertEqual(setup.owner_keys("npub1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs8j9gdm"), "01" * 32)
        with self.assertRaises(ValueError):
            setup.owner_keys("npub1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs8j9gdx")

    def test_wok_config_uses_the_same_host_and_owner(self):
        key = "01" * 32
        text = subprocess.check_output([sys.executable, str(ROOT / "bin" / "wok-config.py"), "relay.example.org", key], text=True)
        self.assertIn('url = "wss://relay.example.org/events"', text)
        self.assertIn(bech32_npub(key), text)
        self.assertIn('data_dir = "/data"', text)
        self.assertNotIn(key, text)

    def test_control_relays_are_bounded_and_wss_only(self):
        self.assertEqual(setup.control_relays("wss://one.example, wss://two.example/events"), '["wss://one.example","wss://two.example/events"]')
        for value in ("ws://one.example", "https://one.example", "", "wss://one.example,wss://one.example"):
            with self.assertRaises(ValueError):
                setup.control_relays(value)

    def test_host_and_address_validation(self):
        self.assertEqual(setup.hostname("Relay.Example.org."), "relay.example.org")
        self.assertEqual(setup.public_ip("127.0.0.1", True), "127.0.0.1")
        with self.assertRaises(ValueError):
            setup.hostname("https://relay.example.org")
        with self.assertRaises(ValueError):
            setup.public_ip("192.168.1.10", False)
        self.assertEqual(setup.public_ipv6("2606:4700:0::1111", False), "2606:4700::1111")
        self.assertEqual(setup.public_ipv6("::1", True), "::1")
        for address in ("192.0.2.1", "::ffff:192.0.2.1", "ff02::1", "fe80::1", "::", "::1%lo0"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                setup.public_ipv6(address, True)

    def test_unsupported_host_is_refused_before_setup(self):
        with mock.patch.object(setup.platform, "system", return_value="Darwin"):
            with self.assertRaisesRegex(RuntimeError, "Linux"):
                setup.preflight()

    def test_environment_update_stays_private_and_preserves_advanced_values(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = setup.ENV
            setup.ENV = Path(directory) / ".env"
            try:
                setup.write_env({"PUBLIC_HOST": "relay.example.org", "OWNER_KEYS": "ab" * 32, "MAX_ALLOCATIONS": "12"})
                self.assertEqual(setup.ENV.stat().st_mode & 0o777, 0o600)
                values = setup.read_env()
                self.assertEqual(values["PUBLIC_HOST"], "relay.example.org")
                self.assertEqual(values["MAX_ALLOCATIONS"], "12")
                self.assertNotIn("TURN_SECRET", values)
            finally:
                setup.ENV = previous

    def test_container_defaults_use_the_same_immutable_public_images(self):
        compose = (ROOT / "compose.yaml").read_text()
        environment = (ROOT / ".env.example").read_text()
        nix = (ROOT / "nix" / "forgesworn-node.nix").read_text()
        images = dict(re.findall(r"\$\{(SPRY_IMAGE|WOK_IMAGE|WILDBLOOM_IMAGE):-([^}]+)\}", compose))
        self.assertEqual(set(images), {"SPRY_IMAGE", "WOK_IMAGE", "WILDBLOOM_IMAGE"})
        for name, reference in images.items():
            self.assertRegex(reference, r"^ghcr\.io/forgesworn/(?:spry-standalone|wok|wildbloom-node)@sha256:[0-9a-f]{64}$")
            self.assertIn(f"{name}={reference}", environment)
            self.assertIn(f'default = "{reference}";', nix)
        self.assertNotIn("build:", compose)
        for obsolete in ("SPRY_SOURCE", "WOK_SOURCE", "sprySource", "wokSource"):
            self.assertNotIn(obsolete, compose + environment + nix)

    def test_wok_health_check_runs_without_a_shell(self):
        # The Wok image is distroless: a check that needs bash or timeout never passes.
        compose = (ROOT / "compose.yaml").read_text()
        wok = compose.split("\n  wok:\n", 1)[1].split("\n  wildbloom:\n", 1)[0]
        self.assertIn(
            'test: ["CMD", "/usr/local/bin/wokd", "probe", "--config", "/etc/wokd/wokd.toml"]',
            wok,
        )
        self.assertIn("./state/wokd.toml:/etc/wokd/wokd.toml:ro", wok)
        self.assertNotIn("CMD-SHELL", wok)

    def test_nix_bundle_never_copies_the_whole_operator_checkout(self):
        text = (ROOT / "nix" / "forgesworn-node.nix").read_text()
        self.assertNotIn("cp -r ${../.}/.", text)
        self.assertNotIn("environment.etc", text)
        for name in (".env.example", ".gitignore", "LICENSE", "README.md", "compose.yaml"):
            self.assertIn(f"cp ${{../{name}}} $out/{name}", text)
        for name in ("compose.yaml", "bin", "certbot", "gateway", "nix", "tests"):
            self.assertTrue((ROOT / name).exists(), name)

    def test_nix_selects_a_maintained_docker_package(self):
        text = (ROOT / "nix" / "forgesworn-node.nix").read_text()
        self.assertIn("package = pkgs.docker_29;", text)

    def test_shared_proxy_profile_uses_non_conflicting_defaults(self):
        values = {}
        setup.configure_proxy(values, True)
        self.assertEqual(values["SHARED_PROXY"], "true")
        self.assertEqual(values["NGINX_CONFIG"], "nginx.shared.conf")
        self.assertEqual(values["HTTP_TEMPLATE"], "http.shared.conf.template")
        self.assertEqual(values["SPRY_TURN_PORT"], "3479")
        self.assertEqual(values["SPRY_TLS_PORT"], "5350")
        self.assertEqual(values["SPRY_RELAY_PORTS"], "49500:49531")
        self.assertEqual(values["SPRY_TLS_ADVERTISE_DIRECT"], "false")
        self.assertEqual(values["WILDBLOOM_BIND"], "127.0.0.1:3743")
        values["SPRY_TURN_PORT"] = "3480"
        setup.configure_proxy(values, True)
        self.assertEqual(values["SPRY_TURN_PORT"], "3480")
        setup.configure_proxy(values, False)
        self.assertEqual(values["SHARED_PROXY"], "false")
        self.assertEqual(values["NGINX_CONFIG"], "nginx.conf")
        self.assertEqual(values["SPRY_TLS_ADVERTISE_DIRECT"], "true")

    def test_shared_proxy_has_only_loopback_http_and_private_admin_listeners(self):
        main = (ROOT / "gateway" / "nginx.shared.conf").read_text()
        http = (ROOT / "gateway" / "http.shared.conf.template").read_text()
        self.assertNotIn("stream {", main)
        self.assertIn("listen 127.0.0.1:9080;", http)
        self.assertIn("listen ${ADMIN_BIND}:8443 ssl;", http)
        for occupied in ("listen 80;", "listen 443;", "listen 9443", "listen 127.0.0.1:9443"):
            self.assertNotIn(occupied, http)
        self.assertIn("include /etc/nginx/conf.d/public_routes.conf;", http)
        proxy = (ROOT / "gateway" / "proxy_params").read_text()
        self.assertIn("X-Forwarded-For $forgesworn_forwarded_for", proxy)
        for name in ("nginx.conf", "nginx.shared.conf"):
            config = (ROOT / "gateway" / name).read_text()
            self.assertIn("default $proxy_add_x_forwarded_for;", config)
            self.assertIn("127.0.0.1 $http_x_forwarded_for;", config)

    def test_dedicated_and_shared_gateways_use_the_same_public_allowlist(self):
        dedicated = (ROOT / "gateway" / "http.conf.template").read_text()
        shared = (ROOT / "gateway" / "http.shared.conf.template").read_text()
        routes = (ROOT / "gateway" / "public_routes.conf.template").read_text()
        for template in (dedicated, shared):
            self.assertIn("include /etc/nginx/conf.d/public_routes.conf;", template)
            self.assertNotIn("location = /v1/credentials", template)
        for path in ("/events", "/v1/pairings/claim", "/v1/credentials", "/v1/peers"):
            self.assertIn(f"location = {path}", routes)
        storage = (ROOT / "gateway" / "wildbloom_routes.conf.template").read_text()
        for path in ("/upload", "/mirror", "/healthz"):
            self.assertIn(f"location = {path}", storage)
        self.assertIn("include /etc/nginx/conf.d/wildbloom_routes.conf;", routes)
        self.assertIn('return 404;', routes)
        self.assertNotIn("/v1/public/credentials", routes)
        self.assertNotIn("/v1/owner/stats", routes)

    def test_managed_routes_use_the_socket_address_and_keep_owner_control_private(self):
        front = (ROOT / "gateway" / "http.rooms.conf.template").read_text()
        routes = (ROOT / "gateway" / "public_rooms.conf.template").read_text()
        proxy = (ROOT / "gateway" / "room_proxy_params").read_text()
        self.assertIn("listen 127.0.0.1:9443 ssl proxy_protocol;", front)
        self.assertNotIn(":8443", front)
        self.assertIn("proxy_set_header X-Forwarded-For $proxy_protocol_addr;", proxy)
        self.assertNotIn("$http_x_forwarded_for", proxy)
        self.assertIn("include /etc/nginx/conf.d/wildbloom_routes.conf;", routes)
        self.assertNotIn("location /node/v1", routes)
        self.assertNotIn("/v1/pairings", routes)

    def test_a_rejected_bundle_keeps_the_current_node_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            argv = ["setup.py", "setup", "--room-bundle", directory,
                    "--room-bundle-sha256", "ab" * 32, "--public-host", "node.example.org",
                    "--public-ip", "8.8.8.8", "--owner-key", "ab" * 32,
                    "--acme-email", "operator@example.org", "--skip-dns-check", "--non-interactive"]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(setup, "preflight"), \
                 mock.patch.object(setup, "read_env", return_value={}), \
                 mock.patch.object(setup, "build_room_image", side_effect=subprocess.CalledProcessError(1, "docker")), \
                 mock.patch.object(setup, "write_env") as write_env, mock.patch.object(setup, "run") as run, \
                 mock.patch.object(sys, "stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    setup.main()
                write_env.assert_not_called()
                run.assert_not_called()

    def test_shared_caddy_keeps_turn_tls_on_public_443(self):
        site = (ROOT / "caddy" / "forgesworn-node.Caddyfile.template").read_text()
        route = (ROOT / "caddy" / "layer4-turn.route.template").read_text()
        sync = (ROOT / "caddy" / "sync-certs.sh").read_text()
        self.assertIn("reverse_proxy 127.0.0.1:9080", site)
        self.assertIn("turn.${PUBLIC_HOST}", site)
        self.assertIn("disable_tlsalpn_challenge", site)
        self.assertIn("tls sni turn.${PUBLIC_HOST}", route)
        self.assertIn("proxy ${PUBLIC_IP}:${SPRY_TLS_PORT}", route)
        self.assertIn('name "$PUBLIC_HOST.crt"', sync)
        self.assertIn('name "turn.$PUBLIC_HOST.crt"', sync)
        self.assertIn("restart_for_certificates", sync)

    def test_loopback_owner_ui_can_load_its_module_script(self):
        for path in (".env.example", "compose.yaml", "nix/forgesworn-node.nix"):
            text = (ROOT / path).read_text()
            self.assertIn("https://localhost:8443", text)

    def test_unprivileged_containers_can_read_secrets_inside_private_state(self):
        initialise = (ROOT / "bin" / "forgesworn-node").read_text()
        certbot = (ROOT / "certbot" / "deploy-hook.sh").read_text()
        caddy = (ROOT / "caddy" / "sync-certs.sh").read_text()
        self.assertIn("chmod 644 state/spry-turn-secret", initialise)
        self.assertIn("chmod 644 state/tls/privkey.pem state/tls/turn-privkey.pem", initialise)
        for script in (certbot, caddy):
            self.assertNotRegex(script, r"(?:privkey\.pem|spry-turn-secret).*0600")
            self.assertNotRegex(script, r"0600.*(?:privkey\.pem|spry-turn-secret)")

    def test_certificate_renewal_updates_public_and_turn_pairs(self):
        hook = (ROOT / "certbot" / "deploy-hook.sh").read_text()
        compose = (ROOT / "compose.yaml").read_text()
        for name in ("fullchain.pem", "privkey.pem", "turn-fullchain.pem", "turn-privkey.pem"):
            self.assertIn(name, hook)
            self.assertIn(name, compose)


if __name__ == "__main__":
    unittest.main()

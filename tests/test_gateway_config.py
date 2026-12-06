"""Render the gateway for each profile and check it with the pinned Nginx."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("standalone_setup", ROOT / "bin" / "setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)
HOST = "relay.example.org"
# The variables the gateway's NGINX_ENVSUBST_FILTER passes to its templates.
RENDERED = ("PUBLIC_HOST", "PUBLIC_IP", "ADMIN_HOST", "ADMIN_BIND", "SPRY_TLS_PORT",
            "WILDBLOOM_UPSTREAM", "PUBLIC_HTTP_IPV6_LISTEN", "PUBLIC_TLS_IPV6_LISTEN")
MANAGED = {"ROOM_BUNDLE_SHA256": "ab" * 32}
# Compose files in the order bin/forgesworn-node passes them (test_setup checks
# that order), the settings setup writes, and the listeners each profile opens.
PROFILES = {
    "default": ((), False, {}, {
        "443", "80", "127.0.0.1:8443 ssl", "127.0.0.1:9443 ssl",
    }),
    "shared proxy": ((), True, {}, {
        "127.0.0.1:8443 ssl", "127.0.0.1:9080",
    }),
    "managed rooms": (("compose.rooms.yaml",), False, MANAGED, {
        "443", "80", "127.0.0.1:9443 ssl proxy_protocol", "127.0.0.1:9444 proxy_protocol",
    }),
    # Only the paired edge is public; nothing listens on 80 or 443 here.
    "Link home": (("compose.rooms.yaml", "compose.link-home.yaml"), False,
                  {**MANAGED, "ROOM_LINK_HOME": "true"}, {
        "127.0.0.1:9443 ssl proxy_protocol", "127.0.0.1:9444 proxy_protocol",
        "127.0.0.1:9445 proxy_protocol",
    }),
}


@unittest.skipUnless(os.environ.get("FORGESWORN_TEST_DOCKER") == "1", "disposable Docker fixtures")
class GatewayConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.fixture = Path(directory.name).resolve()
        tls = cls.fixture / "state" / "tls"
        tls.mkdir(parents=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST},DNS:turn.{HOST}",
                        "-keyout", tls / "privkey.pem", "-out", tls / "fullchain.pem"],
                       check=True, capture_output=True)

    def run_command(self, *args):
        result = subprocess.run(args, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def gateway(self, overlays, shared, settings):
        values = dict(line.split("=", 1) for line in (ROOT / ".env.example").read_text().splitlines()
                      if "=" in line and not line.startswith("#"))
        setup.configure_proxy(values, shared)
        values.update(settings)
        env_file = self.fixture / "profile.env"
        env_file.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
        files = [arg for name in ("compose.yaml", *overlays) for arg in ("-f", str(ROOT / name))]
        config = json.loads(self.run_command("docker", "compose", "--env-file", str(env_file), *files,
                                             "config", "--format", "json"))
        return config["services"]["gateway"]

    def nginx_dump(self, gateway):
        """Start the gateway image as Compose would and dump the tested config."""
        args = ["docker", "run", "--rm", "--network", "none", "--read-only"]
        for mount in gateway.get("tmpfs", []):
            args += ["--tmpfs", mount]
        for key, value in gateway["environment"].items():
            args += ["-e", f"{key}={value}"]
        for volume in gateway["volumes"]:
            # The Certbot webroot volume holds no configuration.
            if volume["type"] != "bind":
                continue
            source = Path(volume["source"])
            if source.is_relative_to(ROOT / "state"):
                source = self.fixture / source.relative_to(ROOT)
            self.assertTrue(source.exists(), source)
            args += ["-v", f"{source}:{volume['target']}:ro"]
        return self.run_command(*args, gateway["image"], "nginx", "-T")

    def test_each_profile_renders_a_valid_gateway_with_its_own_listeners(self):
        for name, (overlays, shared, settings, listeners) in PROFILES.items():
            with self.subTest(profile=name):
                dump = self.nginx_dump(self.gateway(overlays, shared, settings))
                self.assertIn("configuration file /etc/nginx/nginx.conf test is successful", dump)
                for variable in RENDERED:
                    self.assertNotIn("${" + variable + "}", dump)
                self.assertEqual(set(re.findall(r"^\s*listen\s+([^;]+);", dump, re.MULTILINE)), listeners)
                self.assertNotIn("location = /winter-grid/relay", dump)
                self.assertNotIn("location = /fray/relay", dump)

    def test_fray_overlay_mounts_both_game_routes_beside_wok(self):
        for name, (overlays, shared, settings, _) in PROFILES.items():
            with self.subTest(profile=name):
                dump = self.nginx_dump(self.gateway((*overlays, "compose.winter-grid.yaml"), shared, settings))
                self.assertIn("location = /winter-grid/relay", dump)
                self.assertIn("rewrite ^ /fray/relay last;", dump)
                self.assertIn("location = /fray/relay", dump)
                self.assertIn("proxy_pass http://127.0.0.1:7791/;", dump)
                self.assertIn("location = /events", dump)

    def test_ipv6_opens_only_the_dedicated_public_listeners(self):
        for name, (overlays, shared, settings, listeners) in PROFILES.items():
            with self.subTest(profile=name):
                dump = self.nginx_dump(self.gateway(
                    overlays, shared, {**settings, "PUBLIC_IPV6": "::1"},
                ))
                expected = listeners
                if name in ("default", "managed rooms"):
                    expected = listeners | {"[::1]:80", "[::1]:443"}
                self.assertEqual(set(re.findall(r"^\s*listen\s+([^;]+);", dump, re.MULTILINE)), expected)


if __name__ == "__main__":
    unittest.main()

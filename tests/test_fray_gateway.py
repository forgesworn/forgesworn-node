"""Real WSS handshakes, a failed first fallback and delivery on the pinned relay."""
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


class FrayConfigTest(unittest.TestCase):
    def test_rejects_invalid_providers_and_omits_custom_routes_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            script = (ROOT / "winter-grid/40-fray-fallbacks.sh").read_text()
            script = script.replace("out=/etc/nginx/conf.d", 'out="$PWD"')
            def render(urls):
                return subprocess.run(["sh", "-ec", script], cwd=directory, capture_output=True, text=True,
                                      env=dict(os.environ, PUBLIC_HOST="node.test", NGINX_LOCAL_RESOLVERS="127.0.0.1",
                                               FRAY_RELAY_FALLBACKS=urls))
            for invalid in ("wss://node.test/fray/relay", "https://other.test/", "wss://user@other.test/",
                            "wss://other.test/?password=abc", "wss://other.test:99999/", "wss://other.test/a b",
                            "wss://other.test/,wss://other.test/", "wss://other.test/,,wss://next.test/"):
                with self.subTest(value=invalid):
                    self.assertNotEqual(render(invalid).returncode, 0)
            self.assertEqual(render("wss://other.test/,wss://next.test:4443/fray/relay").returncode, 0)
            self.assertTrue((Path(directory) / "fray-backends.conf").exists())
            self.assertEqual(render("").returncode, 0)
            self.assertEqual(list(Path(directory).iterdir()), [])


@unittest.skipUnless(os.getenv("FORGESWORN_TEST_DOCKER") == "1" and os.uname().machine == "x86_64"
                     or os.getenv("FORGESWORN_TEST_FRAY") == "1", "requires amd64 relay image or emulation")
class FrayDeliveryTest(unittest.TestCase):
    def run_cmd(self, *command, check=True):
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=120)
        if check and result.returncode:
            self.fail(result.stdout + result.stderr)
        return (result.stdout + (result.stderr if command[1] == "logs" else "")).strip()

    def test_delivery_via_second_fallback(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name).resolve()
        self.run_cmd("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-subj", "/CN=node.test", "-addext", "subjectAltName=DNS:node.test,DNS:relay.test",
                     "-keyout", directory / "key", "-out", directory / "cert")
        nginx = re.search(r"image: (nginx:\S+)", (ROOT / "compose.yaml").read_text())[1]
        relay = re.search(r"(docker.io/scsibug/nostr-rs-relay:[0-9.]+@sha256:\w+)",
                          (ROOT / "compose.winter-grid.yaml").read_text())[1]
        net = "fraytest" + uuid.uuid4().hex[:10]
        self.run_cmd("docker", "network", "create", net)
        self.addCleanup(self.run_cmd, "docker", "network", "rm", net)
        (directory / "nginx.conf").write_text("""
events {}
http {
  access_log off;
  ssl_certificate /fixture/cert;
  ssl_certificate_key /fixture/key;
  server {
    listen 9443 ssl;
    include /fixture/routes;
    location / { return 404; }
  }
  server {
    listen 9446 ssl;
    location = /alternate {
      if ($args != "") { return 400; }
      if ($http_cookie != "") { return 400; }
      if ($http_authorization != "") { return 400; }
      if ($http_x_forwarded_for != "") { return 400; }
      proxy_pass http://127.0.0.1:7792/;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection upgrade;
    }
  }
}
""")
        (directory / "routes").write_bytes((ROOT / "winter-grid/gateway.conf").read_bytes())
        (directory / "relay.toml").write_text((ROOT / "winter-grid/relay.toml").read_text().replace("7791", "7792"))
        gateway = self.run_cmd("docker", "run", "-d", "--network", net, "--network-alias", "relay.test",
                               "-p", "127.0.0.1::9443", "-v", f"{directory}:/fixture:ro",
                               "-v", f"{directory}/cert:/etc/ssl/certs/ca-certificates.crt:ro",
                               "-v", f"{ROOT}/winter-grid/40-fray-fallbacks.sh:/docker-entrypoint.d/40-fray-fallbacks.sh:ro",
                               "-e", "PUBLIC_HOST=node.test", "-e", "NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1",
                               "-e", "FRAY_RELAY_FALLBACKS=wss://relay.test:9447/,wss://relay.test:9446/alternate",
                               nginx, "nginx", "-c", "/fixture/nginx.conf", "-g", "daemon off;")
        self.addCleanup(self.run_cmd, "docker", "rm", "-f", "-v", gateway)
        backend = self.run_cmd("docker", "run", "-d", "--platform", "linux/amd64", "--network", "container:" + gateway,
                               "--tmpfs", "/run/winter-grid-relay:size=16m,mode=0700,uid=1000,gid=1000",
                               "-v", f"{directory}/relay.toml:/relay.toml:ro", relay, "./nostr-rs-relay", "--config", "/relay.toml")
        self.addCleanup(self.run_cmd, "docker", "rm", "-f", "-v", backend)
        try:
            port = self.run_cmd("docker", "port", gateway, "9443/tcp").split(":")[-1]
            self.run_cmd("docker", "exec", backend, "bash", "-ec",
                         "for i in {1..50}; do if echo >/dev/tcp/127.0.0.1/7792; then exit 0; fi; sleep .2; done; exit 1")
            self.run_cmd("node", "acceptance/fray.mjs", "--url", f"wss://node.test:{port}/fray/relay",
                         "--ca-file", directory / "cert", "--connect-ip", "127.0.0.1")
            # The alternate endpoint rejects any of these fields. Check the
            # legacy alias as well as the regular signed event exchange above.
            context = ssl.create_default_context(cafile=directory / "cert")
            with socket.create_connection(("127.0.0.1", int(port)), timeout=10) as raw:
                with context.wrap_socket(raw, server_hostname="node.test") as client:
                    client.sendall(b"GET /winter-grid/relay?local=1 HTTP/1.1\r\nHost: node.test\r\n"
                                   b"Cookie: local=1\r\nAuthorization: local\r\nX-Forwarded-For: 192.0.2.1\r\n"
                                   b"Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                                   b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
                    with client.makefile("rb") as response:
                        self.assertIn(b" 101 ", response.readline(1024))
        except AssertionError as error:
            self.fail(str(error) + self.run_cmd("docker", "logs", "--tail", "10", gateway))

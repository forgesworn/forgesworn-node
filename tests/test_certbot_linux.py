"""Exercise pinned Certbot against private Linux directories owned by an operator."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
HOST = "private.example.test"
MOUNTS = {
    "acme": "/etc/letsencrypt",
    "acme-work": "/var/lib/letsencrypt",
    "acme-log": "/var/log/letsencrypt",
    "tls": "/tls",
}
HOOK = "/etc/letsencrypt/renewal-hooks/deploy/forgesworn-node.sh"


@unittest.skipUnless(os.environ.get("FORGESWORN_TEST_DOCKER") == "1", "disposable Docker fixtures")
class CertbotLinuxTest(unittest.TestCase):
    def command(self, *args):
        result = subprocess.run(args, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_offline_lineage_works_inside_private_nonroot_state(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            fixture = Path(directory).resolve()
            project = "certbottest" + uuid.uuid4().hex[:12]
            override = fixture / "compose.yaml"
            mounts = "".join(f"      - {name}:{mount}\n" for name, mount in MOUNTS.items())
            volumes = "".join(f"  {name}: {{}}\n" for name in MOUNTS)
            override.write_text("services:\n  certbot:\n    network_mode: none\n"
                                "    volumes: !override\n" + mounts
                                + "      - certbot-webroot:/var/www/certbot\n"
                                + f"      - ./certbot/deploy-hook.sh:{HOOK}:ro\n"
                                + "volumes:\n" + volumes)
            compose = ["docker", "compose", "-p", project, "--profile", "tools", "--env-file", str(ROOT / ".env.example"),
                       "-f", str(ROOT / "compose.yaml"), "-f", str(override)]
            cleanup.callback(self.command, *compose, "down", "--volumes")
            config = json.loads(self.command(*compose, "config", "--format", "json"))
            image = config["services"]["certbot"]["image"]
            args = []
            for key, path in MOUNTS.items():
                name = config["volumes"][key]["name"]
                self.command("docker", "volume", "create", "--label", f"com.docker.compose.project={project}",
                             "--label", f"com.docker.compose.volume={key}", name)
                args.extend(["-v", f"{name}:{path}"])

            self.command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "200",
                         "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST}",
                         "-keyout", str(fixture / "key.pem"), "-out", str(fixture / "cert.pem"))
            helper = ["docker", "run", "--rm", "--network", "none", *args]
            shell = ["--entrypoint", "/bin/sh", image, "-ec"]
            self.command(*helper, "-v", f"{fixture}:/fixture:ro", *shell, '''
                host=$1
                directory=/etc/letsencrypt
                umask 077
                mkdir -p "$directory/renewal" "$directory/live/$host" "$directory/archive/$host" \
                    "$directory/renewal-hooks/deploy"
                cp /fixture/key.pem "$directory/archive/$host/privkey1.pem"
                for file in fullchain cert chain; do
                    cp /fixture/cert.pem "$directory/archive/$host/${file}1.pem"
                done
                printf 'version = 5.1.0\\narchive_dir = %s/archive/%s\\n' "$directory" "$host" > "$directory/renewal/$host.conf"
                for file in fullchain privkey cert chain; do
                    ln -s "../../archive/$host/${file}1.pem" "$directory/live/$host/$file.pem"
                    printf '%s = %s/live/%s/%s.pem\\n' "$file" "$directory" "$host" "$file" >> "$directory/renewal/$host.conf"
                done
                printf '[renewalparams]\\nauthenticator = webroot\\nwebroot_path = /var/www/certbot,\\n' >> "$directory/renewal/$host.conf"
                for path in /etc/letsencrypt /var/lib/letsencrypt /var/log/letsencrypt /tls; do
                    chmod 0700 "$path"
                    chown 12345:12345 "$path"
                done
            ''', "sh", HOST)

            run = [*compose, "run", "--rm", "--no-deps", "-T"]
            renewed = self.command(*run, "certbot", "renew", "--cert-name", HOST, "--non-interactive")
            self.assertIn("Certificate not yet due for renewal", renewed)
            self.command(*run, "--entrypoint", HOOK, "-e", f"RENEWED_LINEAGE=/etc/letsencrypt/live/{HOST}", "certbot")
            self.command(*helper, *shell, '''
                for path in /etc/letsencrypt /var/lib/letsencrypt /var/log/letsencrypt /tls; do
                    test "$(stat -c '%u:%g:%a' "$path")" = 12345:12345:700
                done
                for file in fullchain privkey; do
                    cmp "/etc/letsencrypt/live/$1/$file.pem" "/tls/$file.pem"
                    cmp "/tls/$file.pem" "/tls/turn-$file.pem"
                done
                test -s /var/log/letsencrypt/letsencrypt.log
                test -f /tls/.restart-pending
            ''', "sh", HOST)

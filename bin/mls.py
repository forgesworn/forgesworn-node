"""Opt-in Bothy VMLS mailbox or restore witness for ForgeSworn Node."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from urllib.parse import urlsplit

from operation_lock import OperationConflict, node_operation

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".mls"
PROFILE = STATE / "profile.json"
CONFIG = STATE / "node.toml"
SERVICE = "mls"
DIGEST = r"[0-9a-f]{64}"
NODE = r"(?:[a-z2-7]{52}|[0-9a-f]{64})"


def relay(value):
    url = urlsplit(value)
    if (not url.hostname or url.username is not None or url.password is not None
            or "?" in value or "#" in value or url.port == 0 or not value.isascii()
            or any(ord(c) < 33 or ord(c) == 127 or c in '\\"$' for c in value)):
        raise ValueError("Supply a relay URL without credentials, whitespace or a query")
    if url.scheme != "wss" and not (
        url.scheme == "ws" and url.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Use wss or a loopback ws relay reached through a private tunnel")
    return value


def render(settings):
    home = settings["role"] == "home"
    if not home and settings["role"] != "witness":
        raise ValueError("Unknown MLS role")
    if not settings["nostr"]:
        raise ValueError("Choose a private Nostr relay for owner claims and status exchange")
    if home:
        if not re.fullmatch(NODE, settings["witness"] or ""):
            raise ValueError("A home needs the independent witness node ID")
        section = '[vmls]\nwitness = ' + json.dumps(settings["witness"])
        section += '\ncontrol_socket = "/run/bothy/vmls.sock"'
    else:
        if settings["witness"]:
            raise ValueError("A witness cannot take another witness ID")
        section = ('[witness]\ndir = "/var/lib/bothy/witness"\n'
                   'control_socket = "/run/bothy/witness.sock"')
    grant = settings.get("require_link_grant", False)
    if not isinstance(grant, bool) or (grant and not settings["link"].startswith("wss://")):
        raise ValueError("A private Link grant requires wss")
    notice = "# Requires device admission on this Link relay.\n" if grant else ""
    flag = "true" if home else "false"
    return f"""{notice}data_dir = "/var/lib/bothy/node"
role = "shelter"
[pool]
bytes = 1073741824
max_blob_bytes = 67108864
[loopback]
enabled = false
[link]
relays = {json.dumps([relay(settings["link"])])}
allow_direct = false
bind = "127.0.0.1:0"
[nostr]
relays = {json.dumps([relay(x) for x in settings["nostr"]])}
[placement]
public_hosts = []
[events]
enabled = {flag}
max_bytes = 1073741824
min_free_bytes = 268435456
replicate = false
vmls = {flag}
[events.push]
enabled = false
[drops]
enabled = false
{section}
"""


def docker(*args, env=None, capture=False):
    return subprocess.run(["docker", *args], cwd=ROOT, env=env, check=True,
                          text=True, stdout=subprocess.PIPE if capture else None).stdout


def setup(args):
    if STATE.exists() or STATE.is_symlink():
        raise ValueError("Existing MLS profile. Setup never replaces a writer or witness.")
    profile = dict(role=args.role, witness=args.witness, link=args.link_relay, nostr=args.nostr_relay)
    if getattr(args, "require_link_grant", False):
        profile["require_link_grant"] = True
    config = render(profile)
    desktop = docker("info", "--format", "{{.OperatingSystem}}", capture=True).strip() == "Docker Desktop"
    if desktop:
        for url in [args.link_relay, *args.nostr_relay]:
            address = urlsplit(url)
            if address.scheme == "ws" and (address.hostname != "127.0.0.1" or (address.port or 0) < 1024):
                raise ValueError("Docker Desktop requires ws://127.0.0.1:PORT with an unprivileged port")
    image = docker("image", "inspect", "--format", "{{.Id}}", "--", args.image, capture=True).strip()
    if not re.fullmatch("sha256:" + DIGEST, image):
        raise ValueError("Expected one local image ID")
    revision = docker("image", "inspect", "--format", '{{index .Config.Labels "dev.forgesworn.mls.profile"}}',
                      image, capture=True).strip()
    if revision != "master-1-claimed":
        raise ValueError("Build the reviewed Bothy mls-runtime image first")
    if desktop and docker("image", "inspect", "--format",
                          '{{index .Config.Labels "dev.forgesworn.mls.desktop"}}',
                          image, capture=True).strip() != "1":
        raise ValueError("Build the Docker Desktop compatible mls-runtime image")
    if profile.get("require_link_grant") and docker("image", "inspect", "--format",
            '{{index .Config.Labels "dev.forgesworn.mls.admission"}}', image, capture=True).strip() != "1":
        raise ValueError("Build a Bothy MLS image with Link admission support")
    volume = "forgesworn-mls-" + secrets.token_hex(12)
    profile.update(image=image, volume=volume, desktop=desktop)
    docker("volume", "create", "--label", "dev.forgesworn.mls=" + volume, volume, capture=True)
    STATE.mkdir(mode=0o700)
    # The bind mount must be readable by the image's unprivileged user.
    CONFIG.write_text(config)
    CONFIG.chmod(0o644)
    PROFILE.write_text(json.dumps(profile, indent=2) + "\n")
    PROFILE.chmod(0o600)
    next_command = "pair" if args.role == "home" else "init"
    print(f"Saved the isolated MLS profile. Run mls {next_command} on this host next.")


def compose(profile, *args, capture=False):
    volume, image = profile["volume"], profile["image"]
    if not re.fullmatch("forgesworn-mls-[a-f0-9]{24}", volume) or not re.fullmatch("sha256:" + DIGEST, image):
        raise ValueError("Invalid saved volume or image")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "BOTHY_", "MLS_"))}
    desktop = profile["desktop"]
    if not isinstance(desktop, bool):
        raise ValueError("Invalid Docker host type")
    env.update(MLS_VOLUME=volume, MLS_IMAGE=image, MLS_NETWORK="bridge" if desktop else "host",
               MLS_DESKTOP_SSH="1" if desktop else "0")
    if profile.get("require_link_grant"):
        env["BOTHY_LINK_ADMISSION_FILE"] = "/var/lib/bothy/link.grant"
    if profile["role"] == "home":
        # Per-container tmpfs. Also available to events pair via compose exec.
        env["BOTHY_EVENTS_CONTROL_SOCKET"] = "/run/bothy/events.sock"
    return docker("compose", "--env-file", "/dev/null", "-p", volume, "-f", "compose.mls.yaml",
                  *args, capture=capture, env=env)


def install_link_grant(profile, stream):
    # Use the pinned image with the dedicated volume and no network. The
    # grant never appears in container metadata, arguments or Compose files.
    if not profile.get("require_link_grant") or stream.isatty():
        raise ValueError("Use a grant-enabled profile and pipe the private grant on standard input")
    key = stream.read(66)
    if not re.fullmatch(r"[0-9a-f]{64}\n?", key):
        raise ValueError("Expected one private Link grant")
    write = """set -eu
umask 077
cd /var/lib/bothy
next=$(mktemp .link-grant.XXXXXXXX)
trap 'rm -f "$next"' EXIT
cat > "$next"
mv -fT "$next" link.grant
"""
    subprocess.run(["docker", "run", "--rm", "-i", "--pull", "never", "--network", "none",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                    "--log-driver", "none", "--user", "10001:10001", "--entrypoint", "/bin/sh",
                    "--mount", "type=volume,src=" + profile["volume"] + ",dst=/var/lib/bothy",
                    profile["image"], "-c", write], cwd=ROOT, check=True, text=True,
                   input=profile["link"] + "\n" + key.strip() + "\n")


def run(args):
    if args.action == "setup":
        return setup(args)
    if STATE.is_symlink() or PROFILE.is_symlink():
        raise ValueError("Refusing a redirected MLS profile")
    profile = json.loads(PROFILE.read_text())
    if args.action == "down":
        return compose(profile, "down")
    if CONFIG.is_symlink() or CONFIG.read_text() != render(profile):
        raise ValueError("The saved MLS configuration has changed")
    home = profile["role"] == "home"
    if not re.fullmatch("forgesworn-mls-[a-f0-9]{24}", profile["volume"]):
        raise ValueError("Invalid volume name")
    label = docker("volume", "inspect", "--format", '{{index .Labels "dev.forgesworn.mls"}}',
                   profile["volume"], capture=True).strip()
    if label != profile["volume"]:
        raise ValueError("Dedicated storage is missing or has the wrong owner")
    running = bool(compose(profile, "ps", "--status", "running", "-q", SERVICE, capture=True).strip())
    if args.action == "set-link-grant":
        if running:
            raise ValueError("Stop the MLS service before replacing its Link grant")
        return install_link_grant(profile, sys.stdin)
    offline = ("run", "--rm", "--no-deps", "-T", SERVICE)
    online = ("exec", "-T", SERVICE, "/usr/local/bin/bothyd", "--config", "/etc/bothy-mls.toml")
    ready = STATE / "initialised"
    if args.action == "init":
        if ready.exists() or (STATE / "enrolment.txt").exists() or running:
            raise ValueError("Already initialised or running. Refusing a second initialisation.")
        command = ("vmls", "init", "--require-master-claim") if home else ("witness", "init", "--new-node")
        result = compose(profile, *offline, *command, capture=True)
        # Keep the public enrolment facts for the operator in case the terminal closes.
        result = result.replace("bothyd witness enrol ", "./bin/forgesworn-node mls enrol ")
        with (STATE / "enrolment.txt").open("x") as output:
            output.write(result)
        print(result, end="")
        ready.touch(mode=0o600)
        return
    if args.action == "pair":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ValueError("Pair in a private terminal")
        if running:
            raise ValueError("Stop this service with mls down before claiming it")
        if home:
            # The node's own claim becomes covered by the restore gate at init.
            # A fresh home must already have its owner when that happens.
            if ready.exists() or (STATE / "enrolment.txt").exists():
                raise ValueError("This home has already been initialised")
            return compose(profile, *offline, "--events-vmls", "false", "--pair")
        if ready.exists():
            return compose(profile, *offline, "--pair")
    if not ready.exists():
        raise ValueError("Run mls init first")
    if args.action == "up":
        compose(profile, "up", "-d", "--no-build", "--pull", "never", SERVICE)
    elif args.action == "status":
        print(profile["role"], "running" if running else "stopped", flush=True)
        if home:
            compose(profile, *(online if running else offline), "vmls", "status")
    elif args.action == "check":
        if not (home and running):
            raise ValueError("The restore check requires a running home")
        compose(profile, *online, "vmls", "check")
    elif args.action == "enrol":
        if home:
            raise ValueError("Enrol a writer on its independent witness")
        for field in (args.subject, args.installation, args.initial_digest):
            if not re.fullmatch(DIGEST, field):
                raise ValueError("Invalid enrolment record")
        if not re.fullmatch(NODE, args.writer):
            raise ValueError("Invalid writer")
        compose(profile, *(online if running else offline), "witness", "enrol",
                "--subject", args.subject, "--installation", args.installation,
                "--writer", args.writer, "--initial-digest", args.initial_digest)
    elif args.action in ("pair-device", "pair-mailbox"):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ValueError("Pair in a private terminal")
        mailbox = args.action == "pair-mailbox"
        if not running or home != mailbox:
            raise ValueError("Start the home before pairing a mailbox" if mailbox
                             else "Start the witness before pairing a device")
        if mailbox:
            # A held or fenced home must not start new device setup.
            compose(profile, *online, "vmls", "check")
        compose(profile, "exec", SERVICE, "/usr/local/bin/bothyd", "--config",
                "/etc/bothy-mls.toml", "events" if mailbox else "witness", "pair")


def main():
    parser = argparse.ArgumentParser(prog="forgesworn-node mls", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    config = commands.add_parser("setup", help="create an isolated local installation")
    config.add_argument("--role", required=True, choices=["home", "witness"])
    config.add_argument("--image", required=True, help="verified local bothyd image")
    config.add_argument("--link-relay", required=True)
    config.add_argument("--require-link-grant", action="store_true", help="require a device grant for the wss relay")
    commands.add_parser("set-link-grant", help="install this stopped node's Link grant from standard input")
    config.add_argument("--nostr-relay", action="append", required=True)
    config.add_argument("--witness", help="independent witness node ID for the home")
    for name in ("init", "pair", "pair-device", "pair-mailbox", "up", "status", "check", "down"):
        commands.add_parser(name)
    enrol = commands.add_parser("enrol", help="on the witness, enrol a home or device writer")
    for flag in ("subject", "installation", "writer", "initial-digest"):
        enrol.add_argument("--" + flag, required=True)
    args = parser.parse_args()
    try:
        with node_operation(ROOT):
            run(args)
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"MLS Docker command failed (exit {exc.returncode})\n")
    except (OSError, ValueError, KeyError, TypeError, OperationConflict) as exc:
        parser.exit(1, f"MLS operation failed: {exc}\n")


if __name__ == "__main__":
    main()

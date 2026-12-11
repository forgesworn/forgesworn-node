"""Inspect or resize the managed Spry UDP relay range between calls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from compose_profile import compose_command, read_env
from managed_profile import configuration_drift, relay_range
from node_files import publish, sync_dir
from operation_lock import CAPACITY_JOURNAL, node_operation

ROOT = Path(__file__).resolve().parents[1]
NODE = "/data/managed/node.json"
RUNTIME = "/opt/kithmoot-node/runtime/bin/node"

# Run in the current Spry network namespace, including Link's loopback alias.
# Check the proposed UDP sockets without sending any network traffic.
IDLE_CHECK = """
import { createSocket } from 'node:dgram'
import { once } from 'node:events'
const [ip, first, count] = process.argv.slice(2)
let status
try {
  const response = await fetch('http://127.0.0.1:3744/v1/status', {
    redirect: 'error', signal: AbortSignal.timeout(5000),
  })
  if (response.ok) status = await response.json()
} catch {
  console.error('Cannot confirm relay activity. Check Spry readiness and retry between calls.')
  process.exit(1)
}
if (status?.ready !== true || status.allocations !== 0) {
  console.error('Relay activity unavailable or active TURN allocations. Retry between calls.')
  process.exit(1)
}
for (let i = 0; i < Number(count); i++) {
  const socket = createSocket('udp4')
  socket.bind(Number(first) + i, ip)
  try { await once(socket, 'listening') }
  catch {
    console.error(`Cannot bind UDP port ${Number(first)+i}. Choose an unused range and check the relay address.`)
    process.exit(1)
  }
  socket.close()
}
"""

# Use the installed bundle's UID to replace only node.json. Verify the completed
# input before publication, even if the controller dies during stdin delivery.
WRITE_RANGE = """
path=/data/managed/node.json
test ! -L /data/managed && test ! -L "$path" && test ! -e /data/managed/initialising || exit 1
current=$(sha256sum "$path")
case "${current%% *}" in
  "$2") exit 0 ;;
  "$1") ;;
  *) echo "Managed configuration changed. Refusing to overwrite it." >&2; exit 1 ;;
esac
umask 077
tmp=$(mktemp "$path.capacity.XXXXXX")
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
echo "$2  $tmp" | sha256sum -c - >/dev/null
sync -f "$tmp"
mv -T "$tmp" "$path"
sync -f "$path"
"""


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def change_env(text, ports):
    lines = text.splitlines(keepends=True)
    indices = [i for i, line in enumerate(lines) if re.match(r"^\s*(?:export\s+)?SPRY_RELAY_PORTS\s*=", line)]
    if not indices:
        return text + ("" if text.endswith("\n") else "\n") + f"SPRY_RELAY_PORTS={ports}\n"
    index = indices[0]
    line = lines[index]
    if len(indices) > 1 or not re.fullmatch(r"SPRY_RELAY_PORTS=[0-9:]*(?:\r?\n)?", line):
        raise ValueError("Use a single plain SPRY_RELAY_PORTS=FIRST:LAST line in .env.")
    lines[index] = re.sub(r"=[0-9:]*", f"={ports}", line)
    return "".join(lines)


def planned_env(live, record, rollback):
    # Keep unrelated .env values out of the recovery journal. If the original
    # setting was absent, remove exactly the bytes appended by change_env.
    if digest(live) == record["before"]:
        return live if rollback else change_env(live, record["ports"])
    if rollback and digest(live) == record["after"]:
        old = (live[:record["length"]] if record["setting"] is None else
               change_env(live, record["setting"]))
        if digest(old) == record["before"]:
            return old
    raise RuntimeError(".env changed during maintenance. Restore the matching .env before recovery.")


def change_node(raw, ports):
    first, count = relay_range(ports)
    saved = json.loads(raw)
    listeners = (saved["deskPort"], saved["spryPort"], saved["shelterPort"],
                 saved["turnPorts"]["udpTcp"], saved["turnPorts"]["tls"])
    if any(first <= port < first + count for port in listeners):
        raise ValueError("The proposed range overlaps a managed listener.")
    return json.dumps(dict(saved, relayPortFirst=first, relayPortCount=count), indent=2, ensure_ascii=False) + "\n"


class Capacity:
    def __init__(self, root, lock):
        self.root, self.lock = root, lock
        self.journal = root / CAPACITY_JOURNAL
        self.env = root / ".env"
        self.values = read_env(self.env)
        if (self.env.is_symlink() or not re.fullmatch("[a-f0-9]{64}", self.values.get("ROOM_BUNDLE_SHA256", ""))
                or self.values.get("SHARED_PROXY") == "true"):
            raise ValueError("Use a configured managed-room installation with its original .env.")
        if "SPRY_RELAY_PORTS" in os.environ:
            raise ValueError("Unset SPRY_RELAY_PORTS in your shell before resizing.")
        if (root / "state/tls/.restart-pending").exists():
            raise ValueError("Finish certificate maintenance before resizing.")
        self.compose = compose_command(root, self.values)

    def run(self, *args, data=None, **environment):
        return subprocess.run(args, check=True, cwd=self.root, pass_fds=(self.lock,),
                              env={**os.environ, **environment}, text=True, input=data,
                              stdout=subprocess.PIPE).stdout

    def layout(self, **overrides):
        config = json.loads(self.run(*self.compose, "config", "--format", "json", **overrides))
        service = config["services"]["spry"]
        mounts = [row for row in service["volumes"] if row["target"] == "/data"]
        if (len(mounts) != 1 or mounts[0]["type"] != "volume" or mounts[0]["source"] != "spry-state"
                or service["image"] != "forgesworn-managed-rooms:" + self.values["ROOM_BUNDLE_SHA256"]):
            raise ValueError("Expected the installed managed bundle and its spry-state volume.")
        volume = config["volumes"]["spry-state"]["name"]
        created = self.run("docker", "volume", "inspect", "--format", "{{.CreatedAt}}", volume).strip()
        image = self.run("docker", "image", "inspect", "--format", "{{.Id}}", service["image"]).strip()
        environment = service["environment"]
        ports = environment.pop("SPRY_RELAY_PORTS")
        identity = {"project": config["name"], "volume": volume, "created": created, "image": image,
                    "service": digest(json.dumps(service, sort_keys=True))}
        return identity, {**environment, "SPRY_RELAY_PORTS": ports}

    def running(self, identity, expected=None):
        ids = self.run(*self.compose, "ps", "--status", "running", "-q", "spry").split()
        if not ids:
            return None
        if len(ids) != 1:
            raise ValueError("Expected a single managed Spry service.")
        row, = json.loads(self.run("docker", "inspect", ids[0]))
        if (row["Image"] != identity["image"]
                or [m.get("Name") for m in row["Mounts"] if m["Destination"] == "/data"] != [identity["volume"]]):
            raise ValueError("The running node uses a different managed image or state volume.")
        if expected is not None:
            if row["State"].get("Health", {}).get("Status") != "healthy":
                raise ValueError("Wait for managed rooms to become healthy before resizing.")
            if any(f"{name}={expected[name]}" not in row["Config"]["Env"]
                   for name in ("SPRY_RELAY_PORTS", "PUBLIC_HOST", "PUBLIC_IP")):
                raise ValueError("The running node uses different settings.")
        return ids[0]

    def idle(self, container, ports=None):
        first, count = relay_range(ports) if ports else (0, 0)
        self.run("docker", "exec", "-i", container, RUNTIME, "--input-type=module", "-",
                 self.values["PUBLIC_IP"], str(first), str(count), data=IDLE_CHECK)

    def write_range(self, record, rollback):
        identity = record["identity"]
        before, after = record["node"], change_node(record["node"], record["ports"])
        if rollback:
            before, after = after, before
        volume = identity["volume"]
        if self.run("docker", "ps", "-q", "--filter", "volume=" + volume).strip():
            raise RuntimeError("A container is still using managed state.")
        self.run("docker", "run", "--rm", "--network", "none", "--read-only", "--pull", "never",
                 "--name", record["helper"], "-i", "--mount", f"type=volume,src={volume},dst=/data",
                 "--entrypoint", "/bin/sh", identity["image"], "-ec", WRITE_RANGE, "sh",
                 digest(before), digest(after), data=after)

    def install(self, record, rollback=False):
        original = self.env.read_bytes().decode()
        contents = planned_env(original, record, rollback)
        self.run(*self.compose, "stop", "spry")
        self.write_range(record, rollback)
        if self.env.read_bytes().decode() != original:
            raise RuntimeError(".env changed during maintenance. Restore the matching .env before recovery.")
        if contents != original:
            publish(self.env, contents)
        identity, environment = self.layout()
        if identity != record["identity"] or environment["SPRY_RELAY_PORTS"] != (
                record["previous"] if rollback else record["ports"]):
            raise ValueError("Compose settings changed during maintenance.")
        self.run(*self.compose, "up", "-d", "--wait", "--wait-timeout", "120", "--no-deps", "spry")
        if not self.running(identity, environment):
            raise ValueError("Managed rooms did not restart.")
        self.journal.unlink()
        sync_dir(self.journal.parent)

    def recover(self):
        if not self.journal.exists():
            print("No interrupted capacity change.")
            return
        record = json.loads(self.journal.read_text())
        if not re.fullmatch(r"fsn-capacity-[0-9a-f]{32}", record["helper"]):
            raise ValueError("Invalid helper name in capacity journal.")
        identity, _ = self.layout()
        if identity != record["identity"]:
            raise ValueError("Restore the original project, managed bundle, settings and volume before recovery.")
        container = self.running(identity)
        if container:
            self.idle(container)
        # A killed Docker client can leave the named helper finishing its write.
        active = self.run("docker", "ps", "-aq", "--filter", f"name=^/{record['helper']}$").strip()
        if active:
            self.run("docker", "rm", "-f", active)
        self.install(record, rollback=True)
        print("Recovered the original relay range and restarted managed rooms.")

    def resize(self, ports, apply):
        identity, environment = self.layout()
        container = self.running(identity, environment)
        if not container:
            raise ValueError("Start the managed node before inspecting or changing capacity.")
        raw = self.run("docker", "exec", container, "cat", NODE)
        drift = configuration_drift(environment, json.loads(raw))
        previous = environment["SPRY_RELAY_PORTS"]
        if any(environment[key] != self.values.get(key) for key in ("PUBLIC_IP", "PUBLIC_HOST")):
            raise ValueError("The effective relay IP or hostname differs from .env.")
        if drift or (self.values.get("SPRY_RELAY_PORTS") or "49160:49191") != previous:
            raise ValueError("Resolve managed configuration drift for " + ", ".join(drift or ["SPRY_RELAY_PORTS"]))
        print(f"Managed Spry is configured for {relay_range(previous)[1]} UDP relay ports ({previous}).")
        link = self.values.get("ROOM_LINK_HOME") == "true"
        if link:
            print("The tested two-room Link profile uses 128 ports (49160:49287). Keep these local to the home node.")
        if not ports:
            print("Preview a resize with capacity --ports FIRST:LAST.")
            return
        if previous == ports:
            print("The requested range is already installed.")
            return
        change_node(raw, ports)
        old = self.env.read_bytes().decode()
        new = change_env(old, ports)
        candidate, settings = self.layout(SPRY_RELAY_PORTS=ports)
        if candidate != identity or settings["SPRY_RELAY_PORTS"] != ports:
            raise ValueError("A Compose override prevents changing only the relay range.")
        print(f"New range {ports} ({relay_range(ports)[1]} ports). This restarts managed rooms, Spry and Wok.")
        if not link:
            print("Allow the new UDP range on the host and provider firewalls before applying.")
        if not apply:
            print("Take a backup and keep its matching .env. Add --apply between calls to proceed.")
            return
        self.journal.parent.mkdir(mode=0o700, exist_ok=True)
        sync_dir(self.root)
        record = {"before": digest(old), "after": digest(new), "length": len(old),
                  "setting": self.values.get("SPRY_RELAY_PORTS"),
                  "node": raw, "identity": identity, "previous": previous, "ports": ports,
                  "helper": "fsn-capacity-" + uuid.uuid4().hex}
        self.idle(container, ports)
        publish(self.journal, json.dumps(record))
        try:
            self.install(record)
        except BaseException:
            if self.journal.exists():
                print("Resize failed. Returning to the previous range.", file=sys.stderr)
                self.install(record, rollback=True)
            raise
        print(f"Installed {ports}. Run verify from another network and check an existing room.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ports", metavar="FIRST:LAST", help="preview a new range of 1–512 ports")
    group.add_argument("--recover", action="store_true", help="roll back an interrupted resize")
    parser.add_argument("--apply", action="store_true", help="install the new range and restart managed rooms")
    args = parser.parse_args()
    if args.apply and not args.ports:
        parser.error("--apply requires --ports")
    try:
        if args.ports is not None:
            relay_range(args.ports)
        with node_operation(ROOT, capacity_recovery=args.recover) as lock:
            operation = Capacity(ROOT, lock)
            if args.recover:
                operation.recover()
            else:
                operation.resize(args.ports, args.apply)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as error:
        if (ROOT / CAPACITY_JOURNAL).exists():
            print("Unfinished resize. Run ./bin/forgesworn-node capacity --recover.", file=sys.stderr)
        sys.exit(f"Capacity: {error}")


if __name__ == "__main__":
    main()

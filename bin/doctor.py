"""Read local configuration, service health and capacity without restarting services."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import time

from compose_profile import check_git_service, compose_command, read_env
from link_status import link_status
from managed_profile import configuration_drift
from monitor import LINK_SOCKET, relay_status
from operation_lock import CAPACITY_JOURNAL, LINK_TLS_JOURNAL
from tls_check import handshake
from upgrade import WOK_WITHOUT_PROBE, image_changes

ROOT = Path(__file__).resolve().parents[1]
UNAVAILABLE = (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError, IndexError, AttributeError)
INSPECT = """{"service":{{json (index .Config.Labels "com.docker.compose.service")}},
"state":{{json .State.Status}},"health":{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},
"image":{{json .Config.Image}},"environment":{{json .Config.Env}}}""".replace("\n", "")


def run(*command):
    return subprocess.run(command, cwd=ROOT, check=True, timeout=10, capture_output=True, text=True).stdout


def expiry(directory, prefix, name):
    # Trust the installed leaf only for this local check. Public trust, what
    # the gateway actually serves and outside reachability belong to verify.
    chain = directory / f"{prefix}fullchain.pem"
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain, directory / f"{prefix}privkey.pem", password=lambda: "")
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=str(chain))
    client.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    client.hostname_checks_common_name = False
    return ssl.cert_time_to_seconds(handshake(client, server, name)["notAfter"])


def instances(compose):
    ids = run(*compose, "ps", "--all", "--quiet").split()
    result = {}
    if ids:
        for line in run("docker", "inspect", "--format", INSPECT, *ids).splitlines():
            row = json.loads(line)
            result.setdefault(row["service"], []).append(row)
    return result


def environment_matches(expected, actual):
    # Compose escapes literal dollars so its rendered config can be read
    # back as YAML. Docker receives the original value, e.g. the final $
    # in the gateway's NGINX_ENVSUBST_FILTER regular expression.
    return all(f"{key}={value.replace('$$', '$')}" in actual
               for key, value in expected.items() if value is not None)


def diagnose():
    checks = []

    def add(name, status, detail, action=""):
        checks.append({"name": name, "status": status, "detail": detail,
                       **({"action": action} if status != "ok" else {})})

    for path, action in (
        ("backup/.restore", "Wait for maintenance to finish. If interrupted, run restore --recover."),
        (CAPACITY_JOURNAL, "Wait for the resize to finish. If interrupted, run capacity --recover."),
        (LINK_TLS_JOURNAL, "Finish install-tls with the issued chain and key."),
        ("state/tls/.restart-pending", "Finish renew or sync-certs before taking a backup."),
    ):
        if (ROOT / path).exists():
            add("maintenance", "failed", f"Pending {path}", action)

    values = read_env(ROOT / ".env")
    if not values.get("PUBLIC_HOST"):
        add("configuration", "failed", "Missing .env or PUBLIC_HOST.", "Complete setup first.")
        return checks
    managed = bool(values.get("ROOM_BUNDLE_SHA256"))
    link = values.get("ROOM_LINK_HOME") == "true"
    profile = "Link home" if link else "managed rooms" if managed else "standalone"
    host = values["PUBLIC_HOST"]
    renew = "install-tls" if link else "sync-certs" if values.get("SHARED_PROXY") == "true" else "renew"
    for label, prefix, name in (("https", "", host), ("turn", "turn-", "turn." + host)):
        action = f"Check the certificate, private key and DNS names. Finish {renew}."
        try:
            end = expiry(ROOT / "state/tls", prefix, name)
            date = datetime.fromtimestamp(end, timezone.utc).date()
            add(label, "warning" if end - time.time() < 604800 else "ok",
                f"Installed pair matches. Leaf expires {date} UTC.", action)
        except (ssl.SSLError, ValueError):
            add(label, "failed", "Invalid local certificate, name, dates or matching key.", action)
        except (OSError, RuntimeError):
            add(label, "unknown", "Could not check the installed pair.", action)

    if link:
        try:
            snapshot = link_status(os.environ.get("ROOM_LINK_STATUS_SOCKET", LINK_SOCKET))
            if not snapshot:
                raise ValueError()
            used, limit = snapshot["activeStreams"], snapshot["maxStreams"]
            status = "failed" if not snapshot["peerConnected"] else "warning" if used >= limit else "ok"
            connected = "connected" if snapshot["peerConnected"] else "disconnected"
            add("link", status, f"Edge {connected}. {used}/{limit} streams in use.",
                "Check both adapters, the selected relay and stream limits.")
        except UNAVAILABLE:
            add("link", "unknown", "No live Link counters.", "Check the home adapter and ROOM_LINK_STATUS_SOCKET.")

    free = shutil.disk_usage(ROOT).free
    add("host-storage", "ok" if free else "failed", f"{free} bytes available on the installation filesystem.",
        "Free space on the installation filesystem.")
    try:
        compose = compose_command(ROOT, values)
        services = json.loads(run(*compose, "config", "--format", "json"))["services"]
        spry = services["spry"]["environment"]
        add("configuration", "ok", f"Compose rendered the {profile} profile.")
    except UNAVAILABLE:
        add("configuration", "unknown", "Cannot render Compose settings.", "Check the Compose plugin, profile and .env.")
        return checks

    # Compare the images Compose will use, including local overrides. Never
    # echo image URLs, environment values, probe bodies or Docker errors.
    defaults = read_env(ROOT / ".env.example")
    selected = {**values, **{k.upper() + "_IMAGE": v["image"] for k, v in services.items() if "image" in v}}
    changes = image_changes(selected, defaults)
    if "WOK_IMAGE" in changes and selected["WOK_IMAGE"] == WOK_WITHOUT_PROBE:
        add("images", "failed", "The selected Wok image lacks the required health probe.",
            "Run upgrade and review any image override before applying changes.")
    elif changes:
        add("images", "warning", "Older defaults for " + ", ".join(sorted(changes)) + ".", "Review upgrade.")
    else:
        add("images", "ok", "No obsolete default image pins detected.")

    names = ["spry", "wildbloom", "gateway"]
    if not managed:
        names.append("wok")
    if (values.get("FRAY_RELAY") or values.get("WINTER_GRID_RELAY")) == "true":
        names.append("winter-grid-relay")
    if values.get("GIT_NODE") == "true":
        names.append("git")
    try:
        running = instances(compose)
    except UNAVAILABLE:
        running = None
    for name in names:
        if running is None:
            add(name, "unknown", "Cannot inspect containers.", "Check Docker access.")
        elif len(running.get(name, [])) != 1 or name not in services:
            add(name, "failed", "Expected one service container.", "Check the selected project and run status.")
        else:
            row = running[name][0]
            spec = services[name]
            if name == "git":
                try:
                    check_git_service(values, spec)
                except ValueError as error:
                    add(name, "failed", str(error), "Review the Git Compose overlay.")
                    continue
            if (row["image"] != spec["image"] or
                    not environment_matches(spec.get("environment", {}), row["environment"])):
                add(name, "failed", "Container image or settings differ from Compose.",
                    "Review the effective settings and run up between calls.")
            elif row["state"] != "running" or row["health"] != "healthy":
                add(name, "failed", "Container is stopped, unhealthy or has no health result.",
                    "Run status and check the service locally.")
            else:
                add(name, "ok", "Running and healthy.")

    minimum = 0
    if managed:
        try:
            saved = json.loads(run(*compose, "exec", "-T", "spry", "cat", "/data/managed/node.json"))
            drift = configuration_drift(spry, saved)
            add("managed-settings", "failed" if drift else "ok",
                "Saved settings differ for " + ", ".join(drift) if drift else "Saved settings match Compose.",
                "Restore matching settings before restarting. Use capacity for relay changes.")
            minimum = int(saved["minFreeBytes"])
        except UNAVAILABLE:
            add("managed-settings", "unknown", "Cannot compare saved settings.", "Check the bundle and managed volume.")

    for service in ("spry", "wildbloom", "git"):
        if service not in names:
            continue
        try:
            df = run(*compose, "exec", "-T", service, "df", "-Pk", "/data")
            free = int(df.splitlines()[-1].split()[3]) * 1024
            reserve = minimum if service == "spry" else 0
            add(service + "-storage", "ok" if free > 0 and free >= reserve else "failed",
                f"{free} bytes available on /data." + (f" Managed reserve {reserve} bytes." if reserve else ""),
                "Free space on the data filesystem.")
        except UNAVAILABLE:
            add(service + "-storage", "unknown", "Cannot read /data space.", "Check the container and data volume.")

    try:
        relay = relay_status(compose, managed)
        first, last = map(int, spry["SPRY_RELAY_PORTS"].split(":"))
        limit = relay["capacity"] if managed else min(int(spry["SPRY_MAX_ALLOCATIONS"]), last - first + 1)
        if not (1 <= first <= last <= 65535 and 1 <= limit <= 512):
            raise ValueError()
        active = relay.get("allocations")
        detail = f"{limit} allocation slots." if active is None else f"{active}/{limit} allocations in use."
        if not relay["ready"]:
            detail = "Spry is unready. " + detail
        warning = (link and limit < 128) or (active is not None and active >= limit)
        add("relay", "failed" if not relay["ready"] else "warning" if warning else "ok", detail,
            "Check Spry readiness and review capacity." if managed else "Check Spry readiness and allocation limits.")
    except UNAVAILABLE:
        add("relay", "unknown", "Cannot confirm readiness and capacity.", "Check Spry and the configured relay range.")
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit one machine-readable report")
    args = parser.parse_args()
    try:
        checks = diagnose()
    except UNAVAILABLE:
        checks = [{"name": "installation", "status": "unknown", "detail": "Cannot inspect installation.",
                   "action": "Check the local configuration and permissions."}]
    ok = all(check["status"] in ("ok", "warning") for check in checks)
    if args.json:
        print(json.dumps({"ok": ok, "checks": checks}))
    else:
        print("Local node checks. Run verify separately to test public routes.")
        for check in checks:
            print(f"[{check['status']}] {check['name']}  {check['detail']}", check.get("action", ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

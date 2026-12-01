#!/usr/bin/env python3
"""Serve the managed node's operator dashboard on the Docker host."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
from threading import Lock
import time
import webbrowser

from operation_lock import OperationConflict, node_operation


ASSETS = Path(__file__).resolve().parents[1] / "admin"
SERVICES = ("spry", "wildbloom", "gateway")
# Link names a failed session attempt with a short lowercase word.
FAIL_REASON = re.compile(r"[a-z][a-z -]{0,31}")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/details.js": ("details.js", "text/javascript; charset=utf-8"),
    "/network.js": ("network.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
INSPECT = """{"id":{{json .Id}},"name":{{json .Name}},
"service":{{json (index .Config.Labels "com.docker.compose.service")}},
"state":{{json .State.Status}},"health":{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},
"startedAt":{{json .State.StartedAt}},"restartCount":{{json .RestartCount}},
"image":{{json .Config.Image}},"network":{{json .HostConfig.NetworkMode}},
"logDriver":{{json .HostConfig.LogConfig.Type}},
"logSize":{{json (index .HostConfig.LogConfig.Config "max-size")}},
"logFiles":{{json (index .HostConfig.LogConfig.Config "max-file")}},
"ports":{{json (index .NetworkSettings "Ports")}}}""".replace("\n", "")
WILDBLOOM_HEALTH = r"""
printf '%s\n' "$WILDBLOOM_MAX_BLOB_BYTES" "$WILDBLOOM_STORAGE_PROOFS" "$WILDBLOOM_DIRECT_HTTPS_MIRRORS"
df -Pk /data | awk 'NR==2 {print $4}'
IFS=: read -r host port <<< "$WILDBLOOM_BIND"
exec 3<>"/dev/tcp/$host/$port"
printf 'GET /healthz HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n' >&3
cat <&3
"""
GATEWAY_CERTIFICATE = """
openssl x509 -in /etc/nginx/tls/fullchain.pem -noout -subject -issuer -enddate -nameopt RFC2253
"""


class AdminError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def command(*args, timeout=8, script=None, check=True, pass_fds=()):
    return subprocess.run(
        args, input=script, text=True, capture_output=True, check=check, timeout=timeout, pass_fds=pass_fds,
    ).stdout


def optional(probe, *args):
    try:
        return probe(*args)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return None


def managed_probe(container, file, link_home=False):
    script = (ASSETS / file).read_text()
    if file in {"network-status.mjs", "link-checks.mjs"}:
        script = (ASSETS / "gateway-transport.mjs").read_text() + """
const configuration = JSON.parse(await readFile('/data/managed/node.json', 'utf8'))
const { gatewayRequest, linkTls, directTurnTls } = await gatewayTransport(configuration, process.argv.includes('--link-home'))
""" + script
    output = command(
        "docker", "exec", "-i", container, "/opt/kithmoot-node/runtime/bin/node",
        "--input-type=module", "-", *(["--link-home"] if link_home else []), script=script,
    )
    return json.loads(output)


def link_status(path):
    """Read only live aggregate home counters. A leftover socket cannot answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        client.connect(os.fspath(path))
        with client.makefile("rb") as source:
            raw = source.read(2049)
    if len(raw) > 2048:
        return None
    data = json.loads(raw)
    fields = ("activeStreams", "maxStreams", "refusedCapacity", "setupFailures")
    if (not isinstance(data, dict) or data.get("role") != "home"
            or type(data.get("peerConnected")) is not bool
            or any(type(data.get(key)) is not int or data[key] < 0 for key in fields)
            or not 0 <= data["activeStreams"] <= data["maxStreams"] or data["maxStreams"] == 0):
        return None
    status = {key: data[key] for key in ("peerConnected", *fields)}
    # Adapters older than these two fields omit them.
    if "connectFailures" in data:
        failures, reason = data["connectFailures"], data.get("lastConnectFailure")
        if (type(failures) is not int or failures < 0
                or not (reason is None or isinstance(reason, str) and FAIL_REASON.fullmatch(reason))):
            return None
        status.update(connectFailures=failures, lastConnectFailure=reason)
    return status


def wildbloom_status(container):
    output = command("docker", "exec", container, "bash", "-ec", WILDBLOOM_HEALTH)
    max_blob, proofs, mirrors, free, http = output.split("\n", 4)
    head, separator, body = http.partition("\n\n")
    response = {}
    if separator and head.startswith(("HTTP/1.0 200 ", "HTTP/1.1 200 ")):
        response = json.loads(body)
    storage = response.get("storage") or {}
    return {
        "ready": response.get("status") == "ok",
        "blobs": storage.get("blobs"),
        "bytes": storage.get("bytes"),
        "reservedBytes": storage.get("reserved_bytes"),
        "committedBytes": storage.get("committed_bytes"),
        "quotaBytes": storage.get("quota_bytes"),
        "maxBlobBytes": int(max_blob) if max_blob.isdecimal() else None,
        "freeBytes": int(free) * 1024 if free.isdecimal() else None,
        "storageProofs": proofs == "true" if proofs in {"true", "false"} else None,
        "directMirrors": mirrors == "true" if mirrors in {"true", "false"} else None,
    }


def gateway_certificate(container):
    output = command("docker", "exec", container, "sh", "-ec", GATEWAY_CERTIFICATE)
    certificate = dict(line.split("=", 1) for line in output.splitlines())
    return {
        "subject": certificate.get("subject"),
        "issuer": certificate.get("issuer"),
        "expiresAt": datetime.strptime(certificate["notAfter"], "%b %d %H:%M:%S %Y %Z")
        .replace(tzinfo=timezone.utc).isoformat(),
    }


def doctor(container, link_home=False):
    if link_home:
        checks = managed_probe(container, "link-checks.mjs", True)["checks"]
        return {"checkedAt": datetime.now(timezone.utc).isoformat(), "checks": checks}
    # The doctor exits nonzero if an individual check fails. Its output is
    # still a report. The mounted public cert lets it check the local pilot.
    output = command(
        "docker", "exec", "-e", "NODE_EXTRA_CA_CERTS=/run/secrets/turn_fullchain", container,
        "/opt/kithmoot-node/kithmoot-node", "doctor", "--state", "/data/managed", check=False,
    )
    report = json.loads(output)
    checks = [{"name": check["name"], "ok": check["ok"] is True} for check in report["checks"]
              if re.fullmatch(r"STUN-(UDP|TCP|TLS)-[0-9]+", check["name"])
              or check["name"] in {"storage-reserve", "local-supervisor", "local-DNS",
                                   "HTTPS-profile-and-identity", "WSS-authentication-challenge"}]
    return {"checkedAt": datetime.now(timezone.utc).isoformat(), "checks": checks}


def resources(*containers):
    if not containers:
        return {}
    output = command("docker", "stats", "--no-stream", "--no-trunc", "--format", "{{json .}}", *containers)
    return {row["ID"]: {"cpu": row["CPUPerc"], "memory": row["MemUsage"]}
            for row in map(json.loads, output.splitlines())}


def shares_network(container, others):
    targets = {container["id"], container["id"][:12], container["name"].lstrip("/")}
    return any(other["network"].startswith("container:")
               and other["network"].split(":", 1)[1] in targets for other in others)


def host_bindings(containers):
    bindings = [
        {"address": binding["HostIp"], "port": binding["HostPort"], "target": target}
        for row in containers.values()
        for target, mappings in (row["ports"] or {}).items()
        for binding in mappings or []
    ]
    return sorted(bindings, key=lambda binding: (int(binding["port"]), binding["target"], binding["address"]))


def host_route(address):
    ipv6 = ":" in address
    if sys.platform == "darwin":
        output = command("route", "-n", "get", "-inet6" if ipv6 else "-inet", address, timeout=2, check=False)
        match = re.search(r"^\s*interface:\s+(\S+)", output, re.MULTILINE)
        return match[1] if match else ""
    if sys.platform == "linux":
        output = command("ip", "-j", "-6" if ipv6 else "-4", "route", "get", address, timeout=2, check=False)
        routes = json.loads(output or "[]")
        return routes[0].get("dev", "") if routes else ""
    return None


def mac_network_services():
    if sys.platform != "darwin":
        return {}, None
    vpns = {}
    services = optional(command, "scutil", "--nc", "list") or ""
    for service, name in re.findall(r'\(Connected\)\s+([A-Fa-f0-9-]{36})\s+VPN[^\n]*?"([^"\n]+)"', services):
        status = optional(command, "scutil", "--nc", "status", service) or ""
        for device in re.findall(r"^\s*InterfaceName\s*:\s+(\S+)", status, re.MULTILINE):
            vpns[device] = name
    resolver = optional(command, "scutil", "--dns") or ""
    primary = re.search(r"^resolver #1\n(.*?)(?:\n\s*\n|\Z)", resolver, re.MULTILINE | re.DOTALL)
    interface = re.search(r"^\s*if_index\s*:\s+\d+\s+\(([^)]+)\)", primary[1], re.MULTILINE) if primary else None
    return vpns, interface[1] if interface else None


def host_network():
    # These are routing-table queries. The sample addresses receive no traffic.
    vpns, resolver = mac_network_services()
    return {
        "platform": sys.platform,
        "ipv4": [optional(host_route, address) for address in ("9.9.9.9", "192.0.2.1")],
        "ipv6": optional(host_route, "2001:db8::1"),
        "tunnels": vpns,
        "resolverInterface": resolver,
    }


def host_tor():
    processes = optional(command, "pgrep", "-x", "tor")
    sockets = ""
    if processes:
        try:
            sockets = command("lsof", "-nP", "-a", "-c", "tor", "-iTCP", "-sTCP:LISTEN", "-Fn",
                              timeout=2, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    ports = []
    for host, port in sorted(set(re.findall(r"^n(127\.0\.0\.1|\[::1\]):(9050|9150)$", sockets, re.MULTILINE))):
        try:
            with socket.create_connection((host.strip("[]"), int(port)), timeout=0.5) as connection:
                connection.sendall(b"\x05\x01\x00")
                with connection.makefile("rb") as reply:
                    if reply.read(2) == b"\x05\x00":
                        ports.append(int(port))
        except OSError:
            pass
    return {
        "installed": shutil.which("tor") is not None,
        "running": bool(processes) if shutil.which("pgrep") else None,
        "socksPorts": sorted(set(ports)),
    }


def wildbloom_privacy(container):
    flags = command("docker", "exec", container, "sh", "-ec", r"""
printf '%s\n' "${WILDBLOOM_NO_TOR:-unknown}"
if test -n "${WILDBLOOM_MIRROR_PROXY:-}"; then printf 'true\n'; else printf 'false\n'; fi
""").splitlines()
    no_tor, proxy = flags
    return {"managedTor": no_tor == "false" if no_tor in {"true", "false"} else None, "mirrorProxy": proxy == "true"}


def gateway_privacy(container):
    config = command("docker", "exec", container, "nginx", "-T", timeout=5)
    access = re.findall(r"^\s*access_log\s+([^\s;]+)", config, re.MULTILINE)
    levels = re.findall(r"^\s*error_log\s+\S+\s+([a-z]+)\s*;", config, re.MULTILINE)
    return {
        "accessLogs": "enabled" if any(value != "off" for value in access) else "off" if access else "default",
        "errorLevels": sorted(set(levels)),
        "forwardsPeerAddress": any(value.strip() not in {'""', "''"} for value in re.findall(
            r"^\s*proxy_set_header\s+X-Forwarded-For\s+([^;]+);", config, re.MULTILINE | re.IGNORECASE,
        )),
    }


def loopback_binding(binding):
    try:
        return ip_address(binding["address"]).is_loopback
    except ValueError:
        return False


def network_driver(containers):
    container = containers.get("spry")
    if not container:
        return None
    mode = container["network"]
    if mode.startswith("container:"):
        owner = next((row for row in containers.values() if shares_network(row, (container,))), None)
        if not owner:
            return "shared namespace"
        mode = owner["network"]
    if mode in {"host", "none"}:
        return mode
    network = "bridge" if mode == "default" else mode
    driver = optional(command, "docker", "network", "inspect", "--format", "{{.Driver}}", network)
    return driver.strip() if driver else None


class Operator:
    def __init__(self, compose):
        self.compose = compose
        self.link_home = any(Path(option).name == "compose.link-home.yaml" for option in compose)
        self.status_socket = os.environ.get("ROOM_LINK_STATUS_SOCKET", "/run/forgesworn-room-link-home/status.sock")
        self.lock = Lock()
        self.last_sample = None
        self.sampled_at = 0

    def containers(self):
        try:
            ids = command(*self.compose, "ps", "--all", "--quiet", *SERVICES).splitlines()
            if not ids:
                return {}
            output = command("docker", "container", "inspect", "--format", INSPECT, *ids)
            rows = list(map(json.loads, output.splitlines()))
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise AdminError(503, "Could not read this node's Docker services.") from error
        by_service = {row["service"]: row for row in rows}
        if len(by_service) != len(rows) or by_service.keys() - set(SERVICES):
            raise AdminError(503, "Expected one container for each configured service.")
        return by_service

    def snapshot(self):
        if not self.lock.acquire(timeout=5):
            raise AdminError(409, "A node operation is still in progress.")
        try:
            if self.last_sample is not None and time.monotonic() - self.sampled_at < 3:
                return self.last_sample
            self.last_sample = self.collect()
            self.sampled_at = time.monotonic()
            return self.last_sample
        finally:
            self.lock.release()

    def collect(self):
        containers = self.containers()
        running = {service: row["id"] for service, row in containers.items() if row["state"] == "running"}
        # Sample CPU before starting processes inside the services.
        load = optional(resources, *running.values()) or {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            managed = pool.submit(optional, managed_probe, running["spry"], "managed-status.mjs") if "spry" in running else None
            storage = pool.submit(optional, wildbloom_status, running["wildbloom"]) if "wildbloom" in running else None
            certificate = pool.submit(optional, gateway_certificate, running["gateway"]) if "gateway" in running else None
        services = {}
        for name, row in containers.items():
            shared = shares_network(row, containers.values())
            services[name] = {
                "state": row["state"], "health": row["health"], "startedAt": row["startedAt"],
                "restartCount": row["restartCount"], "networkShared": shared, "image": row["image"],
                "canRestart": row["state"] == "running" and not shared, **load.get(row["id"], {}),
            }
        return {
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "services": services,
            **({"linkHome": optional(link_status, self.status_socket)} if self.link_home else {}),
            "ports": host_bindings(containers),
            "hostNetwork": any(row["network"] == "host" for row in containers.values()),
            **((managed.result() or {}) if managed else {}),
            "wildbloom": storage.result() if storage else None,
            "gateway": certificate.result() if certificate else None,
        }

    def diagnostics(self):
        with self.lock:
            container = self.containers().get("spry")
            if not container or container["state"] != "running":
                raise AdminError(409, "Start the managed-room container to run node diagnostics.")
            result = optional(doctor, container["id"], self.link_home)
            if result is None:
                raise AdminError(503, "The node diagnostic command did not return a report.")
            return result

    def network(self):
        containers = self.containers()
        running = {name: row["id"] for name, row in containers.items() if row["state"] == "running"}
        with ThreadPoolExecutor(max_workers=5) as pool:
            host = pool.submit(host_network)
            tor = pool.submit(host_tor)
            node = pool.submit(optional, managed_probe, running["spry"], "network-status.mjs", self.link_home) if "spry" in running else None
            wildbloom = pool.submit(optional, wildbloom_privacy, running["wildbloom"]) if "wildbloom" in running else None
            gateway = pool.submit(optional, gateway_privacy, running["gateway"]) if "gateway" in running else None
        ports = host_bindings(containers)
        host_mode = any(row["network"] == "host" for row in containers.values())
        if host_mode:
            scope = "host"
        elif not ports:
            scope = "unpublished"
        else:
            scope = "loopback" if all(map(loopback_binding, ports)) else "non-loopback"
        return {
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "host": host.result(),
            "tor": tor.result(),
            "node": node.result() if node else None,
            **({"linkHome": optional(link_status, self.status_socket)} if self.link_home else {}),
            "wildbloom": wildbloom.result() if wildbloom else None,
            "gateway": gateway.result() if gateway else None,
            "bindings": ports,
            "scope": scope,
            "networkDriver": network_driver(containers),
            "logs": {name: {"driver": row["logDriver"], "size": row["logSize"], "files": row["logFiles"]}
                     for name, row in containers.items()},
        }

    def restart(self, service):
        if not self.lock.acquire(timeout=5):
            raise AdminError(409, "A node check or restart is in progress.")
        try:
            with node_operation(ASSETS.parent) as lock:
                self.last_sample = None
                containers = self.containers()
                row = containers.get(service)
                if not row or row["state"] != "running":
                    raise AdminError(409, "This service is currently stopped.")
                if shares_network(row, containers.values()):
                    raise AdminError(409, "This service shares its network with other node services.")
                command("docker", "container", "restart", row["id"], timeout=45, pass_fds=(lock,))
        except OperationConflict as error:
            raise AdminError(409, str(error)) from error
        except (OSError, subprocess.SubprocessError) as error:
            raise AdminError(503, "Restart result unavailable. Check the service health.") from error
        finally:
            self.lock.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def json_reply(self, status, data):
        self.reply(status, json.dumps(data).encode())

    def same_site(self):
        return (
            self.headers.get_all("Host") == [self.server.host]
            and self.headers.get("Sec-Fetch-Site", "none") in {"none", "same-origin"}
            and self.headers.get("Origin", self.server.origin) == self.server.origin
        )

    def authorize(self):
        credentials = self.headers.get_all("Authorization", [])
        return len(credentials) == 1 and secrets.compare_digest(
            credentials[0].encode("latin-1"), self.server.authorization,
        )

    def do_GET(self):
        path = self.path.partition("?")[0]
        if not self.same_site():
            self.json_reply(403, {"error": "Open the dashboard on its local address."})
        elif path in STATIC:
            file, content_type = STATIC[path]
            self.reply(200, (ASSETS / file).read_bytes(), content_type)
        elif self.path == "/favicon.ico":
            self.reply(204)
        elif self.path not in {"/api/session", "/api/status", "/api/diagnostics", "/api/network"}:
            self.reply(404)
        elif not self.authorize():
            self.json_reply(401, {"error": "Open the dashboard with your operator link."})
        elif self.path == "/api/session":
            self.reply(204)
        else:
            try:
                read = {
                    "/api/status": self.server.operator.snapshot,
                    "/api/diagnostics": self.server.operator.diagnostics,
                    "/api/network": self.server.operator.network,
                }[self.path]
                self.json_reply(200, read())
            except AdminError as error:
                self.json_reply(error.status, {"error": str(error)})

    def do_POST(self):
        service = self.path.removeprefix("/api/restart/")
        if not self.same_site() or self.headers.get_all("Origin") != [self.server.origin]:
            self.json_reply(403, {"error": "Restart requests must come from this dashboard."})
        elif self.path != f"/api/restart/{service}" or service not in SERVICES:
            self.reply(404)
        elif not self.authorize():
            self.json_reply(401, {"error": "Open the dashboard with your operator link."})
        else:
            try:
                self.server.operator.restart(service)
                self.reply(204)
            except AdminError as error:
                self.json_reply(error.status, {"error": str(error)})


def serve(port, token_file, compose):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        token = secrets.token_urlsafe(32)
        server.host = f"127.0.0.1:{port}"
        server.origin = f"http://{server.host}"
        server.authorization = f"Bearer {token}".encode()
        server.operator = Operator(compose)

        new_token = token_file.with_name(f".{token_file.name}.{os.getpid()}")
        with new_token.open("x") as stream:
            stream.write(token)
        new_token.replace(token_file)
        if sys.stdout.isatty():
            print(f"Open {server.origin}/#{token}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            token_file.unlink(missing_ok=True)


def browser_link(port, token_file):
    connection = HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        token = token_file.read_text()
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            connection.request("GET", "/api/session", headers={"Authorization": f"Bearer {token}"})
            if connection.getresponse().status == 204:
                return f"http://127.0.0.1:{port}/#{token}"
    except (OSError, HTTPException):
        pass
    finally:
        connection.close()
    return None


def open_dashboard(port, token_file, compose):
    link = browser_link(port, token_file)
    if not link:
        process = subprocess.Popen(
            [sys.executable, __file__, "--state-dir", str(token_file.parent), "--port", str(port), "--", *compose],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        deadline = time.monotonic() + 5
        while not link and time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Could not start node admin on 127.0.0.1:{port}.")
            time.sleep(0.1)
            link = browser_link(port, token_file)
    if not link:
        raise RuntimeError("The node dashboard did not answer.")
    if not webbrowser.open(link):
        raise RuntimeError("Could not open a browser. Run the admin command without --open for a link.")
    print(f"Opened node admin on 127.0.0.1:{port}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--open", action="store_true", help="Start in the background and open a browser")
    parser.add_argument("compose", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    compose = args.compose[1:] if args.compose[:1] == ["--"] else args.compose
    if compose[:2] != ["docker", "compose"] or not 1024 <= args.port <= 65535:
        parser.error("Expected a Docker Compose command and a port from 1024 to 65535.")
    os.umask(0o077)
    args.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_file = args.state_dir / f"session-{args.port}"
    try:
        if args.open:
            open_dashboard(args.port, token_file, compose)
        else:
            serve(args.port, token_file, compose)
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

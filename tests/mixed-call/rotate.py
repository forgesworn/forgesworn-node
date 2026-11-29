"""Rotate the certificate in this run's Compose project through the public CLI."""
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
from time import monotonic, sleep, time_ns

lab = Path(os.environ["CALL_LAB"]).resolve(strict=True)
cert = lab / "cert"
install = lab / "operator"
project = os.environ["CALL_LAB_ID"]
context = ssl.create_default_context(cafile=str(cert / "ca.crt"))
hosts = ("room.call.test", "turn.room.call.test")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=10).strip()


def leaf(host):
    with socket.create_connection(("127.0.0.1", 19443), timeout=3) as stream:
        with context.wrap_socket(stream, server_hostname=host) as tls:
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()


def fingerprint(path):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text())).hexdigest()


def readers():
    result = {}
    for name, service in (("fsn-call-home", "spry"), ("fsn-call-gateway", "gateway")):
        state = json.loads(docker("inspect", name))[0]
        labels = state["Config"]["Labels"]
        if (labels.get("fsn-call"), labels.get("com.docker.compose.project"),
            labels.get("com.docker.compose.service")) != (project, project, service):
            raise RuntimeError("Certificate reader is outside the current fixture")
        result[service] = state["State"]["StartedAt"]
    return result


def allocations():
    rows = (line.split() for line in docker("exec", "fsn-call-home", "cat", "/proc/net/udp").splitlines()[1:])
    return {row[9] for row in rows if 49160 <= int(row[1].split(":")[1], 16) <= 49287}


def now_ms():
    return time_ns() // 1_000_000


def rotate():
    initial = fingerprint(cert / "room.crt")
    renewal = fingerprint(cert / "renewed.crt")
    starts = readers()
    if initial == renewal or any(leaf(host) != initial for host in hosts):
        raise RuntimeError("Initial HTTPS and TURN leaf evidence failed")
    previous = allocations()
    if not previous or "0" in previous:
        raise RuntimeError("No identifiable active TURN allocation sockets")
    requested = now_ms()
    subprocess.run([install / "bin/forgesworn-node", "install-tls", cert / "renewed-chain.pem", cert / "room.key"],
                   cwd=install, check=True, timeout=100, stdout=subprocess.DEVNULL,
                   env={**os.environ, "COMPOSE_PROJECT_NAME": project, "SSL_CERT_FILE": str(cert / "ca.crt")})
    installed = now_ms()
    changed = readers()
    if any(starts[name] == changed[name] for name in starts):
        raise RuntimeError("Both managed certificate readers must restart")
    deadline = monotonic() + 30
    while monotonic() < deadline:
        try:
            if all(leaf(host) == renewal for host in hosts):
                break
        except OSError:
            pass
        sleep(0.2)
    else:
        raise RuntimeError("Replacement leaf unavailable on HTTPS or TURN/TLS")
    if previous & allocations():
        raise RuntimeError("Original relay allocation sockets survived restart")
    print(json.dumps({"requestedAt": requested, "installedAt": installed, "servingAt": now_ms(),
                      "originalLeafSha256": initial, "newHttpsAndTurnLeafSha256": renewal,
                      "originalAllocationSocketsClosed": len(previous), "restartedServices": sorted(starts)}))


if __name__ == "__main__":
    rotate()

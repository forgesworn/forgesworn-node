"""Rotate the certificate in this run's Compose project through the public CLI."""
import argparse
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
port = int(subprocess.check_output(["docker", "port", "fsn-call-front", "443/tcp"], text=True, timeout=5)
           .strip().rsplit(":", 1)[1])
context = ssl.create_default_context(cafile=str(cert / "ca.crt"))
hosts = ("room.call.test", "turn.room.call.test")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=10).strip()


def leaf(host):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as stream:
        with context.wrap_socket(stream, server_hostname=host) as tls:
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()


def fingerprint(path):
    leaf, end, _ = path.read_text().partition("-----END CERTIFICATE-----")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf + end)).hexdigest()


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


def rotate(guarded=False, expect_deferred=False):
    initial = fingerprint(cert / "room.crt")
    renewal = fingerprint(cert / "renewed.crt")
    starts = readers()
    if initial == renewal or any(leaf(host) != initial for host in hosts):
        raise RuntimeError("Initial HTTPS and TURN leaf evidence failed")
    previous = allocations()
    expect_allocations = not guarded or expect_deferred
    if "0" in previous or bool(previous) != expect_allocations:
        raise RuntimeError("Unexpected active TURN allocation sockets")
    requested = now_ms()
    guard = ["--if-idle"] if guarded or expect_deferred else []
    result = subprocess.run(
        [install / "bin/forgesworn-node", "install-tls", *guard, cert / "renewed-chain.pem", cert / "room.key"],
        cwd=install, timeout=100, capture_output=True, text=True,
        env={**os.environ, "COMPOSE_PROJECT_NAME": project, "SSL_CERT_FILE": str(cert / "ca.crt")})
    if expect_deferred:
        if result.returncode != 75 or "active TURN allocation" not in result.stderr:
            raise RuntimeError("Expected the live TURN allocations to defer installation: " + result.stderr.strip())
        if readers() != starts or any(leaf(host) != initial for host in hosts):
            raise RuntimeError("Deferred renewal changed the serving certificate or restarted a reader")
        tls = install / "state/tls"
        if ((tls / ".link-install.json").exists() or
                any(fingerprint(tls / name) != initial for name in ("fullchain.pem", "turn-fullchain.pem"))):
            raise RuntimeError("Deferred renewal staged or published files")
        print(json.dumps({"stage": "renewal-deferred", "allocations": len(previous), "certificateUnchanged": True}))
        return
    if result.returncode:
        raise RuntimeError("Certificate installation failed: " + result.stderr.strip())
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
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expect-deferred", action="store_true")
    mode.add_argument("--if-idle", action="store_true")
    args = parser.parse_args()
    rotate(guarded=args.if_idle or args.expect_deferred, expect_deferred=args.expect_deferred)

"""Install the DNS-validated TLS pair for the Link home profile."""
import argparse
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile

from compose_profile import compose_command
from operation_lock import LINK_TLS_JOURNAL, node_operation
from setup import ROOT, hostname, read_env


PAIRS = {"spry": ("turn-fullchain.pem", "turn-privkey.pem"),
         "gateway": ("fullchain.pem", "privkey.pem")}


class RenewalDeferred(RuntimeError):
    """The operator can retry when relay activity permits a restart."""


def running_readers(compose, required, guarded, env, lock):
    try:
        listing = subprocess.check_output((*compose, "ps", "--all", "--format", "{{.Service}} {{.State}}"),
                                          text=True, timeout=8 if guarded else None, cwd=ROOT, env=env,
                                          pass_fds=(lock,))
    except (OSError, subprocess.SubprocessError):
        if guarded:
            raise RenewalDeferred("Service status unavailable. Retry when Docker is ready.") from None
        raise
    running = set()
    for line in listing.splitlines():
        service, _, state = line.partition(" ")
        if service in required:
            if state == "running":
                running.add(service)
            elif guarded and state not in {"exited", "created"}:
                raise RenewalDeferred(f"{service} state is {state or 'unknown'}. Retry when it is running or stopped.")
    return running


def require_idle_relay(compose, env, lock):
    # Read the running bundle's aggregate counters through its own loopback.
    probe = """
import { readFile } from 'node:fs/promises'
const { spryPort } = JSON.parse(await readFile('/data/managed/node.json', 'utf8'))
const response = await fetch(`http://127.0.0.1:${spryPort}/v1/status`, {
  redirect: 'error', signal: AbortSignal.timeout(2500),
})
if (!response.ok) throw new Error('Spry status unavailable')
const { ready, allocations } = await response.json()
console.log(JSON.stringify({ ready, allocations }))
"""
    try:
        result = subprocess.run((*compose, "exec", "-T", "spry", "/opt/kithmoot-node/runtime/bin/node",
                                 "--input-type=module", "-"), input=probe, text=True, capture_output=True,
                                check=True, timeout=8, cwd=ROOT, env=env, pass_fds=(lock,))
        status = json.loads(result.stdout)
        if (not isinstance(status, dict) or status.get("ready") is not True or
                type(status.get("allocations")) is not int or status["allocations"] < 0):
            raise ValueError("Unusable relay activity")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RenewalDeferred("Relay activity unavailable. Retry when Spry is ready.") from None
    allocations = status["allocations"]
    if allocations:
        noun = "allocation" if allocations == 1 else "allocations"
        raise RenewalDeferred(f"Spry reports {allocations} active TURN {noun}. Retry between calls.")
    print("Spry reports zero active TURN allocations.")


def check_spry_key(chain):
    # Spry's rustls ring provider accepts a smaller set of keys than OpenSSL.
    certificate = subprocess.run(("openssl", "x509", "-noout", "-text"), input=chain,
                                 check=True, capture_output=True).stdout
    key_info = certificate.split(b"Subject Public Key Info:", 1)[-1].split(b"X509v3 extensions:", 1)[0]
    algorithm = re.search(rb"(?m)^\s*Public Key Algorithm: (\S+)", key_info)
    if algorithm and algorithm[1] == b"ED25519":
        return
    if algorithm and algorithm[1] == b"rsaEncryption":
        bits = re.search(rb"(?m)^\s*(?:RSA )?Public-Key: \((\d+) bit\)", key_info)
        if bits and 2048 <= int(bits[1]) <= 8192:
            return
    if algorithm and algorithm[1] == b"id-ecPublicKey":
        curve = re.search(rb"(?m)^\s*ASN1 OID: (\S+)", key_info)
        if curve and curve[1] in {b"prime256v1", b"secp384r1"}:
            return
    raise RuntimeError("Spry requires an RSA key of 2048–8192 bits, ECDSA P-256 or P-384, or Ed25519")


def check_pair(chain, key, host):
    check_spry_key(chain)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # Use anonymous temporary files so even a killed validation leaves no key copy.
    with tempfile.TemporaryFile() as cert_file, tempfile.TemporaryFile() as key_file:
        cert_file.write(chain)
        key_file.write(key)
        cert_file.seek(0)
        key_file.seek(0)
        server_context.load_cert_chain(f"/dev/fd/{cert_file.fileno()}",
                                       f"/dev/fd/{key_file.fileno()}", password=lambda: "")
    client_context = ssl.create_default_context()
    client_context.hostname_checks_common_name = False
    for name in (host, "turn." + host):
        client_input, client_output = ssl.MemoryBIO(), ssl.MemoryBIO()
        server_input, server_output = ssl.MemoryBIO(), ssl.MemoryBIO()
        client = client_context.wrap_bio(client_input, client_output, server_hostname=name)
        server = server_context.wrap_bio(server_input, server_output, server_side=True)
        client_ready = server_ready = False
        for _ in range(8):
            try:
                client.do_handshake()
                client_ready = True
            except ssl.SSLWantReadError:
                pass
            server_input.write(client_output.read())
            try:
                server.do_handshake()
                server_ready = True
            except ssl.SSLWantReadError:
                pass
            client_input.write(server_output.read())
            if client_ready and server_ready:
                break
        else:
            raise RuntimeError(f"TLS validation did not complete for {name}")


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(path, contents, mode):
    temporary = temporary_path(path)
    temporary.unlink(missing_ok=True)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(contents)
            if os.geteuid() == 0:
                # The timer can read root-only DNS client files. Keep its
                # journal and copies accessible to the installation owner.
                owner = path.parent.stat()
                os.fchown(output.fileno(), owner.st_uid, owner.st_gid)
            os.fchmod(output.fileno(), mode)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def temporary_path(path):
    return path.with_name(f".link-install-{path.name}.tmp")


def same_file(path, payload):
    try:
        return path.read_bytes() == payload
    except FileNotFoundError:
        return False


def install(args, lock):
    values = read_env()
    tls = ROOT / "state" / "tls"
    journal = ROOT / LINK_TLS_JOURNAL
    pending = json.loads(journal.read_text()) if journal.exists() else None
    if journal.exists() and (not isinstance(pending, dict) or
                             not isinstance(pending.get("host"), str) or
                             not isinstance(pending.get("services"), list) or
                             any(not isinstance(service, str) or service not in PAIRS
                                 for service in pending["services"])):
        raise RuntimeError("Invalid Link Home TLS install journal")
    configured = values.get("ROOM_LINK_HOME") == "true"
    manifest = values.get("ROOM_BUNDLE_SHA256")
    if (values.get("SHARED_PROXY") == "true" or values.get("SPRY_LOCAL_TEST") == "true" or
            (tls / ".restart-pending").exists() or (ROOT / "state/letsencrypt/live").is_dir()):
        raise RuntimeError("This installation uses another certificate workflow")
    if configured:
        if not manifest:
            raise RuntimeError("Link Home requires a configured managed-room bundle")
        host = hostname(values.get("PUBLIC_HOST", ""))
        if args.public_host and hostname(args.public_host) != host:
            raise RuntimeError("Use the installed Link Home hostname in .env")
    else:
        if manifest or (ROOT / "state/wokd.toml").exists() or (ROOT / "state/spry-turn-secret").exists():
            raise RuntimeError("Only a Link Home installation can use install-tls")
        if not args.public_host:
            raise RuntimeError("Supply --public-host before first Link Home setup")
        host = hostname(args.public_host)
    if pending is not None and pending["host"] != host:
        raise RuntimeError("Finish the interrupted install-tls run for its original hostname")

    chain, key = args.chain.read_bytes(), args.key.read_bytes()
    check_pair(chain, key, host)
    try:
        mode = tls.lstat().st_mode
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISDIR(mode) or mode & 0o077:
            raise RuntimeError("state/tls must be a private directory with mode 0700")
    updates = {
        service: [(tls / name, contents) for name, contents in zip(names, (chain, key))
                  if not same_file(tls / name, contents)]
        for service, names in PAIRS.items()
    }
    if not any(updates.values()) and pending is None:
        print("Link Home certificates already match.")
        return
    if not configured and pending is None and any(path.exists() for files in updates.values() for path, _ in files):
        raise RuntimeError("Only a Link Home installation can replace the existing certificates")

    services = set(pending["services"]) if pending is not None else set()
    compose = compose_command(ROOT, values)
    env = {**os.environ, "ROOM_BUNDLE_SHA256": manifest or ""}
    changed = {service for service, files in updates.items() if files}
    if configured and (changed or (args.if_idle and services)):
        services.update(running_readers(compose, changed | services, args.if_idle, env, lock))
    if args.if_idle and services:
        require_idle_relay(compose, env, lock)
    tls.mkdir(mode=0o700, parents=True, exist_ok=True)
    sync_directory(tls.parent)
    sync_directory(ROOT)

    def save_journal():
        state = json.dumps({"host": host, "services": sorted(services)}).encode()
        write_file(journal, state, 0o600)

    # Hold the journal until both pairs are complete and all required readers have restarted.
    save_journal()
    for files in updates.values():
        for destination, payload in files:
            write_file(destination, payload, 0o644)
    for service in PAIRS:
        if service in services:
            subprocess.run((*compose, "restart", "--no-deps", service),
                           cwd=ROOT, env=env, check=True, pass_fds=(lock,))
            services.remove(service)
            save_journal()
    for names in PAIRS.values():
        for name in names:
            temporary_path(tls / name).unlink(missing_ok=True)
    journal.unlink()
    sync_directory(tls)
    print("Link Home certificates installed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-host")
    parser.add_argument("--if-idle", action="store_true",
                        help="defer a restart when TURN allocations are active or their count is unavailable (exit 75)")
    parser.add_argument("chain", type=Path)
    parser.add_argument("key", type=Path)
    args = parser.parse_args()
    try:
        # Parent directories created by Path.mkdir also stay private.
        os.umask(0o077)
        with node_operation(ROOT, allow_incomplete_tls=True) as lock:
            install(args, lock)
    except RenewalDeferred as error:
        print(f"Link Home TLS deferred: {error}", file=sys.stderr)
        sys.exit(75)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Link Home TLS: {error}")


if __name__ == "__main__":
    main()

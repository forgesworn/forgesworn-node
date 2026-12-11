#!/usr/bin/env python3
import argparse
import base64
from contextlib import closing
from functools import partial
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import urllib.parse
import urllib.request

from compose_profile import check_git_service, compose_command, read_env as read_node_env
from operation_lock import node_operation

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
COMMAND = ROOT / "bin" / "forgesworn-node"
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
LINK_HOME_RELAY_PORT_FIRST = 49160
LINK_HOME_RELAY_PORT_COUNT = 128
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def bech32_decode(value):
    if value.lower() != value and value.upper() != value:
        raise ValueError("mixed-case npub")
    value = value.lower()
    separator = value.rfind("1")
    if separator < 1 or separator + 7 > len(value):
        raise ValueError("invalid npub")
    hrp, encoded = value[:separator], value[separator + 1:]
    if any(character not in BECH32 for character in encoded):
        raise ValueError("invalid npub")
    values = [BECH32.index(character) for character in encoded]
    expanded = [ord(character) >> 5 for character in hrp] + [0] + [ord(character) & 31 for character in hrp]
    polymod = 1
    for item in expanded + values:
        top = polymod >> 25
        polymod = (polymod & 0x1ffffff) << 5 ^ item
        for index, generator in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            if top >> index & 1:
                polymod ^= generator
    if polymod != 1:
        raise ValueError("invalid npub checksum")
    payload = values[:-6]
    accumulator, bits, output = 0, 0, bytearray()
    for item in payload:
        accumulator = accumulator << 5 | item
        bits += 5
        while bits >= 8:
            bits -= 8
            output.append((accumulator >> bits) & 255)
    if hrp != "npub" or len(output) != 32:
        raise ValueError("expected an npub public key")
    return output.hex()


def bech32_encode(hrp, payload):
    accumulator, bits, values = 0, 0, []
    for byte in payload:
        accumulator = accumulator << 8 | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            values.append((accumulator >> bits) & 31)
    if bits:
        values.append((accumulator << (5 - bits)) & 31)
    expanded = [ord(character) >> 5 for character in hrp] + [0] + [ord(character) & 31 for character in hrp]
    polymod = 1
    for item in expanded + values + [0] * 6:
        top = polymod >> 25
        polymod = (polymod & 0x1ffffff) << 5 ^ item
        for index, generator in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            if top >> index & 1:
                polymod ^= generator
    checksum = [(polymod ^ 1) >> 5 * (5 - index) & 31 for index in range(6)]
    return hrp + "1" + "".join(BECH32[value] for value in values + checksum)


def owner_keys(value):
    keys = []
    for item in value.split(","):
        item = item.strip()
        if item.startswith("npub1"):
            item = bech32_decode(item)
        if not re.fullmatch(r"[0-9a-fA-F]{64}", item):
            raise ValueError("owner keys must be npubs or 64-character hex public keys")
        keys.append(item.lower())
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("owner keys must be distinct")
    return ",".join(keys)


def git_members(owner, collaborators):
    """Return (hex keys, npubs) for the private git service's members."""
    keys = owner.split(",")
    for item in collaborators:
        keys.extend(owner_keys(item).split(","))
    if len(set(keys)) != len(keys):
        raise ValueError("git members must be distinct")
    npubs = [bech32_encode("npub", bytes.fromhex(key)) for key in keys]
    return keys, npubs


def preflight_git(values):
    # Render the proposed profile before replacing .env or starting any service.
    command = compose_command(ROOT, values)
    command[command.index("--env-file") + 1] = ".env.example"
    rendered = subprocess.run([*command, "config", "--format", "json"], cwd=ROOT, timeout=30,
                              env={**values, **os.environ}, check=True, capture_output=True)
    service = json.loads(rendered.stdout)["services"].get("git", {})
    check_git_service(values, service)
    image = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", service["image"]],
                           capture_output=True, timeout=15)
    if image.returncode:
        raise RuntimeError("Install the local ngit-grasp image first. See docs/git-hosting.md.")


def control_relays(value):
    if value.strip().startswith("["):
        values = json.loads(value)
        if not isinstance(values, list):
            raise ValueError("control relays must be a list")
    else:
        values = value.split(",")
    relays = []
    for item in values:
        if not isinstance(item, str):
            raise ValueError("relay addresses must be strings")
        item = item.strip()
        if not item.startswith("wss://") or any(character.isspace() for character in item):
            raise ValueError("control relays must use wss://")
        if not re.fullmatch(r"wss://[^\s/?#]+(?:/[^\s?#]*)?(?:\?[^\s#]*)?", item):
            raise ValueError("invalid control relay")
        if "@" in item.split("/", 2)[2]:
            raise ValueError("relay credentials belong in the signer, not the URL")
        relays.append(item)
    if not 1 <= len(relays) <= 4 or len(set(relays)) != len(relays):
        raise ValueError("choose one to four distinct control relays")
    return json.dumps(relays, separators=(",", ":"))


def hostname(value):
    value = value.strip().rstrip(".")
    encoded = value.encode("idna").decode()
    if len(encoded) > 253 or "." not in encoded or not re.fullmatch(r"[a-zA-Z0-9.-]+", encoded):
        raise ValueError("use a DNS hostname such as relay.example.org")
    if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-") for label in encoded.split(".")):
        raise ValueError("invalid DNS hostname")
    return encoded.lower()


def public_ip(value, local_test):
    address = ipaddress.IPv4Address(value.strip())
    if not local_test and not address.is_global:
        raise ValueError("PUBLIC_IP must be a globally reachable IPv4 address")
    return str(address)


def public_ipv6(value, local_test):
    address = ipaddress.IPv6Address(value.strip())
    if (address.scope_id or address.ipv4_mapped or address.is_multicast
            or address.is_unspecified or address.is_link_local
            or (not local_test and not address.is_global)):
        raise ValueError("PUBLIC_IPV6 must be an unscoped, globally reachable IPv6 address")
    return str(address)


def email(value):
    value = value.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise ValueError("use an email address for certificate expiry notices")
    return value


def read_env():
    return read_node_env(ENV)


def write_env(values):
    lines = (ROOT / ".env.example").read_text().splitlines()
    result, used = [], set()
    for line in lines:
        if line and not line.startswith("#") and "=" in line:
            key = line.split("=", 1)[0]
            if key in values:
                line = f"{key}={values[key]}"
                used.add(key)
        result.append(line)
    for key, value in values.items():
        if key not in used:
            result.append(f"{key}={value}")
    temporary = ENV.with_suffix(".tmp")
    temporary.write_text("\n".join(result) + "\n")
    os.chmod(temporary, 0o600)
    temporary.replace(ENV)


def configure_proxy(values, shared):
    values.update(
        SHARED_PROXY="true" if shared else "false",
        NGINX_CONFIG="nginx.shared.conf" if shared else "nginx.conf",
        HTTP_TEMPLATE="http.shared.conf.template" if shared else "http.conf.template",
        SPRY_TLS_ADVERTISE_DIRECT="false" if shared else "true",
    )
    if shared:
        for key, dedicated, alternative in (
            ("SPRY_TURN_PORT", "3478", "3479"),
            ("SPRY_TLS_PORT", "5349", "5350"),
            ("SPRY_RELAY_PORTS", "49160:49191", "49500:49531"),
            ("WILDBLOOM_BIND", "127.0.0.1:3742", "127.0.0.1:3743"),
        ):
            if values.get(key, dedicated) == dedicated:
                values[key] = alternative


def ask(label, current=""):
    suffix = f" [{current}]" if current else ""
    answer = input(f"{label}{suffix}: ").strip()
    return answer or current


def detect_ip():
    answer = input("Detect this host's public IPv4 with api.ipify.org? [Y/n]: ").strip().lower()
    if answer not in ("", "y", "yes"):
        return ""
    with urllib.request.urlopen("https://api.ipify.org", timeout=8) as response:
        return response.read(64).decode().strip()


def run(command):
    subprocess.run([str(COMMAND), command], cwd=ROOT, check=True)


def build_room_image(bundle, manifest_digest):
    subprocess.run([
        "docker", "buildx", "build", "--load", "--network=none",
        "--build-context", f"room-bundle={bundle}",
        "--build-arg", f"ROOM_BUNDLE_SHA256={manifest_digest}",
        "--tag", f"forgesworn-managed-rooms:{manifest_digest}", str(ROOT / "rooms"),
    ], cwd=ROOT, check=True)


def preflight():
    if platform.system() != "Linux":
        raise RuntimeError("this deployment profile needs Linux with host networking; use a Linux host or VPS")
    for tool in ("docker", "openssl"):
        if not shutil.which(tool):
            raise RuntimeError(f"install {tool} before running setup")
    subprocess.run(["docker", "compose", "version"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True)


def check_dns(host, address):
    for name in (host, "turn." + host):
        addresses = {item[4][0] for item in socket.getaddrinfo(name, 443, socket.AF_INET)}
        if address not in addresses:
            raise RuntimeError(f"{name} resolves to {sorted(addresses) or 'no IPv4 address'}, not {address}")


def check_ipv6_dns(host, address):
    try:
        addresses = {str(ipaddress.IPv6Address(item[4][0]))
                     for item in socket.getaddrinfo(host, 443, socket.AF_INET6)}
    except socket.gaierror as error:
        raise RuntimeError(f"Could not resolve an IPv6 address for {host}: {error}") from error
    if address not in addresses:
        raise RuntimeError(f"The AAAA record for {host} must include {address}; found {sorted(addresses)}")


def check_link_home(address):
    if not shutil.which("ip"):
        raise RuntimeError("install iproute2 before setting up the Link home gateway")
    interfaces = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "dev", "lo"], text=True)
    if f"{address}/32" not in interfaces.split():
        raise RuntimeError("assign the edge's IPv4 address as a /32 on the home node's loopback interface")
    tls = ROOT / "state" / "tls"
    if any(not (tls / name).is_file() for name in ("fullchain.pem", "privkey.pem")):
        raise RuntimeError("install the DNS-validated room and TURN certificate in state/tls first")
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(tls / "fullchain.pem", tls / "privkey.pem")


def check_upgrade(response, path, nonce):
    expected = base64.b64encode(hashlib.sha1((nonce + WEBSOCKET_GUID).encode()).digest()).decode()
    tokens = {token.strip().lower() for token in response.getheader("Connection", "").split(",")}
    if (response.version != 11 or "upgrade" not in tokens
            or response.getheader("Upgrade", "").strip().lower() != "websocket"
            or response.getheader("Sec-WebSocket-Accept", "").strip() != expected
            or response.getheader("Sec-WebSocket-Protocol") is not None
            or response.getheader("Sec-WebSocket-Extensions") is not None):
        raise RuntimeError(f"{path} returned an invalid WebSocket handshake")


def request(host, port, path, ca_file, method="GET", body=None, headers=None,
            connect_host=None, expected_json=None, websocket=False):
    context = ssl.create_default_context(cafile=os.fspath(ca_file) if ca_file is not None else None)
    # A Fray gateway can try up to four fallback hosts before upgrading.
    timeout = 35 if websocket and path in ("/fray/relay", "/winter-grid/relay") else 10
    connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    headers = {"Content-Type": "application/json"} if body is not None else (headers or {})
    if websocket:
        nonce = base64.b64encode(os.urandom(16)).decode()
        headers = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
                   "Sec-WebSocket-Key": nonce}
    try:
        if connect_host:
            with socket.create_connection((connect_host, port), timeout=timeout) as raw:
                connection.sock = context.wrap_socket(raw, server_hostname=host)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        if websocket and response.status == 101:
            check_upgrade(response, path, nonce)
        if expected_json is not None:
            data = response.read(8193)
            if len(data) > 8192:
                raise RuntimeError(f"{path} returned oversized JSON")
            try:
                value = json.loads(data)
            except ValueError:
                raise RuntimeError(f"{path} did not return the expected JSON") from None
            if response.status != 200 or not isinstance(value, dict) or any(
                value.get(key) != expected for key, expected in expected_json.items()
            ):
                raise RuntimeError(f"{path} did not return the expected room profile or readiness")
            return value
        return response.status
    finally:
        connection.close()


def verify_turn_tls(host, ca_file, connect_host=None):
    header = struct.Struct("!HHI12s")
    cookie = 0x2112A442
    transaction = os.urandom(12)
    context = ssl.create_default_context(cafile=os.fspath(ca_file) if ca_file is not None else None)
    with socket.create_connection((connect_host or host, 443), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            tls.sendall(header.pack(0x0001, 0, cookie, transaction))
            with tls.makefile("rb") as reply:
                data = reply.read(header.size)
                if len(data) == header.size:
                    kind, length, magic, reply_transaction = header.unpack(data)
                    if (
                        kind == 0x0101
                        and magic == cookie
                        and reply_transaction == transaction
                        and length > 0
                        and length % 4 == 0
                        and len(reply.read(length)) == length
                    ):
                        return
    raise RuntimeError(f"{host}:443 did not return a matching STUN Binding response over TLS")


def warn_link_home_relay_capacity(host, values):
    # Compose seeds this file at initialisation. The current .env can differ
    # from the persisted range that the managed bundle starts with.
    try:
        stored = subprocess.check_output((
            *compose_command(ROOT, values),
            "exec", "-T", "spry", "cat", "/data/managed/node.json",
        ), cwd=ROOT, env={**os.environ, "ROOM_BUNDLE_SHA256": values["ROOM_BUNDLE_SHA256"]},
            text=True, stderr=subprocess.DEVNULL, timeout=5)
        configuration = json.loads(stored)
    except (OSError, subprocess.SubprocessError, ValueError):
        return
    if not isinstance(configuration, dict) or configuration.get("host") != host:
        return
    first = configuration.get("relayPortFirst")
    count = configuration.get("relayPortCount")
    if (type(first) is int and type(count) is int and 1 <= count < LINK_HOME_RELAY_PORT_COUNT
            and 1024 <= first <= 65536 - count):
        print(f"Warning: the saved Link home configuration has {count} Spry relay ports ({first}:{first + count - 1}). "
              f"The tested two-room profile uses {LINK_HOME_RELAY_PORT_COUNT} ports. "
              "Preview that range with ./bin/forgesworn-node capacity --ports 49160:49287. "
              "Apply changes between calls. See docs/link-home.md#resize-the-spry-relay-range.",
              file=sys.stderr)


def verify_fray_relay(public_request, host, path="/fray/relay"):
    status = public_request(path, websocket=True)
    if status != 101:
        raise RuntimeError(f"wss://{host}{path} returned HTTP {status}, expected a WebSocket upgrade")
    print(f"Verified Fray relay WebSocket upgrade at wss://{host}{path}.")


def fray_roundtrip(host, ca_file, address):
    command = ["node", str(ROOT / "acceptance/fray.mjs"), "--url", f"wss://{host}/fray/relay"]
    if ca_file:
        command.extend(["--ca-file", str(ca_file)])
    if address:
        command.extend(["--connect-ip", address])
    try:
        subprocess.run(command, check=True, timeout=45)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Fray round trip failed. Check the relay and install the test dependencies "
                           "with Node 24 and npm ci --prefix acceptance.") from error


def verify_public_https(values, public_request, managed, expected_service_key):
    host = values["PUBLIC_HOST"]
    link_home = values.get("ROOM_LINK_HOME") == "true"
    service_key = None
    for path in ("/", "/v1/status", "/v1/public/credentials", "/v1/owner/stats"):
        if public_request(path) != 404:
            raise RuntimeError(f"public gateway did not hide {path}")
    if link_home:
        for path in ("/healthz", "/upload", "/mirror", "/list/" + "0" * 64):
            if public_request(path) != 404:
                raise RuntimeError(f"Link edge exposed the private Wildbloom path {path}")
    elif public_request("/healthz") != 200:
        raise RuntimeError("Wildbloom health is unavailable")
    if public_request("/" + "0" * 64) != 404:
        raise RuntimeError("an unknown blob was not refused")
    if managed:
        profile = public_request("/node/v1/info", expected_json={
            "profile": "kithmoot-node/1", "origin": f"https://{host}",
            "relay": f"wss://{host}/events", "calls": "relay-only", "files": "off",
        })
        service_key = profile.get("serviceKey")
        if not isinstance(service_key, str) or not re.fullmatch(r"[0-9a-f]{64}", service_key):
            raise RuntimeError("/node/v1/info did not return a valid serviceKey")
        if expected_service_key and service_key != expected_service_key:
            raise RuntimeError("The managed serviceKey does not match the expected node identity")
        if link_home:
            if public_request("/node/v1/status") != 403:
                raise RuntimeError("Link edge exposed unsigned room status")
        else:
            public_request("/node/v1/status", expected_json={"ready": True})
        if public_request("/node/v1/claim", method="POST", body="{}") != 401:
            raise RuntimeError("unsigned room pairing was not refused")
        if public_request("/v1/pairings/claim", method="POST", body="{}") != 404:
            raise RuntimeError("legacy pairing is publicly reachable in managed rooms")
        if public_request("/events", websocket=True) != 101:
            raise RuntimeError("managed Wok WebSocket is unavailable")
    else:
        if public_request("/v1/pairings/claim", method="POST", body="{}") != 401:
            raise RuntimeError("unsigned pairing was not refused")
        if public_request("/v1/pairings", method="POST", body="{}") != 404:
            raise RuntimeError("owner pairing creation is publicly reachable")
        if public_request("/events", headers={"Accept": "application/nostr+json"}) != 200:
            raise RuntimeError("authenticated Wok relay information is unavailable")
    if (values.get("FRAY_RELAY") or values.get("WINTER_GRID_RELAY")) == "true":
        verify_fray_relay(public_request, host)
    return service_key


NIP11_HEADERS = {"Accept": "application/nostr+json"}
REPOSITORY_TRACES = re.compile(r"npub1[02-9ac-hj-np-z]{50,}\s*/\s*[A-Za-z0-9._-]+|\.git\b|nostr://", re.IGNORECASE)


def git_connection(origin, ca_file, connect_ip):
    url = urllib.parse.urlsplit(origin)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
        raise ValueError("Use a Git origin with a hostname and optional port")
    if url.scheme == "http":
        if url.hostname not in ("127.0.0.1", "::1") or connect_ip:
            raise ValueError("Plain HTTP is only supported for a loopback Git origin")
        return http.client.HTTPConnection(url.hostname, url.port or 80, timeout=10)
    context = ssl.create_default_context(cafile=ca_file)
    connection = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=10, context=context)
    if connect_ip:
        with socket.create_connection((connect_ip, connection.port), timeout=10) as raw:
            connection.sock = context.wrap_socket(raw, server_hostname=url.hostname)
    return connection


def git_fetch(connect, path, headers=None):
    with closing(connect()) as connection:
        connection.request("GET", path, headers=headers or {})
        with connection.getresponse() as response:
            body = response.read(65537)
            if len(body) > 65536:
                raise RuntimeError("Git verification response exceeded 64 KiB")
            return response.status, body


def check_git_subscription(connect):
    """Expect the private relay to request authentication for our subscription."""
    with closing(connect()) as connection:
        nonce = base64.b64encode(os.urandom(16)).decode()
        connection.request("GET", "/", headers={"Upgrade": "websocket", "Connection": "Upgrade",
                                                "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": nonce})
        with connection.getresponse() as response:
            if response.status != 101:
                raise RuntimeError("G1: the Git relay did not upgrade to a WebSocket")
            check_upgrade(response, "Git relay", nonce)
            payload = b'["REQ","probe",{"kinds":[30617],"limit":1}]'
            mask = os.urandom(4)
            connection.send(bytes([0x81, 0x80 | len(payload)]) + mask +
                            bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload)))

            # The relay can send its initial challenge in the same read as the
            # handshake. Keep using the HTTP parser's buffered stream.
            def read(size):
                data = response.fp.read(size)
                if len(data) != size:
                    raise RuntimeError("G1: the Git relay closed before answering")
                return data

            for _ in range(4):
                opcode, size = read(2)
                if opcode != 0x81 or size >= 127:
                    raise RuntimeError("G1: expected a short Git relay text frame")
                if size == 126:
                    size = int.from_bytes(read(2), "big")
                if size > 4096:
                    raise RuntimeError("G1: oversized Git relay reply")
                answer = json.loads(read(size))
                if isinstance(answer, list) and answer[:1] == ["AUTH"]:
                    continue
                if (isinstance(answer, list) and len(answer) == 3 and answer[:2] == ["CLOSED", "probe"]
                        and isinstance(answer[2], str) and answer[2].startswith("auth-required:")):
                    return
                break
            raise RuntimeError("G1: expected the relay to require authentication")


def verify_git(values, origin=None, ca_file=None, connect_ip=None, repository_names=()):
    if not origin:
        if not values.get("GIT_HOST"):
            raise ValueError("Provide --git-host or configure GIT_HOST")
        origin = "https://" + hostname(values["GIT_HOST"])
    connect = partial(git_connection, origin, ca_file, connect_ip)
    check_git_subscription(connect)
    print("G1 ok: an unauthenticated REQ was refused with auth-required.")
    # Use a fixed public test identifier. The request needs no member identity.
    probe = bech32_encode("npub", bytes.fromhex("11" * 32))
    status, _ = git_fetch(connect, f"/{probe}/verify-probe.git/info/refs?service=git-upload-pack")
    if status != 401:
        raise RuntimeError(f"G1: info/refs returned HTTP {status}, expected 401")
    print("G1 ok: info/refs requires authentication.")

    status, body = git_fetch(connect, "/", headers=NIP11_HEADERS)
    try:
        document = json.loads(body)
    except ValueError:
        raise RuntimeError("G1: invalid NIP-11 response") from None
    grasps = document.get("supported_grasps") if isinstance(document, dict) else None
    if status != 200 or not isinstance(grasps, list) or "GRASP-08" not in grasps:
        raise RuntimeError("G1: the Git relay must advertise GRASP-08")
    print("G1 ok: NIP-11 lists GRASP-08.")
    if any(g in grasps for g in ("GRASP-05", "GRASP-06", "GRASP-03")) or document.get("blossom_servers"):
        raise RuntimeError("G3: NIP-11 advertises additional services")
    print("G3 ok: no GRASP-05, GRASP-06, GRASP-03 or Blossom server advertised.")

    status, landing = git_fetch(connect, "/", headers={"Accept": "text/html"})
    if status != 200 or not landing.strip():
        raise RuntimeError("G12: the Git landing page is unavailable")
    status, identities = git_fetch(connect, "/.well-known/nostr.json")
    if status == 200:
        try:
            names = json.loads(identities).get("names")
        except (ValueError, AttributeError):
            raise RuntimeError("G12: invalid NIP-05 response") from None
        if not isinstance(names, dict) or set(names) - {"_"}:
            raise RuntimeError("G12: expected a NIP-05 names map with at most the root identity")
    elif status != 404:
        raise RuntimeError(f"G12: NIP-05 returned HTTP {status}")
    for label, data in (("landing page", landing), ("NIP-11", body), ("NIP-05", identities)):
        text = data.decode(errors="replace")
        if REPOSITORY_TRACES.search(text) or any(name and name.lower() in text.lower() for name in repository_names):
            raise RuntimeError(f"G12: check the {label} for repository references")
    print("G12 ok: no matching repository references found.")
    print("G2 not tested remotely. Check the local loopback binding with doctor.")
    print("G5 not checked. Review announcements, peers and membership separately as described in docs/git-hosting.md.")


def verify(values, tls_dir=None, ca_file=None, connect_ip=None, connect_ipv6=None, relay_path=None,
           managed=False, expected_service_key=None, check_owner=True, roundtrip=False):
    host = values["PUBLIC_HOST"]
    link_home = values.get("ROOM_LINK_HOME") == "true"
    managed = managed or link_home or bool(expected_service_key or values.get("ROOM_BUNDLE_SHA256"))
    local_test = values.get("SPRY_LOCAL_TEST") == "true"
    turn_ca_file = ca_file
    if ca_file is None and (tls_dir is not None or local_test):
        tls_dir = tls_dir or ROOT / "state" / "tls"
        ca_file = tls_dir / "fullchain.pem"
        turn_ca_file = tls_dir / "turn-fullchain.pem"
    public_request = partial(request, host, 443, ca_file=ca_file)
    if relay_path:
        verify_fray_relay(partial(public_request, connect_host=connect_ipv6 or connect_ip), host, relay_path)
        if roundtrip:
            fray_roundtrip(host, ca_file, connect_ipv6 or connect_ip)
        if connect_ipv6 or connect_ip:
            print(f"Connected directly to {connect_ipv6 or connect_ip}.")
        return

    def check_https(address, expected):
        observed = verify_public_https(values, partial(public_request, connect_host=address), managed, expected)
        if observed:
            print(f"Managed serviceKey {observed} ({'matched' if expected else 'observed, unpinned'}).")
        return observed

    if connect_ipv6:
        check_https(connect_ipv6, expected_service_key)
        print(f"Verified public HTTPS directly at IPv6 {connect_ipv6}.")
        return
    address_v4 = connect_ip
    address_v6 = None
    if not connect_ip and values.get("PUBLIC_IPV6"):
        address_v6 = public_ipv6(values["PUBLIC_IPV6"], local_test or tls_dir is not None)
        address_v4 = values.get("PUBLIC_IP")
        if not local_test and tls_dir is None:
            check_ipv6_dns(host, address_v6)
            if address_v4:
                check_dns(host, address_v4)
    observed_key = check_https(address_v4, expected_service_key)
    if not managed and check_owner:
        admin_bind = values.get("ADMIN_BIND", "127.0.0.1")
        if request(host, 8443, "/", ca_file, connect_host=admin_bind) != 200:
            raise RuntimeError("private owner UI did not answer")
    verify_turn_tls("turn." + host, turn_ca_file, connect_host=address_v4)
    if link_home:
        print("Verified the Link edge's restricted room API, Wok WebSocket and trusted TURNS on 443.")
    elif managed:
        print("Verified managed room readiness, restricted public API, Wok WebSocket, Wildbloom health and trusted TURNS on 443.")
    else:
        owner = "private owner UI, " if check_owner else ""
        print(f"Verified public API restrictions, Wok relay information, Wildbloom health, {owner}and trusted TURNS on 443.")
    if connect_ip:
        print(f"Checked public HTTPS and TURNS directly at {connect_ip}. Run verify again after updating DNS.")
    elif address_v6:
        check_https(address_v6, observed_key)
        print(f"Verified public HTTPS directly at IPv6 {address_v6}.")


def main():
    parser = argparse.ArgumentParser(description="Guided standalone ForgeSworn node setup")
    parser.add_argument("command", nargs="?", choices=("setup", "verify"), default="setup")
    parser.add_argument("--public-host")
    parser.add_argument("--public-ip", help="IPv4 address to configure in setup or probe directly in verify")
    parser.add_argument("--public-ipv6", help="IPv6 address for public HTTPS and WebSockets")
    relay_flags = parser.add_mutually_exclusive_group()
    relay_flags.add_argument("--fray-relay", action="store_const", dest="relay_path", const="/fray/relay",
                             help="enable the Fray relay in setup or check just its WebSocket in verify")
    relay_flags.add_argument("--winter-grid", action="store_const", dest="relay_path", const="/winter-grid/relay",
                             help="enable the Fray relay or check the legacy Winter Grid WebSocket")
    parser.add_argument("--fray-roundtrip", action="store_true",
                        help="verify discovery and delivery using test events on --fray-relay --public-host HOST")
    parser.add_argument("--owner-key")
    parser.add_argument("--control-relays")
    parser.add_argument("--acme-email")
    parser.add_argument("--room-bundle", type=Path,
                        help="build the managed room service from a verified Linux KithMoot node bundle")
    parser.add_argument("--room-bundle-sha256", help="the expected SHA-256 of the bundle's release.json")
    parser.add_argument("--shared-proxy", action="store_true", help="use an existing Caddy HTTPS and SNI proxy")
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument("--link-home", action="store_true", help="use an operator-paired Link edge for managed rooms")
    profiles.add_argument("--managed", action="store_true", help="verify a direct managed-room node")
    parser.add_argument("--expected-service-key", type=str.lower, metavar="HEX",
                        help="verify a managed node against a saved 64-character hexadecimal serviceKey")
    parser.add_argument("--git", action="store_true",
                        help="enable the private git service (ngit-grasp, GRASP-08) in setup, or check it in verify")
    parser.add_argument("--git-host", help="DNS name members use for the git service")
    members = parser.add_mutually_exclusive_group()
    members.add_argument("--git-collaborator", action="append", default=[], metavar="NPUB_OR_HEX",
                         help="replace the collaborator list, repeating this option for each member")
    members.add_argument("--git-owners-only", action="store_true", help="clear all saved Git collaborators")
    parser.add_argument("--git-origin", help="verify this origin instead of https://GIT_HOST, for example http://127.0.0.1:7334")
    parser.add_argument("--git-repository-name", action="append", default=[],
                        help="a hosted repository name that must not appear on the public surface; repeatable")
    parser.add_argument("--ca-file", type=Path, help="use this CA bundle when verifying HTTPS and TURNS")
    parser.add_argument("--self-signed", action="store_true")
    parser.add_argument("--skip-dns-check", action="store_true")
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument("--non-interactive", action="store_true")
    args = parser.parse_args()
    editing_members = args.git_collaborator or args.git_owners_only
    if not args.git and (args.git_host or editing_members or args.git_origin or args.git_repository_name):
        parser.error("Git options require --git")
    if args.command == "setup" and (args.git_origin or args.git_repository_name):
        parser.error("--git-origin and --git-repository-name require verify --git")
    if args.command != "verify" and (args.managed or args.expected_service_key is not None or args.fray_roundtrip):
        parser.error("--managed, --expected-service-key and --fray-roundtrip require verify")
    current = read_env()
    if args.command == "verify" and args.git:
        if (args.managed or args.link_home or args.expected_service_key is not None or args.relay_path
                or args.fray_roundtrip or args.public_host or args.public_ipv6 or args.self_signed):
            parser.error("run verify --git separately from node or relay checks")
        if editing_members:
            parser.error("use setup --git to change members")
        if args.git_origin and args.git_host:
            parser.error("choose --git-host or --git-origin")
        try:
            if args.git_host:
                current["GIT_HOST"] = hostname(args.git_host)
            verify_git(current, origin=args.git_origin, ca_file=args.ca_file,
                       connect_ip=public_ip(args.public_ip, True) if args.public_ip else None,
                       repository_names=args.git_repository_name)
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
            parser.exit(1, f"Verification failed: {error}\n")
        return
    if args.command == "verify":
        if args.expected_service_key is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_service_key):
            parser.error("--expected-service-key requires a 64-character hexadecimal serviceKey")
        if args.relay_path and (args.managed or args.link_home or args.expected_service_key):
            parser.error("choose either relay-only or managed-room verification")
        if args.fray_roundtrip and (args.relay_path != "/fray/relay" or not args.public_host):
            parser.error("--fray-roundtrip requires --fray-relay and an explicit --public-host")
        try:
            local_host = current.get("PUBLIC_HOST")
            host = hostname(args.public_host) if args.public_host else local_host
            if not host:
                parser.error("provide --public-host or a configured .env for verification")
            try:
                connect_ip = public_ip(args.public_ip, True) if args.public_ip is not None else None
            except ValueError:
                parser.error("--public-ip requires an IPv4 address")
            if args.public_ip is not None and args.public_ipv6 is not None:
                parser.error("choose one direct address for verification")
            try:
                connect_ipv6 = public_ipv6(args.public_ipv6, True) if args.public_ipv6 is not None else None
            except ValueError:
                parser.error("--public-ipv6 requires an unscoped IPv6 address")
            if (not args.relay_path and not args.managed and not connect_ipv6
                    and host == local_host and current.get("ROOM_LINK_HOME") == "true"
                    and current.get("ROOM_BUNDLE_SHA256")):
                warn_link_home_relay_capacity(host, current)
            if host != local_host:
                current = {}
            current["PUBLIC_HOST"] = host
            if args.self_signed:
                current["SPRY_LOCAL_TEST"] = "true"
            if args.link_home:
                current["ROOM_LINK_HOME"] = "true"
            if args.managed:
                current.pop("ROOM_LINK_HOME", None)
            verify(current, ca_file=args.ca_file, connect_ip=connect_ip, connect_ipv6=connect_ipv6,
                   relay_path=args.relay_path, managed=args.managed, expected_service_key=args.expected_service_key,
                   check_owner=host == local_host and not connect_ip, roundtrip=args.fray_roundtrip)
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
            parser.exit(1, f"Verification failed: {error}\n")
        return
    try:
        preflight()
    except (RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Setup cannot continue: {error}\n")
    local_test = args.self_signed or current.get("SPRY_LOCAL_TEST") == "true"
    shared = args.shared_proxy or current.get("SHARED_PROXY") == "true"
    manifest_digest = args.room_bundle_sha256 or current.get("ROOM_BUNDLE_SHA256", "")
    managed = bool(manifest_digest)
    link_home = args.link_home or current.get("ROOM_LINK_HOME") == "true"
    if bool(args.room_bundle) != bool(args.room_bundle_sha256):
        parser.error("provide --room-bundle and --room-bundle-sha256 together")
    if managed and not re.fullmatch(r"[a-f0-9]{64}", manifest_digest):
        parser.error("use the lowercase SHA-256 printed when building the KithMoot node bundle")
    if managed and shared:
        parser.error("managed rooms require the dedicated gateway and a certificate covering both node names")
    if link_home and (not managed or local_test):
        parser.error("Link home setup requires managed rooms and an installed DNS-validated certificate")
    if managed and (ROOT / "state" / "wokd.toml").exists():
        parser.error("use a separate install for managed rooms: the existing Wok state has a different room profile")
    interactive = not args.non_interactive
    host = args.public_host or (ask("Public hostname", current.get("PUBLIC_HOST", "")) if interactive else current.get("PUBLIC_HOST", ""))
    address = args.public_ip or current.get("PUBLIC_IP", "")
    address_v6 = args.public_ipv6 if args.public_ipv6 is not None else current.get("PUBLIC_IPV6", "")
    if not address and interactive:
        address = ask("Link edge IPv4 address") if link_home else detect_ip() or ask("Public IPv4 address")
    owner = args.owner_key or (ask("Owner npub or hex public key", current.get("OWNER_KEYS", "")) if interactive else current.get("OWNER_KEYS", ""))
    relays = "[]" if managed else args.control_relays or (ask("Your Nostr relays, comma-separated", current.get("CONTROL_RELAYS", "")) if interactive else current.get("CONTROL_RELAYS", ""))
    contact = args.acme_email or ("" if shared or link_home else (ask("Email for certificate notices", current.get("ACME_EMAIL", "")) if interactive else current.get("ACME_EMAIL", "")))
    try:
        host = hostname(host)
        address = public_ip(address, local_test)
        if address_v6:
            address_v6 = public_ipv6(address_v6, local_test)
        owner = owner_keys(owner)
        if not managed:
            relays = control_relays(relays)
        if contact or not (shared or link_home):
            contact = email(contact)
        if not args.skip_dns_check and not local_test:
            check_dns(host, address)
            if address_v6:
                check_ipv6_dns(host, address_v6)
        if link_home:
            check_link_home(address)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Setup cannot continue: {error}\n")
    current.update(PUBLIC_HOST=host, ADMIN_HOST=host, PUBLIC_IP=address,
                   OWNER_KEYS=owner, CONTROL_RELAYS=relays, ACME_EMAIL=contact,
                   ADMIN_BIND=current.get("ADMIN_BIND", "127.0.0.1"),
                   SPRY_LOCAL_TEST="true" if local_test else "false")
    if address_v6 or args.public_ipv6 is not None:
        current["PUBLIC_IPV6"] = address_v6
    if args.relay_path:
        current["FRAY_RELAY"] = "true"
    elif "WINTER_GRID_RELAY" in current and not current.get("FRAY_RELAY"):
        current["FRAY_RELAY"] = current["WINTER_GRID_RELAY"]
    if args.git or current.get("GIT_NODE") == "true":
        try:
            git_host = hostname(args.git_host or current.get("GIT_HOST", ""))
            if git_host in (host, "turn." + host):
                raise ValueError("Use a separate Git hostname from the node and TURN hostnames")
            collaborators = args.git_collaborator
            if not editing_members:
                collaborators = [item for item in current.get("GIT_COLLABORATORS", "").split(",") if item]
            keys, npubs = git_members(owner, collaborators)
        except ValueError as error:
            parser.exit(1, f"Setup cannot continue: {error}\n")
        current.update(GIT_NODE="true", GIT_HOST=git_host, GIT_COLLABORATORS=",".join(keys[len(owner.split(",")):]),
                       GIT_PRIVATE_MEMBERS=",".join(npubs))
        print("Private git service members (owner keys plus named collaborators):")
        for npub in npubs:
            print(f"  {npub}")
        print("All members can read every hosted repository. Review the list before inviting collaborators.")
    configure_proxy(current, shared)
    if link_home and not current.get("ROOM_BUNDLE_SHA256"):
        # Managed Spry records its relay range at initialisation.
        last = LINK_HOME_RELAY_PORT_FIRST + LINK_HOME_RELAY_PORT_COUNT - 1
        current["SPRY_RELAY_PORTS"] = current.get("SPRY_RELAY_PORTS") or f"{LINK_HOME_RELAY_PORT_FIRST}:{last}"
    try:
        if args.room_bundle:
            build_room_image(args.room_bundle.expanduser().resolve(strict=True), manifest_digest)
        if managed:
            current["ROOM_BUNDLE_SHA256"] = manifest_digest
            current.setdefault("ALLOWED_ORIGINS", "https://kithmoot.app,https://kithmoot.forgesworn.dev")
        if link_home:
            current["ROOM_LINK_HOME"] = "true"
        # Nested CLI steps each acquire the installation lock, including the
        # shared-proxy certificate command that can switch to the root user.
        with node_operation(ENV.parent):
            if current.get("GIT_NODE") == "true":
                preflight_git(current)
            write_env(current)
        run("init")
        run("up")
        if not args.self_signed and not link_home:
            run("certify")
        if not args.skip_verify:
            if not link_home:
                verify(current)
            if current.get("GIT_NODE") == "true":
                verify_git(current, ca_file=args.ca_file)
    except (subprocess.SubprocessError, OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
        print(f"Setup has not completed: {error}", file=sys.stderr)
        print("Configuration and private state are retained. Correct the problem and run setup again.", file=sys.stderr)
        raise SystemExit(1)
    if link_home:
        print("\nYour managed room node is listening locally for its Link adapter.")
        print(f"Start the paired Link processes, then verify from another network with: ./bin/forgesworn-node verify --link-home --public-host {host}")
    if managed:
        print("\nYour managed KithMoot room node and Wildbloom are running.")
        print("Run ./bin/forgesworn-node pair from your terminal and open the one-use link with your owner signer.")
        return
    print("\nYour standalone Spry node is running.")
    print(f"Owner URL: https://{host}:8443")
    if current["ADMIN_BIND"] == "127.0.0.1":
        print(f"SSH tunnel: ssh -N -L 8443:127.0.0.1:8443 <ssh-user>@{address}")
        print("Then open https://localhost:8443")
    print("Next: choose Pair with KithMoot. Public admin and anonymous credentials remain closed.")


if __name__ == "__main__":
    main()

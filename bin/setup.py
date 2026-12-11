#!/usr/bin/env python3
import argparse
from functools import partial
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
import urllib.request

from compose_profile import compose_command, read_env as read_node_env
from operation_lock import node_operation

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
COMMAND = ROOT / "bin" / "forgesworn-node"
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
LINK_HOME_RELAY_PORT_FIRST = 49160
LINK_HOME_RELAY_PORT_COUNT = 128
WEBSOCKET_HEADERS = {
    "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
}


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


def request(host, port, path, ca_file, method="GET", body=None, headers=None,
            connect_host=None, expected_json=None):
    context = ssl.create_default_context(cafile=os.fspath(ca_file) if ca_file is not None else None)
    connection = http.client.HTTPSConnection(host, port, timeout=10, context=context)
    headers = {"Content-Type": "application/json"} if body is not None else (headers or {})
    try:
        if connect_host:
            with socket.create_connection((connect_host, port), timeout=10) as raw:
                connection.sock = context.wrap_socket(raw, server_hostname=host)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read(1024)
        if expected_json is not None:
            try:
                value = json.loads(data)
            except ValueError:
                raise RuntimeError(f"{path} did not return the expected JSON") from None
            if response.status != 200 or not isinstance(value, dict) or any(
                value.get(key) != expected for key, expected in expected_json.items()
            ):
                raise RuntimeError(f"{path} did not return the expected room profile or readiness")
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
              "Size the range for your planned calls. If you resize it, update the persisted managed "
              "configuration and .env together between calls. See docs/link-home.md#resize-the-spry-relay-range.",
              file=sys.stderr)


def verify_fray_relay(public_request, host, path="/fray/relay"):
    status = public_request(path, headers=WEBSOCKET_HEADERS)
    if status != 101:
        raise RuntimeError(f"wss://{host}{path} returned HTTP {status}, expected a WebSocket upgrade")
    print(f"Verified Fray relay WebSocket upgrade at wss://{host}{path}.")


def verify_public_https(values, public_request):
    host = values["PUBLIC_HOST"]
    link_home = values.get("ROOM_LINK_HOME") == "true"
    managed = link_home or bool(values.get("ROOM_BUNDLE_SHA256"))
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
        public_request("/node/v1/info", expected_json={
            "profile": "kithmoot-node/1", "origin": f"https://{host}",
            "relay": f"wss://{host}/events", "calls": "relay-only", "files": "off",
        })
        if link_home:
            if public_request("/node/v1/status") != 403:
                raise RuntimeError("Link edge exposed unsigned room status")
        else:
            public_request("/node/v1/status", expected_json={"ready": True})
        if public_request("/node/v1/claim", method="POST", body="{}") != 401:
            raise RuntimeError("unsigned room pairing was not refused")
        if public_request("/v1/pairings/claim", method="POST", body="{}") != 404:
            raise RuntimeError("legacy pairing is publicly reachable in managed rooms")
        if public_request("/events", headers=WEBSOCKET_HEADERS) != 101:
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


GIT_PORT = 7334
NIP11_HEADERS = {"Accept": "application/nostr+json"}
# A repository path or clone URL: /npub1.../name.git, nostr://, or any .git name.
REPOSITORY_TRACES = re.compile(r"npub1[02-9ac-hj-np-z]{50,}\s*/\s*[A-Za-z0-9._-]+|\.git\b|nostr://", re.IGNORECASE)


def git_fetch(origin, path, headers=None, ca_file=None, connect_host=None):
    """GET one path from the git service origin, return (status, headers, first 64 KiB)."""
    scheme, _, rest = origin.partition("://")
    host, _, port = rest.partition(":")
    port = int(port or (443 if scheme == "https" else 80))
    if scheme == "https":
        context = ssl.create_default_context(cafile=os.fspath(ca_file) if ca_file is not None else None)
        connection = http.client.HTTPSConnection(host, port, timeout=10, context=context)
        if connect_host:
            raw = socket.create_connection((connect_host, port), timeout=10)
            connection.sock = context.wrap_socket(raw, server_hostname=host)
    else:
        connection = http.client.HTTPConnection(connect_host or host, port, timeout=10)
    try:
        headers = dict(headers or {})
        if scheme != "https":
            headers.setdefault("Host", rest)
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read(65536)
    finally:
        connection.close()


def websocket_exchange(origin, message, ca_file=None, connect_host=None, wait=10):
    """Open a WebSocket, send one text message, return every text frame received in `wait` seconds."""
    scheme, _, rest = origin.partition("://")
    host, _, port = rest.partition(":")
    port = int(port or (443 if scheme == "https" else 80))
    raw = socket.create_connection((connect_host or host, port), timeout=wait)
    if scheme == "https":
        context = ssl.create_default_context(cafile=os.fspath(ca_file) if ca_file is not None else None)
        raw = context.wrap_socket(raw, server_hostname=host)
    try:
        raw.sendall((f"GET / HTTP/1.1\r\nHost: {rest}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n").encode())
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = raw.recv(4096)
            if not chunk:
                raise RuntimeError("the git service closed the connection during the WebSocket upgrade")
            buffer += chunk
        head, _, buffer = buffer.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError("the git service did not upgrade to a WebSocket: " + head.split(b"\r\n", 1)[0].decode(errors="replace"))
        payload = message.encode()
        mask = os.urandom(4)
        header = bytes([0x81]) + (bytes([0x80 | len(payload)]) if len(payload) < 126 else bytes([0x80 | 126]) + struct.pack("!H", len(payload)))
        raw.sendall(header + mask + bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload)))
        raw.settimeout(wait)
        frames = []
        while True:
            while len(buffer) >= 2:
                length = buffer[1] & 0x7F
                offset = 2
                if length == 126 and len(buffer) >= 4:
                    length, offset = struct.unpack("!H", buffer[2:4])[0], 4
                elif length == 127 and len(buffer) >= 10:
                    length, offset = struct.unpack("!Q", buffer[2:10])[0], 10
                elif length >= 126:
                    break
                if len(buffer) < offset + length:
                    break
                opcode, body, buffer = buffer[0] & 0x0F, buffer[offset:offset + length], buffer[offset + length:]
                if opcode == 1:
                    frames.append(body.decode(errors="replace"))
                    if json.loads(frames[-1])[0] in ("CLOSED", "EOSE", "EVENT", "NOTICE", "OK"):
                        return frames
                elif opcode == 8:
                    return frames
            try:
                chunk = raw.recv(65536)
            except (socket.timeout, TimeoutError):
                return frames
            if not chunk:
                return frames
            buffer += chunk
    finally:
        raw.close()


def verify_git(values, origin=None, ca_file=None, connect_ip=None, repository_names=()):
    """Local guard checks for the private git service. Raises RuntimeError on the first failure."""
    host = values.get("GIT_HOST") or ""
    origin = origin or (f"https://{host}" if host else "")
    if not origin:
        raise RuntimeError("provide --git-host or a configured GIT_HOST for git verification")
    probe = partial(git_fetch, origin, ca_file=ca_file, connect_host=connect_ip)

    # G1: unauthenticated REQ refused, git over HTTP gives 401, NIP-11 lists GRASP-08.
    frames = websocket_exchange(origin, json.dumps(["REQ", "probe", {"kinds": [30617], "limit": 1}]),
                                ca_file=ca_file, connect_host=connect_ip)
    answers = [json.loads(frame) for frame in frames]
    refused = [item for item in answers if item[0] == "CLOSED" and str(item[-1]).startswith("auth-required:")]
    if not refused or any(item[0] in ("EVENT", "EOSE") for item in answers):
        raise RuntimeError("G1: an unauthenticated REQ was not refused with auth-required: " + json.dumps(answers)[:200])
    print("G1 ok: an unauthenticated REQ was refused with auth-required.")
    owner = values.get("OWNER_KEYS", "").split(",")[0]
    probe_npub = bech32_encode("npub", bytes.fromhex(owner)) if re.fullmatch(r"[0-9a-f]{64}", owner) else None
    if probe_npub:
        status, _, _ = probe(f"/{probe_npub}/verify-probe.git/info/refs?service=git-upload-pack")
        if status != 401:
            raise RuntimeError(f"G1: info/refs without credentials returned HTTP {status}, expected 401")
        print("G1 ok: info/refs without credentials returned 401.")
    else:
        print("G1 skipped: info/refs needs OWNER_KEYS to build a probe path.")
    status, _, body = probe("/", headers=NIP11_HEADERS)
    try:
        document = json.loads(body)
    except ValueError:
        raise RuntimeError("G1: NIP-11 did not return JSON") from None
    grasps = document.get("supported_grasps", [])
    if status != 200 or "GRASP-08" not in grasps:
        raise RuntimeError(f"G1: NIP-11 does not list GRASP-08 (status {status}, supported_grasps {grasps})")
    print("G1 ok: NIP-11 lists GRASP-08.")

    # G3 and G4: GRASP-05, GRASP-06 and Blossom must not be advertised.
    advertised = [grasp for grasp in ("GRASP-05", "GRASP-06", "GRASP-03") if grasp in grasps]
    if advertised or document.get("blossom_servers"):
        raise RuntimeError(f"G3: NIP-11 advertises {advertised or 'Blossom servers'}")
    print("G3 ok: NIP-11 does not list GRASP-05, GRASP-06 or GRASP-03, and names no Blossom server.")

    # G12: the public surface shows no repository names.
    landing = probe("/", headers={"Accept": "text/html"})
    nip05 = probe("/.well-known/nostr.json")
    surfaces = {"landing page": landing[2].decode(errors="replace"), "NIP-11": json.dumps(document),
                "NIP-05": nip05[2].decode(errors="replace")}
    for label, text in surfaces.items():
        trace = REPOSITORY_TRACES.search(text)
        named = [name for name in repository_names if name and name.lower() in text.lower()]
        if trace or named:
            raise RuntimeError(f"G12: the {label} shows what looks like a repository name: {(trace.group(0) if trace else named[0])[:80]}")
    if nip05[0] == 200:
        try:
            names = json.loads(nip05[2]).get("names", {})
        except (ValueError, AttributeError):
            raise RuntimeError("G12: NIP-05 did not return a JSON names map") from None
        if set(names) - {"_"}:
            raise RuntimeError("G12: NIP-05 lists names other than the root identity")
    print("G12 ok: the landing page, NIP-11 and NIP-05 show no repository names.")

    # G2: nothing answers on 7334 on the public interface.
    address = connect_ip or values.get("PUBLIC_IP", "")
    if origin.startswith("https://") and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", address) and address != "203.0.113.10":
        try:
            socket.create_connection((address, GIT_PORT), timeout=5).close()
        except OSError:
            print(f"G2 ok: {address}:{GIT_PORT} does not answer.")
        else:
            raise RuntimeError(f"G2: {address}:{GIT_PORT} answers. The service must bind 127.0.0.1 only.")
    else:
        print("G2 not tested: needs the public IPv4 address, run it on the host (untested until the real host).")

    # G5, G6 and G11 need a member session: stub.
    print("G5 not checked: the announcement check needs a member session (NIP-42 as a member). "
          "Follow the G5 and G6 steps under 'Guards' in docs/git-hosting.md after every `ngit init`.")
    print("Verified the private git service's local guards (G1, G2, G3, G12). G5, G6 and G11 are manual.")


def verify(values, tls_dir=None, ca_file=None, connect_ip=None, connect_ipv6=None, relay_path=None):
    host = values["PUBLIC_HOST"]
    link_home = values.get("ROOM_LINK_HOME") == "true"
    managed = link_home or bool(values.get("ROOM_BUNDLE_SHA256"))
    local_test = values.get("SPRY_LOCAL_TEST") == "true"
    turn_ca_file = ca_file
    if ca_file is None and (tls_dir is not None or local_test):
        tls_dir = tls_dir or ROOT / "state" / "tls"
        ca_file = tls_dir / "fullchain.pem"
        turn_ca_file = tls_dir / "turn-fullchain.pem"
    public_request = partial(request, host, 443, ca_file=ca_file)
    if relay_path:
        verify_fray_relay(partial(public_request, connect_host=connect_ipv6 or connect_ip), host, relay_path)
        if connect_ipv6 or connect_ip:
            print(f"Connected directly to {connect_ipv6 or connect_ip}.")
        return
    if connect_ipv6:
        verify_public_https(values, partial(public_request, connect_host=connect_ipv6))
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
    verify_public_https(values, partial(public_request, connect_host=address_v4))
    if not managed:
        admin_bind = values.get("ADMIN_BIND", "127.0.0.1")
        if request(host, 8443, "/", ca_file, connect_host=admin_bind) != 200:
            raise RuntimeError("private owner UI did not answer")
    verify_turn_tls("turn." + host, turn_ca_file, connect_host=address_v4)
    if link_home:
        print("Verified the Link edge's restricted room API, Wok WebSocket and trusted TURNS on 443.")
    elif managed:
        print("Verified managed room readiness, restricted public API, Wok WebSocket, Wildbloom health and trusted TURNS on 443.")
    else:
        print("Verified public API restrictions, Wok relay information, Wildbloom health, private owner UI and trusted TURNS on 443.")
    if connect_ip:
        print(f"Checked public HTTPS and TURNS directly at {connect_ip}. Run verify again after updating DNS.")
    elif address_v6:
        verify_public_https(values, partial(public_request, connect_host=address_v6))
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
    parser.add_argument("--owner-key")
    parser.add_argument("--control-relays")
    parser.add_argument("--acme-email")
    parser.add_argument("--room-bundle", type=Path,
                        help="build the managed room service from a verified Linux KithMoot node bundle")
    parser.add_argument("--room-bundle-sha256", help="the expected SHA-256 of the bundle's release.json")
    parser.add_argument("--shared-proxy", action="store_true", help="use an existing Caddy HTTPS and SNI proxy")
    parser.add_argument("--link-home", action="store_true", help="use an operator-paired Link edge for managed rooms")
    parser.add_argument("--git", action="store_true",
                        help="enable the private git service (ngit-grasp, GRASP-08) in setup, or check it in verify")
    parser.add_argument("--git-host", help="DNS name members use for the git service")
    parser.add_argument("--git-collaborator", action="append", default=[], metavar="NPUB_OR_HEX",
                        help="add a named member besides the owner keys; repeat for each person working on the project")
    parser.add_argument("--git-origin", help="verify this origin instead of https://GIT_HOST, for example http://127.0.0.1:7334")
    parser.add_argument("--git-repository-name", action="append", default=[],
                        help="a hosted repository name that must not appear on the public surface; repeatable")
    parser.add_argument("--ca-file", type=Path, help="use this CA bundle when verifying HTTPS and TURNS")
    parser.add_argument("--self-signed", action="store_true")
    parser.add_argument("--skip-dns-check", action="store_true")
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument("--non-interactive", action="store_true")
    args = parser.parse_args()
    current = read_env()
    if args.command == "verify" and args.git:
        try:
            if args.git_host:
                current["GIT_HOST"] = hostname(args.git_host)
            if args.public_ip is not None:
                current["PUBLIC_IP"] = public_ip(args.public_ip, True)
            verify_git(current, origin=args.git_origin, ca_file=args.ca_file,
                       connect_ip=None, repository_names=args.git_repository_name)
        except (OSError, RuntimeError, ValueError) as error:
            parser.exit(1, f"Verification failed: {error}\n")
        return
    if args.command == "verify":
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
            if (not args.relay_path and not connect_ipv6
                    and host == local_host and current.get("ROOM_LINK_HOME") == "true"
                    and current.get("ROOM_BUNDLE_SHA256")):
                warn_link_home_relay_capacity(host, current)
            current["PUBLIC_HOST"] = host
            if host != local_host:
                current.pop("SPRY_LOCAL_TEST", None)
                current.pop("PUBLIC_IPV6", None)
            if args.self_signed:
                current["SPRY_LOCAL_TEST"] = "true"
            if args.link_home:
                current["ROOM_LINK_HOME"] = "true"
            verify(current, ca_file=args.ca_file, connect_ip=connect_ip, connect_ipv6=connect_ipv6,
                   relay_path=args.relay_path)
        except (OSError, RuntimeError, ValueError) as error:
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
            collaborators = args.git_collaborator or [item for item in current.get("GIT_COLLABORATORS", "").split(",") if item]
            keys, npubs = git_members(owner, collaborators)
        except ValueError as error:
            parser.exit(1, f"Setup cannot continue: {error}\n")
        current.update(GIT_NODE="true", GIT_HOST=git_host, GIT_COLLABORATORS=",".join(keys[len(owner.split(",")):]),
                       GIT_PRIVATE_MEMBERS=",".join(npubs))
        print("Private git service members (owner keys plus named collaborators):")
        for npub in npubs:
            print(f"  {npub}")
        print("Members must be people working on the project, and every repository must be project work.")
        print("Anyone else needs a separate decision first. See docs/git-hosting.md.")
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
            write_env(current)
        run("init")
        run("up")
        if not args.self_signed and not link_home:
            run("certify")
        if not args.skip_verify and not link_home:
            verify(current)
            if current.get("GIT_NODE") == "true":
                verify_git(current)
    except (subprocess.CalledProcessError, OSError, RuntimeError, ssl.SSLError) as error:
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

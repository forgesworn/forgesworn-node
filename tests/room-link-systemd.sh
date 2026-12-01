#!/usr/bin/env bash
# Invoked only on a disposable Linux runner by the ignored packaged_service test.
set -euo pipefail
archive=$(realpath "$1")
test "$(id -u)" = 0
work=$(mktemp -d)
root="$work/root"
machine="room-link-test-$$"
pid=
gateway_pid=
cleanup() {
    if [[ -n "$pid" ]]; then
        machinectl terminate "$machine" >/dev/null 2>&1 || true
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    if [[ -n "$gateway_pid" ]]; then kill "$gateway_pid" 2>/dev/null || true; fi
    rm -rf "$work"
}
trap cleanup EXIT
case "$(dpkg --print-architecture)" in
    amd64) mirror=https://archive.ubuntu.com/ubuntu ;;
    arm64) mirror=https://ports.ubuntu.com/ubuntu-ports ;;
    *) exit 1 ;;
esac
debootstrap --variant=minbase --include=systemd-sysv,dbus,libgcc-s1 jammy "$root" "$mirror" >"$work/debootstrap.log" || { tail -30 "$work/debootstrap.log"; exit 1; }
tar -xf "$archive" -C "$work"
cd "$work"/forgesworn-room-link-linux-*
install -D -m 0755 forgesworn-room-link "$root/usr/local/bin/forgesworn-room-link"
install -d "$root/etc/systemd/system" "$root/usr/lib/sysusers.d" "$root/etc/forgesworn-room-link"
install -m 0644 systemd/*.service "$root/etc/systemd/system/"
install -m 0644 systemd/*.conf "$root/usr/lib/sysusers.d/"
systemd-sysusers --root="$root"
./forgesworn-room-link provision --output "$work/pair" --relay "$2" --relay-cert-sha256 "$3"
for role in home edge; do
    user=forgesworn-room-link-$role
    uid=$(awk -F: -v name="$user" '$1 == name {print $3}' "$root/etc/passwd")
    install -m 0600 -o "$uid" "$work/pair/$role.json" "$root/etc/forgesworn-room-link/$role.json"
    systemctl --root="$root" enable "$user.service"
done
echo 'EDGE_INGRESS="--listen 127.0.0.1:19446"' > "$root/etc/forgesworn-room-link/edge.env"
# The test uses a fresh nonce over a full edge-to-home stream on each boot.
cat > "$work/gateway.py" <<'PY'
import socketserver
class Gateway(socketserver.StreamRequestHandler):
    def handle(self):
        if self.rfile.readline(108).startswith(b'PROXY TCP4 127.0.0.1 '):
            self.wfile.write(self.rfile.readline(128))
class Server(socketserver.ThreadingTCPServer):
    # Earlier tests can leave 9445 connections in TIME_WAIT for about a minute.
    allow_reuse_address = True
with Server(('127.0.0.1', 9445), Gateway) as server:
    server.serve_forever()
PY
python3 "$work/gateway.py" &
gateway_pid=$!
for boot in 1 2; do
    systemd-nspawn -q --settings=no --boot --machine="$machine" --directory="$root" >"$work/boot.log" 2>&1 &
    pid=$!
    python3 - <<'PY' || { tail -60 "$work/boot.log"; exit 1; }
import secrets, socket, time
nonce = secrets.token_hex(16).encode() + b'\n'
deadline = time.monotonic() + 75
while time.monotonic() < deadline:
    try:
        with socket.create_connection(('127.0.0.1', 19446), timeout=2) as conn:
            conn.sendall(nonce)
            if conn.makefile('rb').readline(128) == nonce:
                break
    except OSError:
        pass
    time.sleep(.5)
else:
    raise SystemExit('No authenticated end-to-end echo before deadline')
PY
    leader=$(machinectl show "$machine" --property=Leader --value)
    for role in home edge; do
        socket="/proc/$leader/root/run/forgesworn-room-link-$role/status.sock"
        ./forgesworn-room-link status --status-socket "$socket" | python3 -c '
import json, sys
report = json.load(sys.stdin)
assert report["role"] == sys.argv[1] and report["peerConnected"] and report["maxStreams"] == 128
' "$role"
    done
    echo "Authenticated package round trip on boot $boot"
    machinectl poweroff "$machine"
    wait "$pid"
    pid=
done

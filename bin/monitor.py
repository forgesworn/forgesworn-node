"""Sample the node's local, aggregate call counters without a signer."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from compose_profile import compose_command, read_env
from link_status import link_generation, link_status
from node_files import publish

ROOT = Path(__file__).resolve().parents[1]
MAX_SAMPLES = 1440
MAX_INTERVAL = 90
LINK_SOCKET = "/run/forgesworn-room-link-home/status.sock"
RUNTIME = "/opt/kithmoot-node/runtime/bin/node"

# Read from the service's own network namespace. The managed supervisor can
# restart its Spry child independently of the container. Keep only start ticks
# from procfs, to distinguish counter generations even if the new total is higher.
MANAGED = """
import { readFileSync, readdirSync } from 'node:fs'
const read = path => readFileSync(path, 'utf8')
const { spryPort, relayPortCount } = JSON.parse(read('/data/managed/node.json'))
let started = null
for (const pid of readdirSync('/proc').filter(x => /^[0-9]+$/.test(x))) {
  try {
    const stat = read('/proc/' + pid + '/stat')
    if (stat.includes(' (spry-node) ')) {
      started = Number(stat.split(' ')[21])
      break
    }
  } catch { /* process exited */ }
}
const res = await fetch('http://127.0.0.1:' + spryPort + '/v1/status', {
  signal: AbortSignal.timeout(2500), redirect: 'error',
})
if (!res.ok) throw Error('Spry status unavailable')
const { ready, allocations, forwardedBytes } = await res.json()
console.log(JSON.stringify({ ready, allocations, forwardedBytes, capacity: relayPortCount, started }))
"""

# The standalone image uses Bash for its health check. This profile only
# promises readiness. Never persist its endpoint, audience or pairing fields.
STANDALONE = r"""
exec 3<>/dev/tcp/127.0.0.1/3744
printf 'GET /v1/status HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n' >&3
read -t 3 -r protocol status rest <&3
test "$status" = 200
while IFS= read -t 3 -r header <&3; do
    if [[ "$header" == $'\r' ]]; then break; fi
done
IFS= read -t 3 -r -N 16385 body <&3 || test "$?" = 1
printf '%s' "$body"
"""


def count(value):
    return value if type(value) is int and 0 <= value < 2**64 else None


def relay_status(compose, managed):
    """Return a small, validated projection for local monitoring and doctor."""
    command = [RUNTIME, "--input-type=module", "-"] if managed else ["bash", "-ec", STANDALONE]
    result = subprocess.run([*compose, "exec", "-T", "spry", *command], input=MANAGED if managed else "",
                            cwd=ROOT, check=True, capture_output=True, text=True, timeout=8)
    data = json.loads(result.stdout) if len(result.stdout) <= 16384 else None
    if not isinstance(data, dict) or type(data.get("ready")) is not bool:
        raise ValueError("No relay readiness sample")
    counters = ("allocations", "forwardedBytes", "capacity", "started")
    sample = {"ready": data["ready"], **{k: count(data.get(k)) for k in counters}}
    if managed and (sample["allocations"] is None or sample["forwardedBytes"] is None or not sample["capacity"]):
        raise ValueError("No managed relay counters")
    return sample


def collect(values):
    compose = compose_command(ROOT, values)
    try:
        relay = relay_status(compose, bool(values.get("ROOM_BUNDLE_SHA256")))
    except (OSError, ValueError, subprocess.SubprocessError):
        relay = None
    row = {"at": int(time.time()), "relay": relay}
    if values.get("ROOM_LINK_HOME") == "true":
        path = Path(os.environ.get("ROOM_LINK_STATUS_SOCKET", LINK_SOCKET))
        row["link"] = None
        try:
            changed = link_generation(path)
            status = link_status(path)
            if status and changed == link_generation(path):
                row["link"] = {k: status[k] for k in ("peerConnected", "activeStreams", "maxStreams", "refusedCapacity")}
                row["link"]["started"] = changed
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return row


def delta(previous, current, key):
    if not previous or not current or current.get("started") is None or previous.get("started") != current["started"]:
        return None
    before, after = count(previous.get(key)), count(current.get(key))
    return after - before if before is not None and after is not None and after >= before else None


def report(rows):
    history = []
    prev = None
    for row in rows:
        relay, link = row["relay"], row.get("link")
        elapsed = row["at"] - prev["at"] if prev else None
        gap = elapsed is not None and not 0 < elapsed <= MAX_INTERVAL
        unavailable = relay is None or ("link" in row and link is None)
        sample = {"at": row["at"], "gap": gap or unavailable, "ready": relay and relay["ready"],
                  "allocations": relay and relay["allocations"], "capacity": relay and relay["capacity"],
                  "bytesPerSecond": None}
        if link:
            sample.update({k: link[k] for k in ("peerConnected", "activeStreams", "maxStreams", "refusedCapacity")})
        elif "link" in row:
            sample["peerConnected"] = None
        if prev and not gap:
            sent = delta(prev["relay"], relay, "forwardedBytes")
            if sent is not None:
                sample["bytesPerSecond"] = round(sent / elapsed, 2)
            elif prev["relay"] and relay and relay["forwardedBytes"] is not None:
                sample["gap"] = True
            refusals = delta(prev.get("link"), link, "refusedCapacity")
            if refusals is not None:
                sample["refusals"] = refusals
                sample["disconnected"] = prev["link"]["peerConnected"] and not link["peerConnected"]
            elif prev.get("link") and link:
                sample["gap"] = True
        history.append(sample)
        prev = row

    def aggregate(key, reduce):
        values = [s[key] for s in history if s.get(key) is not None]
        return reduce(values) if values else None

    return {"samples": len(rows), "gaps": sum(s["gap"] for s in history), "peakAllocations": aggregate("allocations", max),
            "peakBytesPerSecond": aggregate("bytesPerSecond", max),
            "observedDisconnects": aggregate("disconnected", sum), "observedRefusals": aggregate("refusals", sum),
            "history": history}


def history(values, record):
    # Keep aggregates out of the state tree and all backup archives. Serialise
    # only samplers, so monitoring never delays a backup or certificate change.
    directory = ROOT / "backup" / ".monitor"
    if not record and not directory.exists():
        return []
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "history.json"
    lock = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = json.loads(path.read_text()) if path.exists() else []
        if record:
            rows.append(collect(values))
        now = int(time.time())
        rows = [row for row in rows if now - 86400 < row["at"] <= now][-MAX_SAMPLES:]
        if record:
            publish(path, json.dumps(rows, separators=(",", ":")))
        return rows
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="read recorded samples without collecting a new one")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="print machine-readable statistics")
    mode.add_argument("--quiet", action="store_true", help="record without printing aggregate data")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        values = read_env(ROOT / ".env")
        if not args.history and not values.get("PUBLIC_HOST"):
            parser.error("configure this installation before sampling")
        result = report(history(values, not args.history))
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        parser.exit(1, "Could not read or record local history. Check backup/.monitor and the saved profile.\n")
    samples = result["history"]
    if not args.history:
        result["latest"] = result.pop("history")[-1]
    if args.json:
        print(json.dumps(result))
    elif not args.quiet:
        for sample in samples if args.history else samples[-1:]:
            stamp = datetime.fromtimestamp(sample["at"], timezone.utc).isoformat()
            print(stamp, *(f"{k}={v if v is not None else 'unavailable'}" for k, v in sample.items() if k != "at"))
        print("Local history", *(f"{k}={v if v is not None else 'unavailable'}" for k, v in result.items()
                                if k not in ("latest", "history")))
    if not args.history and (not samples[-1]["ready"] or not samples[-1].get("peerConnected", True)):
        parser.exit(1, "Relay or Link unavailable. Check the local services with doctor.\n")


if __name__ == "__main__":
    main()

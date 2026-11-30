"""Observe the default Android network before and after switching the fixture AVD."""
import re
from time import monotonic, sleep, time_ns


def default_network(summary):
    active = re.search(r"^\s*Active default network:\s*(\d+)\s*$", summary, re.MULTILINE)
    if active:
        rows = re.findall(r"^\s*NetworkAgentInfo\{network\{(\d+)\}[^\n]*?ni\{(WIFI|MOBILE)\b", summary, re.MULTILINE)
        for net_id, network in rows:
            if net_id == active[1]:
                return net_id, network
    return None


def read_default(adb):
    # The full dump includes other connected networks, including standby ones.
    return default_network(adb("shell", r"dumpsys connectivity | grep -E 'Active default network:|NetworkAgentInfo\{network\{'"))


def process_id(adb):
    pid = adb("shell", "pidof", "dev.forgesworn.kithmoot").strip()
    if not pid.isdecimal():
        raise RuntimeError("The trial needs one running KithMoot process")
    return int(pid)


def verify_handoff(adb, target, net_id, pid):
    if read_default(adb) != (net_id, target):
        raise RuntimeError(f"The default Android network changed again during the {target} checkpoint")
    if process_id(adb) != pid:
        raise RuntimeError("KithMoot restarted during the network handoff")


def handoff(adb, target):
    source = {"MOBILE": "WIFI", "WIFI": "MOBILE"}[target]
    pid = process_id(adb)
    before = read_default(adb)
    if not before or before[1] != source:
        raise RuntimeError(f"Expected {source} as the active Android network before the handoff")
    requested = time_ns() // 1_000_000
    adb("shell", "svc", "wifi", "enable" if target == "WIFI" else "disable")
    deadline = monotonic() + 35
    while monotonic() < deadline:
        current = read_default(adb)
        if current and current[1] == target and current[0] != before[0]:
            observed = time_ns() // 1_000_000
            verify_handoff(adb, target, current[0], pid)
            return {"from": source, "to": target, "requestedAt": requested, "observedAt": observed,
                    "defaultNetworkChanged": True, "networkId": current[0], "processId": pid}
        sleep(0.3)
    raise RuntimeError(f"Android did not select {target} as its default network")

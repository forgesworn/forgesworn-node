"""Observe the default Android network before and after switching the fixture AVD."""
import re
from time import monotonic, sleep, time_ns


NETWORK_SUMMARY = r"dumpsys connectivity | grep -E 'Active default network:|NetworkAgentInfo\{network\{'"
COUNTER_CHAIN = "FSN_QA_HANDOFF"


def prepare_radios(adb):
    # This isolated AVD can reach only the fixture edge. Android's public
    # Internet probes would otherwise mark Wi-Fi unusable during the call.
    adb("shell", "settings", "put", "global", "captive_portal_mode", "0")
    adb("shell", "svc data disable && svc wifi disable && svc wifi enable")
    deadline = monotonic() + 35
    while monotonic() < deadline:
        network = read_default(adb)
        if network and network[1] == "WIFI":
            break
        sleep(0.3)
    else:
        raise RuntimeError("The disposable Android guest did not establish a Wi-Fi default")
    adb("shell", "svc", "data", "enable")
    deadline = monotonic() + 35
    while monotonic() < deadline:
        summary = adb("shell", NETWORK_SUMMARY)
        current = default_network(summary)
        if current and current[1] == "WIFI" and re.search(r"ni\{MOBILE(?:\[[^\]]*\])? CONNECTED\b", summary):
            return
        sleep(0.3)
    raise RuntimeError("Could not establish Wi-Fi with a connected standby mobile network")


def prepare_counters(adb):
    summary = adb("shell", NETWORK_SUMMARY)
    devices = re.findall(r"^\s*NetworkAgentInfo\{network\{\d+\}[^\n]*?ni\{(WIFI|MOBILE)\b[^\n]*?"
                         r"InterfaceName:\s*([a-zA-Z0-9_.-]+)", summary, re.MULTILINE)
    if len(devices) != 2 or {network for network, _ in devices} != {"WIFI", "MOBILE"} or devices[0][1] == devices[1][1]:
        raise RuntimeError("Expected separate Wi-Fi and mobile interfaces on the disposable emulator")
    package = "dev.forgesworn.kithmoot"
    uid = re.fullmatch(r"package:dev\.forgesworn\.kithmoot uid:(\d+)",
                       adb("shell", "cmd", "package", "list", "packages", "-U", package).strip())
    if not uid:
        raise RuntimeError("KithMoot app UID unavailable")
    # RETURN resumes the normal fixture rules. Count only this app's outbound
    # packets to the private edge after the fixture has translated its address.
    adb("shell", "iptables", "-N", COUNTER_CHAIN)
    for network, interface in devices:
        adb("shell", "iptables", "-A", COUNTER_CHAIN, "-o", interface, "-m", "comment", "--comment", network, "-j", "RETURN")
    adb("shell", "iptables", "-A", COUNTER_CHAIN, "-m", "comment", "--comment", "OTHER", "-j", "RETURN")
    adb("shell", "iptables", "-I", "FSN_QA_OUTPUT", "-p", "tcp", "-d", "10.0.2.2", "--dport", "19443",
        "-m", "owner", "--uid-owner", uid[1], "-j", COUNTER_CHAIN)


def egress_bytes(adb):
    rules = adb("shell", f"iptables-save -c -t filter | grep -- '-A {COUNTER_CHAIN} '")
    rows = re.findall(r'^\[\d+:(\d+)\] -A FSN_QA_HANDOFF [^\n]*?--comment "?(WIFI|MOBILE|OTHER)"? -j RETURN', rules, re.MULTILINE)
    if len(rows) != 3 or {name for _, name in rows} != {"WIFI", "MOBILE", "OTHER"}:
        raise RuntimeError("Could not read the three emulator egress counters")
    return {name: int(count) for count, name in rows}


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
    return default_network(adb("shell", NETWORK_SUMMARY))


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


def withdraw_mobile(adb, wifi_id, pid):
    verify_handoff(adb, "WIFI", wifi_id, pid)
    requested = time_ns() // 1_000_000
    adb("shell", "svc", "data", "disable")
    deadline = monotonic() + 35
    while monotonic() < deadline:
        summary = adb("shell", NETWORK_SUMMARY)
        if default_network(summary) == (wifi_id, "WIFI") and not re.search(r"ni\{MOBILE(?:\[[^\]]*\])? CONNECTED\b", summary):
            return {"requestedAt": requested, "observedAt": time_ns() // 1_000_000, "processId": pid}
        sleep(0.3)
    raise RuntimeError("The virtual mobile network stayed connected after mobile data was disabled")


def handoff(adb, target):
    source = {"MOBILE": "WIFI", "WIFI": "MOBILE"}[target]
    pid = process_id(adb)
    before = read_default(adb)
    if not before or before[1] != source:
        observed = before[1] if before else "unavailable"
        raise RuntimeError(f"Expected {source} before the handoff, observed {observed}")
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

"""Observe the default Android network before and after switching the fixture AVD."""
import re
from time import monotonic, sleep, time_ns


NETWORK_SUMMARY = r"dumpsys connectivity | grep -E 'Active default network:|NetworkAgentInfo\{network\{'"
COUNTER_CHAIN = "FSN_QA_HANDOFF"


def interface_snapshot(summary):
    devices = {"WIFI": set(), "MOBILE": set()}
    connected = {"WIFI": 0, "MOBILE": 0}
    interfaces_by_id = {"WIFI": {}, "MOBILE": {}}
    for row in summary.splitlines():
        agent = re.match(r"\s*NetworkAgentInfo\{network\{(\d+)\}.*?ni\{(WIFI|MOBILE)(?:\[[^\]]*\])? CONNECTED\b", row)
        if not agent:
            continue
        net_id, network = agent.groups()
        connected[network] += 1
        names = interfaces_by_id[network].setdefault(net_id, set())
        interface = re.search(r"\bInterfaceName:\s*([^\s,}]+)", row[agent.end():])
        if (interface and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", interface[1])
                and interface[1].lower() not in {"null", "none", "unknown"}):
            names.add(interface[1])
            devices[network].add(interface[1])
    missing = {net: sum(not names for names in ids.values()) for net, ids in interfaces_by_id.items()}
    default = default_network(summary)
    observed = ", ".join(f"{net} connected={connected[net]} missing={missing[net]} interfaces={sorted(names)}"
                         for net, names in devices.items())
    observed = f"default={default[1] if default else 'unavailable'}, {observed}"
    if (not default or default[1] != "WIFI" or default[0] not in interfaces_by_id["WIFI"] or any(missing.values()) or
            any(len(names) != 1 for names in devices.values()) or devices["WIFI"] == devices["MOBILE"]):
        return None, observed
    return {net: next(iter(names)) for net, names in devices.items()}, observed


def prepare_radios(adb):
    # This isolated AVD can reach only the fixture edge. Keep the secondary
    # cellular network requested while the validated fixture Wi-Fi is default.
    adb("shell", "settings", "put", "global", "captive_portal_mode", "0")
    adb("shell", "settings", "put", "global", "mobile_data_always_on", "1")
    adb("shell", "svc data disable && svc wifi disable && svc wifi enable")
    summary = ""
    deadline = monotonic() + 35
    while monotonic() < deadline:
        summary = adb("shell", NETWORK_SUMMARY)
        network = default_network(summary)
        if network and network[1] == "WIFI":
            break
        sleep(0.3)
    else:
        raise RuntimeError("The disposable Android guest did not establish a Wi-Fi default: " + interface_snapshot(summary)[1])
    adb("shell", "svc", "data", "enable")
    observed = interface_snapshot(summary)[1]
    deadline = monotonic() + 35
    while monotonic() < deadline:
        devices, observed = interface_snapshot(adb("shell", NETWORK_SUMMARY))
        if devices:
            prepare_counters(adb, devices)
            return observed
        sleep(0.3)
    raise RuntimeError("Expected separate connected Wi-Fi and mobile interfaces on the disposable emulator: " + observed)


def prepare_counters(adb, devices):
    package = "dev.forgesworn.kithmoot"
    uid = re.fullmatch(r"package:dev\.forgesworn\.kithmoot uid:(\d+)",
                       adb("shell", "cmd", "package", "list", "packages", "-U", package).strip())
    if not uid:
        raise RuntimeError("KithMoot app UID unavailable")
    # RETURN resumes the normal fixture rules. Count only this app's outbound
    # packets to the private edge after the fixture has translated its address.
    adb("shell", "iptables", "-N", COUNTER_CHAIN)
    for network, interface in devices.items():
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

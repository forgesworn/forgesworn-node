"""Aggregate Link counters shared by the dashboard and local monitoring."""
import json
import os
import re
import socket

# Link names a failed session attempt with a short lowercase word.
FAIL_REASON = re.compile(r"[a-z][a-z -]{0,31}")


def link_status(path):
    """Read only live aggregate home counters. A leftover socket cannot answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        client.connect(os.fspath(path))
        with client.makefile("rb") as source:
            raw = source.read(2049)
    if len(raw) > 2048:
        return None
    data = json.loads(raw)
    fields = ("activeStreams", "maxStreams", "refusedCapacity", "setupFailures")
    if (not isinstance(data, dict) or data.get("role") != "home"
            or type(data.get("peerConnected")) is not bool
            or any(type(data.get(key)) is not int or data[key] < 0 for key in fields)
            or not 0 <= data["activeStreams"] <= data["maxStreams"] or data["maxStreams"] == 0):
        return None
    status = {key: data[key] for key in ("peerConnected", *fields)}
    # Adapters older than these two fields omit them.
    if "connectFailures" in data:
        failures, reason = data["connectFailures"], data.get("lastConnectFailure")
        if (type(failures) is not int or failures < 0
                or not (reason is None or isinstance(reason, str) and FAIL_REASON.fullmatch(reason))):
            return None
        status.update(connectFailures=failures, lastConnectFailure=reason)
    return status

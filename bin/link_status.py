"""Aggregate Link counters shared by the dashboard and local monitoring."""
import json
import os
import re
import socket
import subprocess

# Link names a failed session attempt with a short lowercase word.
FAIL_REASON = re.compile(r"[a-z][a-z -]{0,31}")


def adapter_container():
    name = os.environ.get("ROOM_LINK_STATUS_CONTAINER", "")
    if name and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
        raise ValueError("Expected a Docker container name or ID")
    return name


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, check=True, timeout=3).stdout


def link_generation(path):
    """Identify the same adapter across samples, without storing its name or address."""
    container = adapter_container()
    if not container:
        return path.stat().st_ctime_ns
    started = docker("container", "inspect", "--format", "{{.State.StartedAt}}", container).decode().strip()
    if not re.fullmatch(r"[0-9T:.+-]+Z?", started):
        raise ValueError("Missing adapter start time")
    return started


def link_status(path):
    """Read only live aggregate home counters. A leftover socket cannot answer."""
    container = adapter_container()
    if container:
        # On Docker Desktop a Linux socket cannot be read directly by the host.
        raw = docker("exec", container, "forgesworn-room-link", "status", "--status-socket", os.fspath(path))
    else:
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

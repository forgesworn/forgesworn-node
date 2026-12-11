"""Compare the effective Compose settings with rooms/prepare.mjs's saved configuration."""
import re


def relay_range(text):
    if isinstance(text, str) and re.fullmatch(r"[1-9][0-9]{3,4}:[1-9][0-9]{3,4}", text):
        first, last = map(int, text.split(":"))
        if 1024 <= first <= last <= 65535 and last - first < 512:
            return first, last - first + 1
    raise ValueError("Use FIRST:LAST with 1–512 consecutive UDP ports between 1024 and 65535.")


def configuration_drift(environment, saved):
    """Return mismatched settings by name only. Ignore other bundle-owned fields."""
    if not isinstance(saved, dict):
        raise ValueError("Invalid saved managed configuration.")
    try:
        first, count = relay_range(environment.get("SPRY_RELAY_PORTS"))
        expected = {
            "v": 1, "hosting": "rented", "host": environment["PUBLIC_HOST"],
            "relayIp": environment["PUBLIC_IP"], "relayPortFirst": first, "relayPortCount": count,
            "turnPorts": {"udpTcp": int(environment["SPRY_TURN_PORT"]),
                          "tls": int(environment["SPRY_TLS_PORT"])},
            "aggregateBytesPerSecond": int(environment["AGGREGATE_BYTES_PER_SECOND"]),
            "maxBytes": int(environment["ROOM_STORAGE_BYTES"]),
            "minFreeBytes": int(environment["ROOM_MIN_FREE_BYTES"]),
            "maxRooms": int(environment["ROOM_MAX_ROOMS"]),
            "origins": [s.strip() for s in environment["ALLOWED_ORIGINS"].split(",") if s.strip()],
            "deskPort": 3745, "spryPort": 3744, "shelterPort": 7447,
        }
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Incomplete managed Compose settings.") from error
    return [key for key, value in expected.items()
            if type(saved.get(key)) is not type(value) or saved[key] != value]

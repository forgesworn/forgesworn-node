"""Select the Compose files for a saved node profile."""

from pathlib import Path


def read_env(path):
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
    return values


def check_git_service(values, service):
    """Check the rendered settings, including local Compose overrides."""
    expected = {
        "NGIT_PRIVATE_MODE": "true", "NGIT_BIND_ADDRESS": "127.0.0.1:7334",
        "NGIT_PRIVATE_MEMBERS": values.get("GIT_PRIVATE_MEMBERS"),
        "NGIT_PRIVATE_PUBLIC_ORIGIN": "https://" + values.get("GIT_HOST", ""),
        "NGIT_GRASP06_ENABLE": "false", "NGIT_SYNC_PLUS_ENABLED": "false",
        "NGIT_MIRROR_MODE": "off", "NGIT_BLOSSOM_ENABLED": "false",
    }
    environment = service.get("environment", {})
    if not values.get("GIT_HOST") or not values.get("GIT_PRIVATE_MEMBERS"):
        raise ValueError("Run setup --git to configure a Git hostname and members")
    if any(environment.get(k) != v for k, v in expected.items()):
        raise ValueError("Git settings differ from the saved private profile. Check shell and Compose overrides.")
    if not service.get("image") or service.get("pull_policy") != "never" or service.get("ports"):
        raise ValueError("The Git overlay requires a local image and no published ports")


def compose_command(root, values):
    command = ["docker", "compose", "--env-file", ".env"]
    overlays = []
    if values.get("ROOM_BUNDLE_SHA256"):
        overlays.append("compose.rooms.yaml")
    if values.get("ROOM_LINK_HOME") == "true":
        if not overlays:
            raise ValueError("The Link home gateway requires managed KithMoot rooms.")
        overlays.append("compose.link-home.yaml")
    if (values.get("FRAY_RELAY") or values.get("WINTER_GRID_RELAY")) == "true":
        overlays.append("compose.winter-grid.yaml")
    if values.get("GIT_NODE") == "true":
        overlays.append("compose.git.yaml")

    # With explicit files, Compose no longer loads the local override itself.
    if overlays:
        files = ["compose.yaml", *overlays]
        if (root / "compose.override.yaml").is_file():
            files.append("compose.override.yaml")
        for file in files:
            command.extend(("-f", file))
    return command


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    try:
        print(" ".join(compose_command(root, read_env(root / ".env"))))
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))

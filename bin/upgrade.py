"""Adopt published image defaults from this checkout. Preview unless --apply is given."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from compose_profile import check_git_service, compose_command, read_env
from node_files import publish
from operation_lock import node_operation

ROOT = Path(__file__).resolve().parents[1]
# Only exact historical defaults qualify. Never infer ownership from a registry prefix.
# Only the earliest pin lacks the probe. Later defaults can still start
# while the operator prepares a store backup for the schema change.
WOK_WITHOUT_PROBE = "ghcr.io/forgesworn/wok@sha256:ba6ac8f8999f963c6d9b85e300e66da129e3a9903f1bbb8c932dbbfb5574eb48"
OLD_DEFAULTS = {
    "WOK_IMAGE": {
        WOK_WITHOUT_PROBE,
        "ghcr.io/forgesworn/wok@sha256:524f7ec7f8dd30d5d508b747a75036f28a1f19deb22186a25821e477df1e220a",
    },
    "SPRY_IMAGE": {"ghcr.io/forgesworn/spry-standalone@sha256:" + digest for digest in (
        "2fdf9faac59cb4fde7cc22952ff7568ba99bb7866bb53b8fe9fc74a91344a61c",
        "5e51b88000946555d659953803228f996b90c41de50648f2114383a99eff7eab",
        "998e09da50a887319cd8992b0bd70c7ae9a42abbaca350ea1eae9e41c9866430",
        "b5f004b0b796c8fc9937cc71e46f5279b3cf2178d25db1be844d6fb6fda864a2",
        "ee85fe0a70eb28a1cbb2b5d06f1aa93357ea2baa0690d664bb0a02850c4c68c1",
        "0098757197b5ff404e415f4e7acaa0c4b09cf73c153d8384ca9d636bee75c5f0",
    )},
    "WILDBLOOM_IMAGE": {"ghcr.io/forgesworn/wildbloom-node:0.3.5-b9a7cf4-2"},
}


def image_changes(values, defaults):
    managed = bool(values.get("ROOM_BUNDLE_SHA256"))
    return {key: defaults[key] for key, old in OLD_DEFAULTS.items()
            if (not managed or key == "WILDBLOOM_IMAGE") and values.get(key) in old
            and values[key] != defaults[key]}


def update_lines(text, changes):
    for key, value in changes.items():
        if len(re.findall(rf"^\s*(?:export\s+)?{key}\s*=", text, re.M)) != 1:
            raise ValueError(f"Use one plain {key} line in .env before upgrading.")
        text, count = re.subn(rf"^{key}=[^\r\n]*", f"{key}={value}", text, flags=re.M)
        if count != 1:
            raise ValueError(f"Expected {key} in .env.")
    return text


def check_fallbacks(root, services):
    environment = services.get("gateway", {}).get("environment", {})
    providers = environment.get("FRAY_RELAY_FALLBACKS")
    if providers:
        subprocess.run(["sh", root / "winter-grid/40-fray-fallbacks.sh", "--check"], check=True,
                       env={"PATH": os.environ["PATH"], "PUBLIC_HOST": environment["PUBLIC_HOST"],
                            "FRAY_RELAY_FALLBACKS": providers}, timeout=5)


def check_up(root):
    values = read_env(root / ".env")
    if not values.get("ROOM_BUNDLE_SHA256") and os.getenv("WOK_IMAGE", values.get("WOK_IMAGE")) == WOK_WITHOUT_PROBE:
        raise ValueError("This Wok image predates the health probe. Review ./bin/forgesworn-node upgrade first.")
    git = values.get("GIT_NODE") == "true"
    if git or (values.get("FRAY_RELAY") or values.get("WINTER_GRID_RELAY")) == "true":
        result = subprocess.run([*compose_command(root, values), "config", "--format", "json"],
                                cwd=root, check=True, stdout=subprocess.PIPE, timeout=30)
        services = json.loads(result.stdout)["services"]
        check_fallbacks(root, services)
        if git:
            check_git_service(values, services.get("git", {}))


def upgrade(root, apply):
    path = root / ".env"
    with node_operation(root) as lock:
        if not path.is_file() or path.is_symlink():
            raise ValueError("Run upgrade from a configured installation with a regular .env file.")
        if (root / "state/tls/.restart-pending").exists():
            raise ValueError("Finish certificate maintenance before upgrading.")
        original = path.read_bytes().decode()
        values = read_env(path)
        defaults = read_env(root / ".env.example")
        changes = image_changes(values, defaults)
        compose = compose_command(root, values)

        def run(*args, overrides=None, capture=True, timeout=30):
            return subprocess.run(args, check=True, text=True, cwd=root, timeout=timeout,
                                  env={**os.environ, **(overrides or {})}, pass_fds=(lock,),
                                  stdout=subprocess.PIPE if capture else None).stdout

        def layout(overrides=None):
            return json.loads(run(*compose, "config", "--format", "json", overrides=overrides))["services"]

        current = layout()
        for key in OLD_DEFAULTS:
            service = key.split("_")[0].lower()
            if service not in current or (service == "spry" and values.get("ROOM_BUNDLE_SHA256")):
                continue
            if key in changes:
                if key in os.environ or current[service]["image"] != values[key]:
                    raise ValueError(f"Resolve the shell or Compose override for {key} before upgrading.")
                print(f"{key}: {values[key]} -> {changes[key]}")
            elif current[service]["image"] != defaults[key]:
                print(f"{key}: keeping operator image")
        if "WOK_IMAGE" in changes:
            print("Wok 0.10.0 migrates the store to schema 6 on startup. Keep a checked offline "
                  "backup of the complete volume and configuration for rollback.")
        candidate = update_lines(original, changes)
        services = layout(changes) if changes else current
        check_fallbacks(root, services)
        if values.get("GIT_NODE") == "true":
            check_git_service(values, services.get("git", {}))
        for key, image in changes.items():
            if services[key.split("_")[0].lower()]["image"] != image:
                raise ValueError(f"Compose did not select the replacement {key}.")
        if not apply:
            if not changes:
                print("No old default image pins to replace in .env.")
            print("Preview only. Run upgrade --apply between calls to check images and reconcile running services.")
            return
        # Pull before replacing any files or interrupting services. Locally built
        # managed bundles and custom images marked 'never' must stay local.
        pull = []
        for name, spec in services.items():
            if spec.get("pull_policy") == "never":
                run("docker", "image", "inspect", "--format", "{{.Id}}", spec["image"])
            else:
                pull.append(name)
        if pull:
            run(*compose, "pull", "--policy", "missing", *pull, overrides=changes, capture=False, timeout=900)
        if "wok" in services:
            wok = services["wok"]
            if "probe" in wok.get("healthcheck", {}).get("test", []):
                usage = run("docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/data",
                            "--pull", "never", "--entrypoint", "/usr/local/bin/wokd", wok["image"], "--help")
                if "wokd probe --config" not in usage:
                    raise ValueError("Wok lacks the configured probe. Choose a compatible WOK_IMAGE.")
        running = sorted(set(run(*compose, "ps", "--status", "running", "--services").split()) & services.keys())
        if path.read_bytes().decode() != original:
            raise RuntimeError(".env changed during preflight. Review the changes and retry.")
        if changes:
            backup = root / "backup"
            backup.mkdir(mode=0o700, exist_ok=True)
            publish(backup / "pre-upgrade.env", original)
            publish(path, candidate)
            print("Updated .env. The previous settings are in backup/pre-upgrade.env.")
        if running:
            # A failed start may leave mixed versions. Do not silently downgrade
            # a store opened by the new binary or restart deliberately stopped services.
            run(*compose, "up", "-d", "--no-deps", "--pull", "never", "--wait", "--wait-timeout", "180", *running,
                capture=False, timeout=240)
            print("Running services reconciled. Run verify and check your clients.")
        else:
            print("No running services. Run up when ready.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="preflight images, update .env and reconcile running services")
    parser.add_argument("--check-up", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.check_up:
            check_up(ROOT)
        else:
            upgrade(ROOT, args.apply)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        action = "Startup check failed" if args.check_up else "Upgrade incomplete"
        sys.exit(f"{action}: {error}\nCheck .env and service status before retrying.")

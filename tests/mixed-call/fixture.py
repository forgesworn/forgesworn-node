#!/usr/bin/env python3
"""Exercise mixed clients or two simultaneous browser calls through one disposable Link home node."""
import argparse
import hashlib
import os
from pathlib import Path
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
ADAPTER = "6a985a75cec1736372a78281d962a5b421434df695a723f04fd2b75ef64c83a0"
APK = "7a121e81618bf9015a5ef258db7126541fadeced5d10886108f8a5f73b10446c"


def verified(path, digest):
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Digest mismatch for {path.name}")
    return path.resolve()


def main():
    def interrupted(number, frame):
        raise SystemExit(128 + number)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupted)
    parser = argparse.ArgumentParser(description=__doc__)
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument("--two-rooms", action="store_true", help="Run ten web clients on this host")
    scenarios.add_argument("--ordinary-only", action="store_true", help="Run one short desktop interruption in a fresh five-client room")
    scenarios.add_argument("--expiry-only", action="store_true", help="In a fresh room, take only desktop offline before renewal until all four selected TURN credentials expire")
    parser.add_argument("--m4", help="SSH host alias for the emulator Mac")
    parser.add_argument("--android-port", type=int, default=5592)
    parser.add_argument("--kithmoot", required=True, type=Path, help="KithMoot checkout containing tag v0.1.194")
    parser.add_argument("--kithmoot-revision", default="v0.1.194",
                        help="Client tag or commit to build (default: v0.1.194)")
    parser.add_argument("--relay", required=True, type=Path, help="e589d449 Link relay ELF for Linux ARM64")
    parser.add_argument("--adapter-package", required=True, type=Path)
    parser.add_argument("--apk", type=Path)
    args = parser.parse_args()
    if not args.two_rooms:
        if not args.m4 or args.m4.startswith("-") or not args.apk:
            parser.error("The mixed-client run requires --m4 and --apk")
        if not 5554 <= args.android_port <= 5682 or args.android_port % 2:
            parser.error("Specify an even emulator port in 5554–5682")
        apk = verified(args.apk, APK)
    adapter = verified(args.adapter_package, ADAPTER)
    kith = args.kithmoot.resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(kith), "rev-parse", "--verify", "--end-of-options", args.kithmoot_revision + "^{commit}"],
        text=True).strip()
    print(f"Building KithMoot client {revision}", flush=True)
    relay = args.relay.resolve(strict=True)
    token = "fsn-mixed-" + uuid.uuid4().hex[:12]
    remote = "/tmp/" + token
    port = str(args.android_port)
    serial = "emulator-" + port
    image = "fsn-test/mixed-call:" + token
    label = "label=fsn-call=" + token
    with tempfile.TemporaryDirectory(prefix=token + "-") as temporary:
        lab = Path(temporary).resolve()
        env = dict(os.environ, KITHMOOT_CHECKOUT=str(kith), CALL_LAB=str(lab),
                   CALL_LAB_ID=token, CALL_AVD=token, CALL_SERIAL=serial,
                   CALL_TWO_ROOMS="1" if args.two_rooms else "0")
        env["CALL_ORDINARY_ONLY"] = "1" if args.ordinary_only else "0"
        env["CALL_EXPIRY_ONLY"] = "1" if args.expiry_only else "0"
        ssh_socket = str(lab / "ssh")
        ssh_options = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3")
        remote_attempted = False
        # macOS SSH ControlPath length is limited. Prefer /tmp to a deep TMPDIR.
        if not args.two_rooms and len(ssh_socket.encode()) > 96:
            parser.error("Use TMPDIR=/tmp for a short SSH control socket path")

        def run(*command, **options):
            return subprocess.run(command, check=True, env=env, **options)

        def remote_emulator(action):
            with (HERE / "emulator.sh").open("rb") as script:
                timeout = {"boot": 260, "configure": 120, "clean": 60}[action]
                run("ssh", *ssh_options, args.m4, shlex.join(["sh", "-s", "--", action, remote, token, port]),
                    stdin=script, timeout=timeout)

        def cleanup_docker(ls_args, rm_args):
            ids = run("docker", *ls_args, "--filter", label, capture_output=True, text=True).stdout.split()
            if ids:
                run("docker", *rm_args, *ids, stdout=subprocess.DEVNULL)

        try:
            for file in ("front.conf", "leaf-extensions.conf", "browser.mjs"):
                shutil.copy(HERE / file, lab / file)
            artifacts = lab / "artifacts"
            artifacts.mkdir()
            (lab / "provision").mkdir()
            run("tar", "-xzf", str(adapter), "-C", str(lab),
                "forgesworn-room-link-linux-aarch64/forgesworn-room-link")
            shutil.copy2(lab / "forgesworn-room-link-linux-aarch64/forgesworn-room-link", artifacts)
            shutil.copy2(relay, artifacts / "link-relay")
            with (HERE / "Dockerfile").open("rb") as source:
                run("docker", "build", "-t", image, "-", stdin=source)
            checkout = lab / "kithmoot"
            checkout.mkdir()
            with tempfile.TemporaryFile() as archive:
                run("git", "-C", str(kith), "archive", revision, stdout=archive)
                archive.seek(0)
                run("tar", "-x", "-C", str(checkout), stdin=archive)
            env["KITHMOOT_CHECKOUT"] = str(checkout)
            run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=checkout)
            if not args.two_rooms:
                run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=checkout / "desktop")
                run("npm", "run", "setup", cwd=checkout / "desktop")
            run("node", "scripts/prepare-camera-vision.mjs", cwd=checkout)
            run("npm", "run", "build:lib", cwd=checkout)
            vite = [str(checkout / "node_modules/.bin/vite"), "build", "--config", "app/vite.config.ts"]
            run(*vite, cwd=checkout)
            shutil.copytree(checkout / "app/dist", lab / "app-site")
            if not args.two_rooms:
                run("env", "VITE_DESKTOP=true", *vite, cwd=checkout)
            run("sh", str(HERE / "start-node.sh"), cwd=lab)
            env["CALL_BROWSER_ENDPOINT"] = (lab / "browser-endpoint").read_text().strip()
            if args.two_rooms:
                run("node", str(HERE / "two-rooms.mjs"), cwd=lab)
                return
            remote_attempted = True
            remote_emulator("boot")
            run("ssh", *ssh_options, args.m4, shlex.join(["mkdir", remote + "/cert"]), timeout=30)
            for src, target in ((apk, "app.apk"), (HERE / "configure-emulator.sh", "configure-emulator.sh"),
                                (lab / "cert/ca.crt", "cert/ca.crt")):
                run("scp", *ssh_options, "-q", str(src), args.m4 + ":" + remote + "/" + target, timeout=90)
            run("ssh", *ssh_options, "-o", "ExitOnForwardFailure=yes", "-M", "-S", ssh_socket, "-fNT",
                "-R", "127.0.0.1:19443:127.0.0.1:19443", args.m4, timeout=30)
            remote_emulator("configure")
            bridge = lab / "remote-adb"
            bridge.write_text(
                "#!/usr/bin/env python3\nimport os, shlex, sys\n"
                f"base = {['ssh', *ssh_options, '-S', ssh_socket, args.m4]!r}\n"
                "command = '\"${ANDROID_HOME:-$HOME/Library/Android/sdk}/platform-tools/adb\" ' + shlex.join(sys.argv[1:])\n"
                "os.execvp('ssh', base + [command])\n"
            )
            bridge.chmod(0o700)
            run("node", str(HERE / "run.mjs"), cwd=lab)
        finally:
            failures = []
            def clean(action):
                try:
                    action()
                except (OSError, subprocess.SubprocessError) as exc:
                    failures.append(str(exc))
            if remote_attempted:
                clean(lambda: remote_emulator("clean"))
            if Path(ssh_socket).exists():
                clean(lambda: run("ssh", *ssh_options, "-S", ssh_socket, "-O", "exit", args.m4, timeout=20))
            clean(lambda: cleanup_docker(["ps", "-aq"], ["rm", "-f"]))
            clean(lambda: cleanup_docker(["network", "ls", "-q"], ["network", "rm"]))
            if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0:
                clean(lambda: run("docker", "image", "rm", image))
            if failures:
                raise RuntimeError(f"Check cleanup for {token}: " + " / ".join(failures))


if __name__ == "__main__":
    main()

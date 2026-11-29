#!/usr/bin/env python3
"""Exercise mixed clients or two simultaneous browser calls through one disposable Link home node."""
import argparse
import hashlib
import json
import os
import plistlib
from pathlib import Path
import shlex
import signal
import shutil
import subprocess
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
ADAPTER = "6a985a75cec1736372a78281d962a5b421434df695a723f04fd2b75ef64c83a0"
DESKTOP_ZIP = "f8d4daa3d1e267f3eba5e2f8e499a644f6baa9a1701a78375fce89a34d0aca9f"
DESKTOP_VERSION = "0.1.195"
DRIVER_COMMIT = "c5bb203cc226c038f45760928a4caca42e44923b"
WEB_TREE = "5c6e7b3693657e22971da6b9335f82978f2459561d7834a8e1b69a97f14e1593"
APK = "7a121e81618bf9015a5ef258db7126541fadeced5d10886108f8a5f73b10446c"


def file_digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.digest()


def verified(path, digest):
    if file_digest(path).hex() != digest:
        raise ValueError(f"Digest mismatch for {path.name}")
    return path.resolve()


def release_asset(path, directory, repo, tag, name, digest):
    if path is None:
        path = directory / name
        url = f"https://github.com/forgesworn/{repo}/releases/download/{tag}/{name}"
        subprocess.run(["curl", "--fail", "--location", "--silent", "--show-error",
                        "--retry", "2", "--max-time", "300", "--output", str(path), url], check=True)
    return verified(path, digest)


def verify_web(directory):
    digest = hashlib.sha256()
    count = 0
    for file in sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).as_posix()):
        if file.is_symlink() or not (file.is_file() or file.is_dir()):
            raise ValueError("Shipped web tree must contain only regular files and directories")
        if file.is_file():
            digest.update(file.relative_to(directory).as_posix().encode() + b"\0" + file_digest(file))
            count += 1
    if digest.hexdigest() != WEB_TREE:
        raise ValueError(f"Shipped web tree differs from the pinned {DESKTOP_VERSION} deployment")
    print(json.dumps({"stage": "shipped-web", "version": DESKTOP_VERSION, "files": count,
                      "sha256": WEB_TREE}), flush=True)


def prepare_desktop(archive, directory):
    subprocess.run(["ditto", "-x", "-k", str(archive), str(directory)], check=True)
    bundle = directory / "KithMoot.app"
    with (bundle / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info["CFBundleShortVersionString"] != DESKTOP_VERSION:
        raise ValueError("Unexpected packaged desktop version")
    requirement = ('identifier "dev.forgesworn.kithmoot.desktop" and anchor apple generic '
                   'and certificate 1[field.1.2.840.113635.100.6.2.6] exists '
                   'and certificate leaf[field.1.2.840.113635.100.6.1.13] exists')
    subprocess.run(["codesign", "--verify", "--deep", "--strict", "-R=" + requirement, str(bundle)], check=True)
    asar = file_digest(bundle / "Contents/Resources/app.asar").hex()
    print(json.dumps({"stage": "shipped-desktop", "version": DESKTOP_VERSION, "developerIdApplication": True,
                      "archiveSha256": DESKTOP_ZIP, "asarSha256": asar}), flush=True)
    return bundle / "Contents/MacOS" / info["CFBundleExecutable"]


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
    scenarios.add_argument("--rotation-only", action="store_true", help="Rotate the active room's TLS certificate")
    parser.add_argument("--m4", help="SSH host alias for the emulator Mac")
    parser.add_argument("--android-port", type=int, default=5592)
    parser.add_argument("--kithmoot", required=True, type=Path, help="KithMoot checkout containing the tagged test-driver dependencies")
    parser.add_argument("--kithmoot-revision", help="Explicitly build candidate clients from this revision instead of exercising shipped clients")
    parser.add_argument("--relay", required=True, type=Path, help="e589d449 Link relay ELF for Linux ARM64")
    parser.add_argument("--adapter-package", type=Path, help="Local RC5 Linux ARM64 archive (default: download verified RC5)")
    parser.add_argument("--desktop-zip", type=Path, help="Local signed macOS ARM64 0.1.195 ZIP (default: download verified release)")
    parser.add_argument("--shipped-web", type=Path, help="Complete j/ directory from the immutable 0.1.195 web deployment")
    parser.add_argument("--apk", type=Path, help="Local signed Android 0.6.191 APK (default: download verified release)")
    args = parser.parse_args()
    if not args.two_rooms:
        if not args.m4 or args.m4.startswith("-"):
            parser.error("The mixed-client run requires --m4")
        if not 5554 <= args.android_port <= 5682 or args.android_port % 2:
            parser.error("Specify an even emulator port in 5554–5682")
    shipped = not (args.two_rooms or args.kithmoot_revision)
    if not shipped and (args.shipped_web or args.desktop_zip):
        parser.error("--shipped-web and --desktop-zip are only for the shipped trial")
    if args.rotation_only and not shipped:
        parser.error("The rotation trial uses the shipped clients")
    with tempfile.TemporaryDirectory(prefix="fsn-call-releases-") as temporary:
        directory = Path(temporary).resolve()
        if not args.two_rooms:
            args.apk = release_asset(args.apk, directory, "kithmoot-android", "v0.6.191",
                                     "kithmoot-0.6.191-production.apk", APK)
            print(json.dumps({"stage": "android-package", "version": "0.6.191", "sha256": APK}), flush=True)
        adapter = release_asset(args.adapter_package, directory, "forgesworn-node", "v0.1.0-rc.5",
                                "forgesworn-room-link-linux-aarch64.tar.gz", ADAPTER)
        print(json.dumps({"stage": "adapter-package", "release": "v0.1.0-rc.5", "sha256": ADAPTER}), flush=True)
        desktop = None
        if shipped:
            archive = release_asset(args.desktop_zip, directory, "kithmoot", "v" + DESKTOP_VERSION,
                                    f"KithMoot-{DESKTOP_VERSION}-mac-arm64.zip", DESKTOP_ZIP)
            desktop = prepare_desktop(archive, directory)
            web = directory / "site"
            if args.shipped_web:
                shutil.copytree(args.shipped_web, web, symlinks=True)
            else:
                from shipped_web import stage_web
                stage_web(web, args.kithmoot.resolve())
            verify_web(web)
            args.shipped_web = web
        choices = [name for name, selected in (("ordinary", args.ordinary_only), ("expiry", args.expiry_only),
                                               ("rotation", args.rotation_only), ("two-rooms", args.two_rooms)) if selected]
        if not choices:
            choices = ["ordinary", "expiry"] if shipped else ["combined"]
        failures = []
        for choice in choices:
            try:
                run_room(args, adapter, desktop, choice)
            except subprocess.CalledProcessError as error:
                if error.cmd[0] != "node" or error.cmd[-1] != str(HERE / "run.mjs"):
                    raise
                failures.append(choice)
        if failures:
            raise SystemExit("Trial failed: " + ", ".join(failures))


def run_room(args, adapter, desktop, choice):
    kith = args.kithmoot.resolve()
    ref = args.kithmoot_revision or ("v" + DESKTOP_VERSION if desktop else "v0.1.194")
    revision = subprocess.check_output(
        ["git", "-C", str(kith), "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
        text=True).strip()
    if desktop and revision != DRIVER_COMMIT:
        raise ValueError("Unexpected KithMoot 0.1.195 driver revision")
    print(json.dumps({"stage": "fixture-room", "scenario": choice, "driverRevision": revision,
                      "sourceBuild": not bool(desktop)}), flush=True)
    relay = args.relay.resolve(strict=True)
    print(json.dumps({"stage": "link-relay-executable", "sha256": file_digest(relay).hex()}), flush=True)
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
        env["CALL_ORDINARY_ONLY"] = "1" if choice == "ordinary" else "0"
        env["CALL_EXPIRY_ONLY"] = "1" if choice == "expiry" else "0"
        env["CALL_ROTATION_ONLY"] = "1" if choice == "rotation" else "0"
        if desktop:
            env["CALL_SIGNED_DESKTOP"] = str(desktop)
        else:
            env.pop("CALL_SIGNED_DESKTOP", None)
        ssh_socket = str(lab / "ssh")
        ssh_options = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3")
        remote_attempted = False
        # macOS SSH ControlPath length is limited. Prefer /tmp to a deep TMPDIR.
        if not args.two_rooms and len(ssh_socket.encode()) > 96:
            raise ValueError("Use TMPDIR=/tmp for a short SSH control socket path")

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
                driver_files = ["package.json", "package-lock.json", "packages/context/package.json",
                                "packages/context-tools/package.json", "test/ws-relay.mjs"] if desktop else []
                run("git", "-C", str(kith), "archive", revision, *driver_files, stdout=archive)
                archive.seek(0)
                run("tar", "-x", "-C", str(checkout), stdin=archive)
            env["KITHMOOT_CHECKOUT"] = str(checkout)
            run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=checkout)
            if desktop:
                (lab / "app-site").symlink_to(args.shipped_web, target_is_directory=True)
            else:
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
            for src, target in ((args.apk, "app.apk"), (HERE / "configure-emulator.sh", "configure-emulator.sh"),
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
            clean(lambda: cleanup_docker(["volume", "ls", "-q"], ["volume", "rm"]))
            clean(lambda: cleanup_docker(["network", "ls", "-q"], ["network", "rm"]))
            if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0:
                clean(lambda: run("docker", "image", "rm", image))
            if failures:
                raise RuntimeError(f"Check cleanup for {token}: " + " / ".join(failures))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Exercise mixed clients or two simultaneous browser calls through one disposable Link home node."""
import argparse
import hashlib
import json
import os
import plistlib
import re
from pathlib import Path
import shlex
import signal
import shutil
import subprocess
import tempfile
import uuid

from android_release import AndroidRelease, DEFAULT_RELEASE, RELEASES as ANDROID_RELEASES, verify_apk
from client_release import ClientRelease, published_releases

HERE = Path(__file__).resolve().parent
ADAPTER = "6a985a75cec1736372a78281d962a5b421434df695a723f04fd2b75ef64c83a0"
LINK_RELAY_REVISION = "e589d44905fb6c9af6174e17a6cea4cb794952b4"


def build_relay(checkout, destination):
    source = destination / "link-source"
    source.mkdir()
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", checkout, "archive", LINK_RELAY_REVISION], stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["tar", "-xf", "-", "-C", source], stdin=archive, check=True)
    subprocess.run(["cargo", "zigbuild", "--locked", "--release", "--target", "aarch64-unknown-linux-gnu.2.34",
                    "-p", "link-relay", "-j", "3"], cwd=source, check=True)
    return source / "target/aarch64-unknown-linux-gnu/release/link-relay"


def gpu_receipt(summary):
    rows = {line.strip()[5:].strip() for line in summary.splitlines() if line.lstrip().startswith("GLES:")}
    receipt = {"stage": "android-gpu", "requested": "host", "probe": "SurfaceFlinger GLES",
               "passed": False, "rendererRows": len(rows)}
    if len(rows) != 1:
        return {**receipt, "result": "missing-or-ambiguous"}
    row = rows.pop()
    # SurfaceFlinger prints GL_VENDOR, GL_RENDERER, GL_VERSION. Do not
    # accept an Apple name in the vendor or driver version as a GPU device.
    _, separator, remainder = row.partition(",")
    renderer = re.split(r",\s*OpenGL ES\b", remainder, flags=re.IGNORECASE)[0]
    software = re.search(r"swiftshader|llvmpipe|lavapipe|softpipe|software|swrast|swangle|\bcpu\b", row, re.IGNORECASE)
    if software:
        return {**receipt, "result": "software", "backend": software[0].lower()}
    model = re.search(r"\bApple M[1-9][0-9]*(?: (?:Pro|Max|Ultra))?\b", renderer, re.IGNORECASE)
    if not separator or not model:
        return {**receipt, "result": "unverified-renderer"}
    return {**receipt, "passed": True, "result": "apple-hardware", "gpu": model[0],
            "metalReported": bool(re.search(r"\bmetal\b", row, re.IGNORECASE))}


def verify_host_gpu(adb, serial, name):
    if not re.fullmatch(r"emulator-[0-9]+", serial) or not re.fullmatch(r"fsn-mixed-[a-f0-9]{12}", name):
        raise RuntimeError("Expected the owned local emulator for the host GPU probe")
    base = [str(adb), "-s", serial]
    owner = subprocess.run([*base, "emu", "avd", "name"], capture_output=True, text=True, timeout=8, check=True)
    if owner.stdout.splitlines()[:1] != [name]:
        raise RuntimeError("Host GPU probe did not find the owned AVD on the requested serial")
    # Read the renderer line only. Other SurfaceFlinger output can name layers.
    try:
        probe = subprocess.run([*base, "shell", "dumpsys SurfaceFlinger | grep -E '^[[:space:]]*GLES:'"],
                               capture_output=True, text=True, timeout=12)
        receipt = gpu_receipt(probe.stdout if probe.returncode == 0 else "")
    except subprocess.TimeoutExpired:
        receipt = {**gpu_receipt(""), "result": "probe-timeout"}
    print(json.dumps(receipt), flush=True)
    if not receipt["passed"]:
        raise RuntimeError("The owned guest did not report a verified Apple hardware GLES renderer")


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


def web_fingerprint(directory):
    digest = hashlib.sha256()
    count = 0
    for file in sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).as_posix()):
        if file.is_symlink() or not (file.is_file() or file.is_dir()):
            raise ValueError("Shipped web tree must contain only regular files and directories")
        if file.is_file():
            digest.update(file.relative_to(directory).as_posix().encode() + b"\0" + file_digest(file))
            count += 1
    return count, digest.hexdigest()


def verify_web(directory, release, kind):
    count, digest = web_fingerprint(directory)
    verified(directory / "sw.js", release.worker_sha256)
    if count != release.web_files or digest != release.web_sha256:
        raise ValueError(f"Shipped web tree differs from the pinned {release.version} deployment")
    print(json.dumps({"stage": kind + "-web", "version": release.version, "files": count,
                      "sha256": release.web_sha256}), flush=True)


def prepare_desktop(archive, directory, release, kind):
    subprocess.run(["ditto", "-x", "-k", str(archive), str(directory)], check=True)
    bundle = directory / "KithMoot.app"
    with (bundle / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info["CFBundleShortVersionString"] != release.version:
        raise ValueError("Unexpected packaged desktop version")
    requirement = ('identifier "dev.forgesworn.kithmoot.desktop" and anchor apple generic '
                   'and certificate 1[field.1.2.840.113635.100.6.2.6] exists '
                   'and certificate leaf[field.1.2.840.113635.100.6.1.13] exists')
    subprocess.run(["codesign", "--verify", "--deep", "--strict", "-R=" + requirement, str(bundle)], check=True)
    asar = file_digest(bundle / "Contents/Resources/app.asar").hex()
    print(json.dumps({"stage": kind + "-desktop", "version": release.version, "developerIdApplication": True,
                      "archiveSha256": release.desktop_sha256, "asarSha256": asar}), flush=True)
    return bundle / "Contents/MacOS" / info["CFBundleExecutable"]


def driver_revision(args, release):
    if release:
        ref = release.driver_commit if args.candidate_release else release.tag
    else:
        ref = args.kithmoot_revision or "v0.1.194"
    revision = subprocess.check_output(
        ["git", "-C", str(args.kithmoot), "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
        text=True).strip()
    if release and revision != release.driver_commit:
        raise ValueError(f"Unexpected KithMoot {release.version} driver revision")
    return revision


def main():
    def interrupted(number, frame):
        raise SystemExit(128 + number)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupted)
    parser = argparse.ArgumentParser(description=__doc__)
    releases = published_releases()
    latest = next(reversed(releases))
    clients = parser.add_mutually_exclusive_group()
    clients.add_argument("--client-release", choices=releases, help=f"Published client release (default: {latest})")
    clients.add_argument("--candidate-release", type=Path, help="Trusted local release record for a signed, staged candidate")
    clients.add_argument("--kithmoot-revision", help="Build source clients at the specified revision")
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument("--browser-smoke", action="store_true", help="Run one two-browser Link call, guarded renewal and room closure")
    scenarios.add_argument("--two-rooms", action="store_true", help="Run ten web clients on this host")
    scenarios.add_argument("--ordinary-only", action="store_true", help="Run one short desktop interruption in a fresh five-client room")
    scenarios.add_argument("--expiry-only", action="store_true", help="In a fresh room, take only desktop offline before renewal until all four selected TURN credentials expire")
    scenarios.add_argument("--rotation-only", action="store_true", help="Rotate the active room's TLS certificate")
    scenarios.add_argument("--handoff-only", action="store_true", help="Switch the M4 Android emulator from Wi-Fi to mobile and back during one five-client call")
    parser.add_argument("--observe-android-audio", action="store_true",
                        help="Include emulator input HAL and signed recorder counts during the ordinary outage")
    emulator = parser.add_mutually_exclusive_group()
    emulator.add_argument("--m4", help="SSH host alias for the emulator Mac")
    emulator.add_argument("--local-emulator", action="store_true",
                          help="Run the disposable Android AVD on the coordinator Mac")
    parser.add_argument("--host-gpu", action="store_true",
                        help="Use and verify the local Apple hardware GPU in the disposable Android AVD")
    parser.add_argument("--android-port", type=int, default=5592)
    parser.add_argument("--kithmoot", required=True, type=Path, help="KithMoot checkout containing the tagged test-driver dependencies")
    relay_options = parser.add_mutually_exclusive_group(required=True)
    relay_options.add_argument("--relay", type=Path, help="e589d449 Link relay ELF for Linux ARM64")
    relay_options.add_argument("--link", type=Path, help="ForgeSworn Link checkout from which to build the pinned relay")
    parser.add_argument("--adapter-package", type=Path, help="Local RC5 Linux ARM64 archive (default: download verified RC5)")
    parser.add_argument("--desktop-zip", type=Path, help="Local signed macOS ARM64 ZIP (default: download verified release)")
    parser.add_argument("--shipped-web", type=Path, help="Complete j/ directory from the selected web deployment")
    parser.add_argument("--android-input", choices=("wav", "framework"), default="wav",
                        help="Ordinary/handoff speech source. Framework routes a UID-filtered API 35 test mix to the signed client's AudioRecord.")
    parser.add_argument("--grpc-speaker", action="store_true",
                        help="Measure local framework trials at the emulator's authenticated streamAudio endpoint (requires grpcurl)")
    parser.add_argument("--skip-console-diagnostic", action="store_true",
                        help="Omit the parallel console recorder when measuring the authenticated gRPC speaker")
    parser.add_argument("--widen-framework-speaker-ring", action="store_true",
                        help="Use the digest-checked eight-period multiplier on the framework-input emulator speaker")
    android = parser.add_mutually_exclusive_group()
    android.add_argument("--android-release", choices=sorted(p.stem for p in ANDROID_RELEASES.glob("*.json")),
                         help=f"Published Android release (default: {DEFAULT_RELEASE})")
    android.add_argument("--android-candidate", type=Path, help="Trusted local Android candidate record, requires --apk")
    parser.add_argument("--apk", type=Path, help="Local signed Android APK (default: download the selected published release)")
    args = parser.parse_args()
    if args.host_gpu and not args.local_emulator:
        parser.error("--host-gpu requires --local-emulator")
    if args.skip_console_diagnostic and not args.grpc_speaker:
        parser.error("--skip-console-diagnostic requires --grpc-speaker")
    if args.grpc_speaker:
        if not args.local_emulator or args.android_input != "framework" or not (args.ordinary_only or args.handoff_only):
            parser.error("--grpc-speaker requires --local-emulator --android-input framework and an ordinary or handoff trial")
        if not shutil.which("grpcurl"):
            parser.error("--grpc-speaker requires grpcurl on PATH")
    if args.android_input == "framework" and not (args.ordinary_only or args.handoff_only):
        parser.error("--android-input framework requires an explicit --ordinary-only or --handoff-only trial")
    if args.widen_framework_speaker_ring and args.android_input != "framework":
        parser.error("--widen-framework-speaker-ring requires --android-input framework")
    if args.observe_android_audio and not args.ordinary_only:
        parser.error("--observe-android-audio requires --ordinary-only")
    browser_only = args.browser_smoke or args.two_rooms
    if browser_only and (args.android_candidate or args.android_release or args.apk):
        parser.error("Browser-only trials do not use an Android package")
    if args.android_candidate and not args.apk:
        parser.error("--android-candidate requires --apk")
    if browser_only and (args.local_emulator or args.m4):
        scenario = "--browser-smoke" if args.browser_smoke else "--two-rooms"
        parser.error(f"{scenario} uses browser clients only")
    if not browser_only:
        if not args.local_emulator and (not args.m4 or args.m4.startswith("-")):
            parser.error("The mixed-client run requires --m4 or --local-emulator")
        if not 5554 <= args.android_port <= 5682 or args.android_port % 2:
            parser.error("Specify an even emulator port in 5554–5682")
    packaged = not (browser_only or args.kithmoot_revision)
    if not packaged and (args.shipped_web or args.desktop_zip or args.client_release or args.candidate_release):
        parser.error("Packaged release options require a mixed-client trial without a source build")
    kind = "candidate" if args.candidate_release else "shipped"
    release = None
    if args.candidate_release:
        if not args.shipped_web or not args.desktop_zip:
            parser.error("--candidate-release requires both --desktop-zip and --shipped-web")
        release = ClientRelease.read(args.candidate_release)
    elif packaged:
        release = releases[args.client_release or latest]
    revision = driver_revision(args, release)
    with tempfile.TemporaryDirectory(prefix="fsn-call-releases-") as temporary:
        directory = Path(temporary).resolve()
        if args.link:
            args.relay = build_relay(args.link.resolve(strict=True), directory)
        args.policy_jar = None
        if args.android_input == "framework":
            from audio_policy.build import build
            args.policy_jar = build(directory)
        if not browser_only:
            version = args.android_release or DEFAULT_RELEASE
            android_record = AndroidRelease.read(args.android_candidate or ANDROID_RELEASES / (version + ".json"))
            if not args.android_candidate and android_record.version != version:
                raise ValueError("Published Android release record filename and version differ")
            # Freeze the inputs for every new room, even if a local build later replaces the APK.
            if args.apk:
                args.apk = Path(shutil.copyfile(args.apk, directory / "input.apk"))
            args.apk = release_asset(args.apk, directory, "kithmoot-android", "v" + android_record.version,
                                     f"kithmoot-{android_record.version}-production.apk", android_record.apk_sha256)
            verify_apk(args.apk, android_record)
            args.apk_sha256 = android_record.apk_sha256
            print(json.dumps({"stage": "android-package", "kind": "candidate" if args.android_candidate else "published",
                              "version": android_record.version, "versionCode": android_record.version_code,
                              "applicationId": android_record.application_id, "signerSha256": android_record.signer_sha256,
                              "sha256": android_record.apk_sha256}), flush=True)
        adapter = release_asset(args.adapter_package, directory, "forgesworn-node", "v0.1.0-rc.5",
                                "forgesworn-room-link-linux-aarch64.tar.gz", ADAPTER)
        print(json.dumps({"stage": "adapter-package", "release": "v0.1.0-rc.5", "sha256": ADAPTER}), flush=True)
        desktop = None
        if release:
            archive = release_asset(args.desktop_zip, directory, "kithmoot", release.tag,
                                    f"KithMoot-{release.version}-mac-arm64.zip", release.desktop_sha256)
            desktop = prepare_desktop(archive, directory, release, kind)
            web = directory / "site"
            if args.shipped_web:
                shutil.copytree(args.shipped_web, web, symlinks=True)
            else:
                from shipped_web import stage_web
                stage_web(web, args.kithmoot.resolve(), release)
            verify_web(web, release, kind)
            args.shipped_web = web
        choices = [name for name, selected in (("ordinary", args.ordinary_only), ("expiry", args.expiry_only),
                                               ("rotation", args.rotation_only), ("handoff", args.handoff_only),
                                               ("browser-smoke", args.browser_smoke),
                                               ("two-rooms", args.two_rooms)) if selected]
        if not choices:
            choices = ["ordinary", "expiry", "rotation"] if release else ["combined"]
        failures = []
        for choice in choices:
            try:
                run_room(args, adapter, desktop, choice, revision, release)
            except subprocess.CalledProcessError as error:
                if error.cmd[0] != "node" or error.cmd[-1] != str(HERE / "run.mjs"):
                    raise
                failures.append(choice)
        if failures:
            raise SystemExit("Trial failed: " + ", ".join(failures))


def run_room(args, adapter, desktop, choice, revision, release):
    kith = args.kithmoot.resolve()
    browser_only = choice in {"browser-smoke", "two-rooms"}
    speaker_source = None
    if choice in {"ordinary", "handoff"}:
        if args.android_input == "wav":
            speaker_source = "virtual-speaker-wav"
        elif args.grpc_speaker:
            speaker_source = "emulator-grpc-stream-audio"
        else:
            speaker_source = "emulator-screenrecord"
    print(json.dumps({"stage": "fixture-room", "scenario": choice, "driverRevision": revision,
                      "sourceBuild": not bool(desktop),
                      "emulatorHost": None if browser_only else "local" if args.local_emulator else "ssh",
                      "emulatorGpuRequested": None if browser_only else "host" if args.host_gpu else "swiftshader_indirect",
                      "virtualSpeakerSource": speaker_source,
                      **({"consoleSpeakerDiagnostic": "skipped" if args.skip_console_diagnostic else "enabled"}
                         if args.grpc_speaker else {}),
                      "androidInput": args.android_input if choice in {"ordinary", "handoff"} else None}), flush=True)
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
                   CALL_LAB_ID=token, CALL_AVD=token, CALL_SERIAL=serial, CALL_M4_HOST=args.m4 or "",
                   CALL_GRPC_SPEAKER="1" if args.grpc_speaker else "0",
                   CALL_SKIP_CONSOLE_DIAGNOSTIC="1" if args.skip_console_diagnostic else "0",
                   CALL_HOST_GPU="1" if args.host_gpu else "0",
                   CALL_LOCAL_EMULATOR="1" if args.local_emulator else "0",
                   CALL_BROWSER_ONLY="1" if browser_only else "0")
        env["CALL_BROWSER_SMOKE"] = "1" if choice == "browser-smoke" else "0"
        env["CALL_ANDROID_INPUT"] = args.android_input
        env["CALL_OBSERVE_ANDROID_AUDIO"] = "1" if args.observe_android_audio else "0"
        env["CALL_ORDINARY_ONLY"] = "1" if choice == "ordinary" else "0"
        env["CALL_EXPIRY_ONLY"] = "1" if choice == "expiry" else "0"
        env["CALL_ROTATION_ONLY"] = "1" if choice == "rotation" else "0"
        env["CALL_HANDOFF_ONLY"] = "1" if choice == "handoff" else "0"
        if desktop:
            env["CALL_SIGNED_DESKTOP"] = str(desktop)
            env["CALL_CLIENT_VERSION"] = release.version
        else:
            env.pop("CALL_SIGNED_DESKTOP", None)
        ssh_socket = str(lab / "ssh")
        ssh_options = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3")
        emulator_attempted = False
        # macOS SSH ControlPath length is limited. Prefer /tmp to a deep TMPDIR.
        if args.m4 and len(ssh_socket.encode()) > 96:
            raise ValueError("Use TMPDIR=/tmp for a short SSH control socket path")

        def run(*command, **options):
            return subprocess.run(command, check=True, env=env, **options)

        def emulator(action):
            with (HERE / "emulator.sh").open("rb") as script:
                timeout = {"boot": 260, "configure": 120, "clean": 60}[action]
                arguments = ["sh", "-s", "--", action, remote, token, port]
                if action == "boot" and choice in {"ordinary", "handoff"}:
                    arguments.append("framework-audio" if args.android_input == "framework" else "synthetic-audio")
                    if args.widen_framework_speaker_ring:
                        arguments.append("wide-ring")
                if action == "configure":
                    arguments.append(args.apk_sha256)
                command = arguments if args.local_emulator else ["ssh", *ssh_options, args.m4, shlex.join(arguments)]
                run(*command, stdin=script, timeout=timeout)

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
                run("docker", "build", "--platform", "linux/arm64", "-t", image, "-", stdin=source)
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
                if not browser_only:
                    run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=checkout / "desktop")
                    run("npm", "run", "setup", cwd=checkout / "desktop")
                run("node", "scripts/prepare-camera-vision.mjs", cwd=checkout)
                run("npm", "run", "build:lib", cwd=checkout)
                vite = [str(checkout / "node_modules/.bin/vite"), "build", "--config", "app/vite.config.ts"]
                run(*vite, cwd=checkout)
                shutil.copytree(checkout / "app/dist", lab / "app-site")
                if not browser_only:
                    run("env", "VITE_DESKTOP=true", *vite, cwd=checkout)
            run("sh", str(HERE / "start-node.sh"), cwd=lab)
            env["CALL_BROWSER_ENDPOINT"] = (lab / "browser-endpoint").read_text().strip()
            if browser_only:
                driver = "browser-smoke.mjs" if choice == "browser-smoke" else "two-rooms.mjs"
                run("node", str(HERE / driver), cwd=lab, timeout=900 if choice == "browser-smoke" else None)
                return
            emulator_attempted = True
            emulator("boot")
            if args.host_gpu:
                sdk = Path(env.get("ANDROID_HOME") or Path.home() / "Library/Android/sdk")
                verify_host_gpu(sdk / "platform-tools/adb", serial, token)
            files = [(args.apk, "app.apk"), (HERE / "configure-emulator.sh", "configure-emulator.sh"),
                     (lab / "cert/ca.crt", "cert/ca.crt")]
            if args.policy_jar:
                files.append((args.policy_jar, "voice-input.jar"))
            bridge = lab / "remote-adb"
            if args.local_emulator:
                (Path(remote) / "cert").mkdir()
                for src, target in files:
                    shutil.copyfile(src, Path(remote) / target)
                sdk = Path(env.get("ANDROID_HOME") or Path.home() / "Library/Android/sdk")
                bridge.symlink_to((sdk / "platform-tools/adb").resolve(strict=True))
            else:
                run("ssh", *ssh_options, args.m4, shlex.join(["mkdir", remote + "/cert"]), timeout=30)
                for src, target in files:
                    run("scp", *ssh_options, "-q", str(src), args.m4 + ":" + remote + "/" + target, timeout=90)
                run("ssh", *ssh_options, "-o", "ExitOnForwardFailure=yes", "-M", "-S", ssh_socket, "-fNT",
                    "-R", "127.0.0.1:19443:127.0.0.1:19443", args.m4, timeout=30)
                bridge.write_text(
                    "#!/usr/bin/env python3\nimport os, shlex, sys\n"
                    f"base = {['ssh', *ssh_options, '-S', ssh_socket, args.m4]!r}\n"
                    "command = '\"${ANDROID_HOME:-$HOME/Library/Android/sdk}/platform-tools/adb\" ' + shlex.join(sys.argv[1:])\n"
                    "os.execvp('ssh', base + [command])\n"
                )
                bridge.chmod(0o700)
            emulator("configure")
            run("node", str(HERE / "run.mjs"), cwd=lab)
        finally:
            failures = []
            def clean(action):
                try:
                    action()
                except (OSError, subprocess.SubprocessError) as exc:
                    failures.append(str(exc))
            if emulator_attempted:
                clean(lambda: emulator("clean"))
            if args.m4 and Path(ssh_socket).exists():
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

#!/bin/sh
# Runs on the disposable emulator's Mac. Never select an adb device implicitly.
set -eu
ANDROID_HOME=${ANDROID_HOME:-"$HOME/Library/Android/sdk"}
export ANDROID_HOME
adb="$ANDROID_HOME/platform-tools/adb"
manager="$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager"
avd_home=${ANDROID_AVD_HOME:-"${ANDROID_USER_HOME:-$HOME/.android}/avd"}
action=$1
lab=$2
name=$3
port=$4
serial=emulator-$port
token=${name#fsn-mixed-}
case "$token" in *[!a-f0-9]*) exit 2 ;; esac
test "${#token}" -eq 12 && test "$name" = "fsn-mixed-$token" || exit 2
test "$lab" = "/tmp/$name"

avd_name() {
    "$adb" -s "$serial" emu avd name 2>/dev/null | tr -d '\r' | head -1
}

owned_process() {
    case "$1" in ''|*[!0-9]*) return 1 ;; esac
    ps -ww -p "$1" -o command= | awk -v avd="$name" -v port="$port" '
        { for (i=1; i<NF; i++) {
            if ($i == "-avd" && $(i+1) == avd) same_avd=1
            if ($i == "-port" && $(i+1) == port) same_port=1
        } }
        END { exit !(same_avd && same_port) }'
}

wait_for_exit() {
    for check in $(seq 1 "$2"); do
        owned_process "$1" || return 0
        sleep 1
    done
    ! owned_process "$1"
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

case "$action" in
    boot)
        test ! -e "$lab"
        umask 077
        mkdir "$lab"
        test ! -e "$avd_home/$name.avd" && test ! -e "$avd_home/$name.ini" || fail "AVD $name already exists"
        if "$adb" devices | awk -v serial="$serial" '$1 == serial { found=1 } END { exit !found }'; then
            fail "An ADB device already uses $serial"
        fi
        for candidate in "$port" "$((port + 1))"; do
            if lsof -nP -t -iTCP:"$candidate" -sTCP:LISTEN >/dev/null; then
                fail "Emulator port $candidate is already listening"
            fi
        done
        touch "$lab/owns-avd"
        echo no | "$manager" create avd -n "$name" -k 'system-images;android-35;default;arm64-v8a' -d pixel_6
        sed -i '' -e 's/^hw.camera.front=.*/hw.camera.front=emulated/' \
          -e 's/^hw.camera.back=.*/hw.camera.back=virtualscene/' "$avd_home/$name.avd/config.ini"
        audio_mode=${5:-}
        if [ "$audio_mode" = synthetic-audio ] || [ "${6:-}" = wide-ring ]; then
            # Both TinyalsaSink and TinyalsaSource use the guest PCM period
            # multiplier. Only change the disposable hash-pinned image clone.
            sdk_image="$ANDROID_HOME/system-images/android-35/default/arm64-v8a"
            audio_system="$lab/audio-system"
            mkdir "$audio_system"
            /bin/cp -cRp "$sdk_image/." "$audio_system/"
            python3 - "$sdk_image/system.img" "$audio_system/system.img" <<'PYTHON'
import hashlib
import mmap
import sys
from pathlib import Path

original, private = map(Path, sys.argv[1:])
if private.is_symlink() or private.samefile(original):
    raise ValueError("Expected a private copy of the emulator system image")

# Android 35 default ARM64 revision 2 stores /vendor in one logical extent
# inside system.img's GPT super partition. Pin that entire extent before
# editing its build.prop, then check the exact bytes used by the trial.
begin = 1417674752
end = begin + 103817216
stock = "4c56213ec9c58b00617b00271b5bdb1f6818caffc571b95fbe7acb96aedfc258"
trial = "5cba543405f95a65a775235cb0f5f5dea4f1689d0521991b16e1e2cedf375876"
old = b"ro.hardware.audio.tinyalsa.period_size_multiplier=2\n"
new = b"ro.hardware.audio.tinyalsa.period_size_multiplier=8\n"
with private.open("r+b") as file, mmap.mmap(file.fileno(), 0) as image:
    with memoryview(image)[begin:end] as vendor:
        if hashlib.sha256(vendor).hexdigest() != stock:
            raise ValueError("Synthetic audio requires the qualified Android 35 default ARM64 revision 2 vendor image")
        offset = image.find(old, begin, end)
        if offset < 0 or image.find(old, offset + 1, end) >= 0:
            raise ValueError("Expected a single stock audio HAL period setting")
        image[offset:offset + len(old)] = new
        if hashlib.sha256(vendor).hexdigest() != trial:
            raise ValueError("Unexpected disposable vendor image after setting audio ring size")
    image.flush()
print("Verified disposable logical vendor audio configuration:", trial)
PYTHON
        fi
        if [ "$audio_mode" = synthetic-audio ] || [ "$audio_mode" = framework-audio ]; then
            rate=44100
            if [ "$audio_mode" = framework-audio ]; then rate=48000; fi
            /usr/bin/say -v Samantha -r 185 --file-format=WAVE --data-format="LEI16@$rate" \
              -o "$lab/voice.wav" 'This is the Android call. Four remote callers receive my voice. We keep speaking while the network reconnects.'
            python3 - "$lab" "$audio_mode" "$rate" <<'PYTHON'
import array, hashlib, json, os, sys, wave
from pathlib import Path
lab, mode, rate = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
with wave.open(str(lab / "voice.wav"), "rb") as voice:
    assert (voice.getnchannels(), voice.getsampwidth(), voice.getframerate()) == (1, 2, rate)
    pcm = voice.readframes(voice.getnframes())
if mode == "framework-audio":
    (lab / "voice.pcm").write_bytes(pcm)
    grpc = os.environ.get("CALL_GRPC_SPEAKER") == "1"
    speaker = "emulator-grpc-stream-audio" if grpc else "emulator-screenrecord"
    diagnostic = "skipped" if os.environ.get("CALL_SKIP_CONSOLE_DIAGNOSTIC") == "1" else "enabled"
    print(json.dumps({"stage": "android-input-speech", "source": "framework-audiopolicy-remote-submix",
                      "speakerSource": "android-framework-playback-loopback", "virtualSpeakerSource": speaker,
                      **({"consoleSpeakerDiagnostic": diagnostic} if grpc else {}),
                      "expectedPcmPeriodMultiplier": 8 if (lab / "audio-system").exists() else 2, "rateHz": rate, "channels": 1,
                      "pcmSha256": hashlib.sha256(pcm).hexdigest()}))
else:
    mono = array.array("h")
    mono.frombytes(pcm)
    stereo = array.array("h", (value for sample in mono for value in (sample, sample)))
    with wave.open(str(lab / "input.wav"), "wb") as out:
        out.setparams((2, 2, rate, 0, "NONE", ""))
        out.writeframes(stereo.tobytes())
    print("Virtual Android speech input SHA-256:", hashlib.sha256((lab / "input.wav").read_bytes()).hexdigest())
PYTHON
            set -- /usr/bin/sandbox-exec -p '(version 1)(allow default)(deny device-microphone)' \
                "$ANDROID_HOME/emulator/emulator" -avd "$name" -port "$port"
            if [ "$audio_mode" = framework-audio ]; then
                unset QEMU_AUDIO_DRV QEMU_AUDIO_IN_DRV QEMU_AUDIO_OUT_DRV QEMU_WAV_IN_PATH QEMU_WAV_PATH
                set -- "$@" -no-audio
            else
                export QEMU_WAV_IN_PATH="$lab/input.wav" QEMU_WAV_PATH="$lab/output.wav"
                export QEMU_AUDIO_DRV=wav QEMU_AUDIO_IN_DRV=wav QEMU_AUDIO_OUT_DRV=wav
                set -- "$@" -audio wav -allow-host-audio
            fi
            if test -d "$lab/audio-system"; then set -- "$@" -sysdir "$audio_system" -system "$audio_system/system.img"; fi
        else
            set -- "$ANDROID_HOME/emulator/emulator" -avd "$name" -port "$port" -no-audio
        fi
        if [ "${CALL_GRPC_SPEAKER:-0}" = 1 ]; then
            test "${CALL_LOCAL_EMULATOR:-0}" = 1 && test "$audio_mode" = framework-audio
            # The emulator restricts token authentication to loopback without TLS.
            # Allocate the service port independently of the ADB console pair.
            grpc_port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
            set -- "$@" -grpc "$grpc_port" -grpc-use-token
        fi
        gpu=swiftshader_indirect
        if [ "${CALL_HOST_GPU:-0}" = 1 ]; then
            test "${CALL_LOCAL_EMULATOR:-0}" = 1 || fail "Host GPU trials require the local emulator"
            gpu=host
        fi
        nohup "$@" -no-window -no-snapshot -memory 3072 -cores 4 -gpu "$gpu" \
          -writable-system -qemu -append arm64.nosme >"$lab/emulator.log" 2>&1 </dev/null &
        emu_pid=$!
        printf '%s\n' "$emu_pid" > "$lab/emulator.pid"
        booted=0
        for check in $(seq 1 90); do
            if ! kill -0 "$emu_pid" 2>/dev/null; then
                if [ "${CALL_GRPC_SPEAKER:-0}" != 1 ]; then tail -n 30 "$lab/emulator.log" >&2; fi
                fail "Emulator $name exited during boot"
            fi
            if [ "$(avd_name)" = "$name" ] &&
               [ "$("$adb" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; then
                booted=1
                break
            fi
            sleep 2
        done
        test "$booted" = 1 || fail "Emulator $name did not finish booting"
        rooted=0
        for check in $(seq 1 30); do
            if [ "$(avd_name)" = "$name" ]; then
                if [ "$("$adb" -s "$serial" shell id -u 2>/dev/null | tr -d '\r')" = 0 ]; then
                    rooted=1
                    break
                fi
                # adbd can close this connection while restarting as root.
                "$adb" -s "$serial" root >/dev/null 2>&1 || true
            fi
            sleep 1
        done
        test "$rooted" = 1 || fail "ADB root did not become ready on $serial"
        if test -d "$lab/audio-system"; then
            multiplier=$("$adb" -s "$serial" shell getprop ro.hardware.audio.tinyalsa.period_size_multiplier | tr -d '\r')
            test "$multiplier" = 8 || fail "Expected an eight-period-size audio ring in the running guest"
            echo "Verified guest emulated audio HAL period multiplier $multiplier"
        fi
        if test -f "$lab/input.wav"; then
            # Require an open WAV output on this process before selecting its
            # matching file input. Keep all connection rows on the phone layout.
            lsof -a -p "$emu_pid" "$lab/output.wav" >/dev/null || fail "Virtual WAV output unavailable"
            "$adb" -s "$serial" emu avd hostmicon
        fi
        if test -f "$lab/voice.wav"; then
            "$adb" -s "$serial" shell wm density 305
        fi
        "$adb" -s "$serial" shell cat /proc/cmdline | tr ' ' '\n' | grep -x 'arm64.nosme'
        "$adb" -s "$serial" shell cat /proc/cpuinfo | awk '/^Features/ { seen++; for(i=3;i<=NF;i++) if ($i ~ /^sme/) sme++ } END { if (!seen || sme) exit 1; print "Verified guest CPU features without SME on",seen,"vCPUs" }'
        ;;
    configure)
        test -f "$lab/owns-avd"
        test "$(avd_name)" = "$name"
        "$adb" -s "$serial" shell settings put system screen_off_timeout 1800000
        "$adb" -s "$serial" shell wm dismiss-keyguard
        test "$("$adb" -s "$serial" shell am get-current-user | tr -d '\r')" = 0 || fail "Expected the primary emulator profile"
        "$adb" -s "$serial" install --user 0 "$lab/app.apk"
        # Confirm that the exact verified bytes are installed on the named AVD's primary profile.
        package_path=$("$adb" -s "$serial" shell pm path --user 0 dev.forgesworn.kithmoot | tr -d '\r')
        case "$package_path" in package:/data/app/*/base.apk) ;; *) fail "Expected the KithMoot base APK" ;; esac
        # Hash where PackageManager installed the file, without streaming the
        # full signed APK through ADB or masking a truncated transfer.
        installed_row=$("$adb" -s "$serial" shell sha256sum "${package_path#package:}") || fail "Could not hash installed APK"
        installed_sha=${installed_row%% *}
        test "$installed_sha" = "${5:?Expected the host-verified APK digest}" ||
            fail "Installed APK digest $installed_sha differs from expected $5"
        echo "Verified installed KithMoot APK on $serial user 0: $installed_sha"
        "$adb" -s "$serial" shell am force-stop dev.forgesworn.kithmoot
        "$adb" -s "$serial" shell setprop log.tag.KithMootRepair DEBUG
        sh "$lab/configure-emulator.sh" "$lab" "$serial" "$name"
        for permission in CAMERA RECORD_AUDIO POST_NOTIFICATIONS; do
            "$adb" -s "$serial" shell pm grant dev.forgesworn.kithmoot "android.permission.$permission"
        done
        if test -f "$lab/voice.pcm"; then
            base=/data/local/tmp/fsn-qa
            "$adb" -s "$serial" push "$lab/voice-input.jar" "$base/voice-input.jar"
            "$adb" -s "$serial" push "$lab/voice.pcm" "$base/voice.pcm"
            "$adb" -s "$serial" shell chmod 444 "$base/voice-input.jar" "$base/voice.pcm"
            nohup "$adb" -s "$serial" shell su 2000 env "CLASSPATH=$base/voice-input.jar" app_process / VoiceInput \
                start dev.forgesworn.kithmoot "$base/voice.pcm" "$base/stop-input" > "$lab/input-policy.log" 2>&1 </dev/null &
            input_pid=$!
            for check in $(seq 1 30); do
                grep -q android-input-registered "$lab/input-policy.log" && break
                kill -0 "$input_pid" 2>/dev/null || break
                sleep 0.25
            done
            cat "$lab/input-policy.log"
            grep -q android-input-registered "$lab/input-policy.log" || fail "AudioPolicy did not register"
        fi
        "$adb" -s "$serial" shell settings put secure accessibility_interactive_ui_timeout_ms 100000
        ;;
    clean)
        test -d "$lab" || exit 0
        policy_cleanup_failed=0
        if test -e "$lab/owns-avd"; then
            if test -f "$lab/input-policy.log" && [ "$(avd_name)" = "$name" ]; then
                "$adb" -s "$serial" shell touch /data/local/tmp/fsn-qa/stop-input || true
                for check in $(seq 1 12); do
                    grep -q android-input-unregistered "$lab/input-policy.log" && break
                    sleep 0.25
                done
                tail -1 "$lab/input-policy.log"
                if grep -q android-input-registered "$lab/input-policy.log" &&
                   ! grep -q android-input-unregistered "$lab/input-policy.log"; then
                    policy_cleanup_failed=1
                fi
            fi
            emu_pid=
            if test -f "$lab/emulator.pid"; then read -r emu_pid < "$lab/emulator.pid"; fi
            if test "$(avd_name)" = "$name" && "$adb" -s "$serial" emu kill; then
                if test -n "$emu_pid"; then
                    wait_for_exit "$emu_pid" 10 || true
                else
                    # Allow an emulator launched before PID tracking was added to finish.
                    for check in $(seq 1 15); do
                        test "$(avd_name)" = "$name" || break
                        sleep 1
                    done
                fi
            fi
            if owned_process "$emu_pid"; then
                kill -TERM "$emu_pid" 2>/dev/null || true
                if ! wait_for_exit "$emu_pid" 10 && owned_process "$emu_pid"; then
                    kill -KILL "$emu_pid" 2>/dev/null || true
                    wait_for_exit "$emu_pid" 5 || fail "Emulator $name is still running"
                fi
            fi
            test "$(avd_name)" != "$name" || fail "ADB still reports emulator $name"
            if test -e "$avd_home/$name.ini"; then "$manager" delete avd -n "$name"; fi
            if test -d "$avd_home/$name.avd"; then rm -r -- "$avd_home/$name.avd"; fi
        fi
        rm -rf -- "$lab"
        test "$policy_cleanup_failed" = 0 || fail "AudioPolicy unregistration unconfirmed before AVD removal"
        ;;
    *) exit 2 ;;
esac

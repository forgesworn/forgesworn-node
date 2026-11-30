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
        if [ "${5:-}" = synthetic-audio ]; then
            # AudioRecord receives silence when the stock ranchu capture ring
            # overruns under five simultaneous callers. Clone the SDK image onto
            # this run's APFS volume before touching the guest's vendor settings.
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
            # The WAV backend opens only these files. The emulator folds the
            # short synthetic voice back to its beginning when it reaches EOF.
            export QEMU_WAV_IN_PATH="$lab/input.wav" QEMU_WAV_PATH="$lab/output.wav"
            /usr/bin/say -v Samantha -r 185 --file-format=WAVE --data-format=LEI16@44100 \
              -o "$lab/voice.wav" 'This is the Android call. Four remote callers receive my voice. We keep speaking while the network reconnects.'
            python3 - "$lab/voice.wav" "$QEMU_WAV_IN_PATH" <<'PYTHON'
import array, hashlib, sys, wave
from pathlib import Path
with wave.open(sys.argv[1], "rb") as source:
    assert (source.getnchannels(), source.getsampwidth(), source.getframerate()) == (1, 2, 44100)
    mono = array.array("h", source.readframes(source.getnframes()))
stereo = array.array("h", (value for sample in mono for value in (sample, sample)))
with wave.open(sys.argv[2], "wb") as out:
    out.setparams((2, 2, 44100, 0, "NONE", ""))
    out.writeframes(stereo.tobytes())
print("Virtual Android speech input SHA-256:", hashlib.sha256(Path(sys.argv[2]).read_bytes()).hexdigest())
PYTHON
            export QEMU_AUDIO_DRV=wav QEMU_AUDIO_IN_DRV=wav QEMU_AUDIO_OUT_DRV=wav
            # Even if a future emulator changes how it selects its backend,
            # the macOS sandbox denies access to every physical microphone.
            set -- /usr/bin/sandbox-exec -p '(version 1)(allow default)(deny device-microphone)' \
                "$ANDROID_HOME/emulator/emulator" -avd "$name" -port "$port" -audio wav -allow-host-audio \
                -sysdir "$audio_system" -system "$audio_system/system.img"
        else
            set -- "$ANDROID_HOME/emulator/emulator" -avd "$name" -port "$port" -no-audio
        fi
        nohup "$@" -no-window -no-snapshot -memory 3072 -cores 4 -gpu swiftshader_indirect \
          -writable-system -qemu -append arm64.nosme >"$lab/emulator.log" 2>&1 </dev/null &
        emu_pid=$!
        printf '%s\n' "$emu_pid" > "$lab/emulator.pid"
        booted=0
        for check in $(seq 1 90); do
            if ! kill -0 "$emu_pid" 2>/dev/null; then
                tail -n 30 "$lab/emulator.log" >&2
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
        if test -f "$lab/input.wav"; then
            multiplier=$("$adb" -s "$serial" shell getprop ro.hardware.audio.tinyalsa.period_size_multiplier | tr -d '\r')
            test "$multiplier" = 8 || fail "Expected an eight-period-size audio ring in the running guest"
            echo "Verified guest emulated audio HAL period multiplier $multiplier"
            # Require an open WAV output on this process before selecting its
            # matching file input. Keep all connection rows on the phone layout.
            lsof -a -p "$emu_pid" "$lab/output.wav" >/dev/null || fail "Virtual WAV output unavailable"
            "$adb" -s "$serial" emu avd hostmicon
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
        installed_sha=$("$adb" -s "$serial" exec-out cat "${package_path#package:}" | shasum -a 256 | cut -d' ' -f1)
        test "$installed_sha" = "${5:?Expected the host-verified APK digest}" || fail "Installed APK differs from trial input"
        echo "Verified installed KithMoot APK on $serial user 0: $installed_sha"
        "$adb" -s "$serial" shell am force-stop dev.forgesworn.kithmoot
        "$adb" -s "$serial" shell setprop log.tag.KithMootRepair DEBUG
        sh "$lab/configure-emulator.sh" "$lab" "$serial" "$name"
        for permission in CAMERA RECORD_AUDIO POST_NOTIFICATIONS; do
            "$adb" -s "$serial" shell pm grant dev.forgesworn.kithmoot "android.permission.$permission"
        done
        "$adb" -s "$serial" shell settings put secure accessibility_interactive_ui_timeout_ms 100000
        ;;
    clean)
        test -d "$lab" || exit 0
        if test -e "$lab/owns-avd"; then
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
        ;;
    *) exit 2 ;;
esac

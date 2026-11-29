# RC5 mixed-client call trial

## Setup

On 29 November 2026, three isolated Chromium profiles, a macOS Electron client
and the signed Android app joined a disposable managed room. The home and
edge ran the published RC4 Linux ARM64 adapter. Its release archive matched
SHA-256 `6a985a75cec1736372a78281d962a5b421434df695a723f04fd2b75ef64c83a0`.
Both containers reported executable SHA-256
`35d7c7ff5adbaa064f64aaf5831d00f173a5c2a8b06c80ef80242ca5d20d568c`.
The WSS relay was built from Link `e589d449`. The managed room image was
`forgesworn-managed-rooms:2a5b6d8eeb193261d4b20067de4e68db418be62c0955da73f9e8ba7cf5f884fd`.
Each browser and the desktop ran KithMoot v0.1.194 release source `1612010e`
with its own test profile, a synthetic camera and an audio tone.

The M4 emulator cold-booted the ARM64 Android 35 default image. The guest
kernel command line contained `arm64.nosme` and the CPU features listed no
SME extension on any of its four virtual CPUs. KithMoot v0.6.191 matched the published APK digest
`7a121e81618bf9015a5ef258db7126541fadeced5d10886108f8a5f73b10446c`.
The native Effects sheet reported **Plain dark** checked before the camera
started. Android sent decoded camera frames and audio energy to remote peers
with the default effect enabled. The RC4 emulator camera crash did not recur. During
the locked-runtime run, the signed app’s active 48 kHz Android AudioFlinger
playback track advanced by 126,208 server frames between observations. This
measures the emulator mixer, with no per-sender audio energy measurement on
Android.

## Measurement

Chromium was 156.0.8078.114. The locked Electron build used 44.9.3 and
loaded a desktop-specific renderer, distinct from the web bundle.

The receiving web clients report advancing decoded camera frames, received
audio packets and audio energy on all 12 directed browser/desktop paths plus
the four paths from Android. Each also reports increasing encoded camera
frames and audio packets sent to Android. The sampled selected ICE
candidate pairs must show relay endpoints on both sides, with local TURN/TLS
through the configured edge. A media checkpoint requires two consecutive
windows with at least two seconds between snapshots. These counters measure synthetic audio and video on a
private Link lab. They do not measure listening quality or a public ISP path.

The interruption stops the desktop's dedicated IPv6 TCP 443 forwarder for
eight seconds. Browser and Android traffic uses separate listeners. After the
forwarder restarts, the runner waits up to 120 seconds for two complete media
windows, then exchanges chat in both directions. The locked-runtime runner schedules
the second interruption across an observed desktop TURN credential expiry. It
checks the five-client call immediately before the boundary and samples it
after the desktop listener returns.

## Desktop interruption with Electron 44.4.1

In a fresh five-client room, all 12 browser/desktop paths and four native
peer connections met the media gate twice before the interruption. The
dedicated desktop listener had ten established TCP connections. It was
unavailable for 9.154 seconds including restart. Within 39.573 seconds of
restart, all ten connections had reopened and the complete media gate
passed twice. The desktop replaced all four peer connections. Each other web
client retained its three unaffected connections and replaced its desktop
connection. A message sent by the desktop reached all four web/desktop
clients and each received the keeper's reply.

This run used Electron 44.4.1 with the desktop-specific v0.1.194 renderer.
The release's dependency lock specifies Electron 44.9.3. The four
instrumented devices received later TURN expiries, advancing by 246 to 308
seconds. In the subsequent 120-second observation, the best sample had four
of twelve web-to-web directions and two native peer paths. The browser keeper
had no active peer connections at timeout. The runner withheld the second
interruption because the call had not recovered. A separate setup attempt
saw one browser lose all its peer connections as Android joined. No desktop fault was injected in that attempt.

## Locked Electron 44.9.3

The five-client call met the full media check in two consecutive windows
with Android’s default camera effect. The desktop's ten TCP connections
were interrupted for 8.579 seconds. Ten reopened and the complete media
matrix appeared once. It did not hold for two consecutive windows within
the 120-second measurement budget. Stats collection and diagnosis finished
136.319 seconds after listener restart. Each web/desktop client received
the desktop's chat and the keeper's reply. The node status command succeeded
at the shortfall. The two browser guests still showed the leave-call control
but had no open peer connections. The desktop had one connected peer and
three incomplete negotiations. On Android, the connection sheet showed all
four named peers reconnecting, then one peer with a selected TURN/TLS route
and five decoded frames. Four advancing native receive paths were not
established at this checkpoint. When the runner next checked before an expiry
boundary, the complete web media matrix was still unavailable and it withheld
the second interruption.

Two earlier terminal-result Electron clients remained alive on the coordinator
during this measurement. Their presence limits timing and capacity comparisons.
The fixture now bounds shutdown and terminates its own unresponsive Electron
child. The later candidate run started with a clean client process inventory.

| Desktop peer | First positive incoming audio and decoded camera at desktop | First positive outgoing media at the peer |
| --- | --- | --- |
| Browser keeper | ≤46.2 s | ≤46.2 s |
| First browser guest | ≤46.2 s | ≤46.2 s |
| Second browser guest | ≤46.2 s | ≤46.2 s |
| Android | ≤27.3 s | The desktop advanced its encoder and outbound audio counters towards Android within 27.3 s. These are sender-side observations. |

These bounds use the last pre-stop timestamp, the measured downtime and the
first positive sample. In the
44.4.1 run the first positive sample for each of these four peers occurred
within 26.6 seconds, including the outbound sender-side Android measurement.

## Repeat

Use two Apple Silicon Macs. The coordinator needs Docker Desktop, Node.js,
Python 3, OpenSSL and a KithMoot checkout with the v0.1.194 tag. The driver
installs the release’s locked JavaScript and Electron dependencies in its
disposable checkout. Load the managed room image using
the repository's managed-room setup. The emulator Mac needs a working SSH
alias, Android command-line tools and emulator with the Android 35 default
ARM64 system image installed. Supply the RC4 Linux ARM64 release package, the
pinned Link relay executable for Linux ARM64 and the signed Android APK.

Run this from the ForgeSworn Node checkout with the four local paths set for
your machine.

```sh
TMPDIR=/tmp python3 tests/mixed-call/fixture.py \
  --m4 "$EMULATOR_SSH_HOST" --kithmoot "$KITHMOOT_CHECKOUT" \
  --relay "$LINK_RELAY_ELF" --adapter-package "$RC4_ARM64_ARCHIVE" \
  --apk "$ANDROID_APK"
```

To isolate the credential boundary in its own fresh five-client room, add
`--expiry-only` to the same command.

Reserve coordinator TCP ports `127.0.0.1:19443` and `[::1]:443`, emulator
host port 19443, Docker networks `172.28.51.0/24` and `172.28.52.0/24` and
the `fsn-call-*` Docker names. Docker chooses the Chromium control port.
The fixture creates a named AVD for the run. The driver emits per-window
results and removes the run's generated credentials, containers, networks,
temporary files and AVD on exit.

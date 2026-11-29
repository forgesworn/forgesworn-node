# RC5 mixed-client call trial

The three-fix KithMoot client recovered a five-party call after two
independent desktop outages. Two complete media windows returned within
27.989 s after the short interruption and 52.258 s after all four desktop
TURN logins expired offline. Both runs used the released RC4 adapter,
locked Electron 44.9.3 and signed Android v0.6.191 on a cold-booted M4
emulator. An earlier test of the released v0.1.194 client missed the
two-window recovery requirement.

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

## Two-fix client candidate

A fresh five-party room used KithMoot `22b829c112421982c3b666ce714cfaa2eb9a457d`
for web and Electron 44.9.3, with the same released node adapter and Android
APK. This v0.1.194-based build included the offline TURN-expiry and fallback
signalling fixes. Both desktop interruptions started with two complete media
windows. Ten desktop TCP connections returned each time.

| Desktop interruption | Listener downtime | Two complete media windows after restart | First positive sample for each desktop peer |
| --- | --- | --- | --- |
| Ordinary | 8.406 s | 22.885 s | Keeper ≤19.265 s, first and second browser guests ≤14.851 s and ≤11.289 s, Android ≤14.851 s |
| Short crossing of one observed TURN credential expiry | 8.547 s | 17.456 s | All four peers ≤13.140 s |

The Android timing in the table uses incoming media and desktop outbound
counters. At the subsequent native readings, Android independently decoded
31 more desktop frames after the first interruption and 47 after the second.
All three browser senders also advanced at both native checkpoints. Each
desktop message and keeper reply arrived on all four instrumented clients
and Android's own chat screen. The second interruption began 4.158 s before
the sampled expiry and ended 4.389 s after it. The four instrumented clients
had received credentials with expiries 363–414 s later than their first ones.
The complete media gate passed again after the initial credentials expired.

## Three-fix client candidate

Web and Electron 44.9.3 used KithMoot
`7edf95f9bceb36b9b5a6da8201046ce0e3ce151e`, which also rearms mesh routes
after full credential renewal. For a repeat with a publicly fetchable revision,
use `--kithmoot-revision de90100b6057386b2acfa9f5e89de64f9afded36`. Its
web and desktop client runtime sources match the tested candidate. The
public merge also contains server, test, documentation and download-site
changes. Each scenario used a separate room, node identity, Android AVD and
set of client profiles. [Public KithMoot merge](https://github.com/forgesworn/kithmoot/commit/de90100b6057386b2acfa9f5e89de64f9afded36)

### Short desktop interruption

The independent ordinary run reached the full five-client baseline at
92.766 s. The desktop listener went down for 8.373 s. Ten sockets returned
and the full mixed media matrix passed twice within 27.989 s of listener
return.

| Desktop peer | First positive incoming audio and camera at desktop | First positive outgoing audio and camera |
| --- | --- | --- |
| Keeper | ≤24.293 s | ≤19.717 s at the keeper |
| First browser guest | ≤16.025 s | ≤16.025 s at the guest |
| Second browser guest | ≤12.008 s | ≤12.008 s at the guest |
| Android | ≤12.008 s | ≤12.008 s on desktop's outbound counters |

Afterwards, Android's own decoder advanced by 44 desktop frames, 29 keeper
frames and 32 and 35 frames from the two browser guests. The desktop message
and keeper reply appeared on all five clients. The fixture exited successfully.

### All four active TURN logins expire offline

The full mixed matrix passed twice at 89.717 s. Android independently
decoded 47 more desktop frames and 33–39 for each browser. The full mixed
matrix passed again immediately before the cut. Each of the desktop's four
distinct selected TURN/TLS peer connections had 213.156 s left on its
configured credential, and each configured expiry matched an observed
desktop credential response.

The desktop listener was down for 216.801 s. Halfway through, all six web
media directions between the other three browsers and all three links to
Android were advancing. During the outage the desktop received no successful
node access or credential response. Restart began 3.001 s past the last
active credential's expiry. Signed node access succeeded 4.094 s after that
restart request and fresh credentials arrived at 4.126 s. All four desktop
peer connections had new SDP origins, selected TURN/TLS relay pairs and
credential expiries beyond the maximum possible lifetime of any login held
before the cut. The web observer saw matching new expiries for all four.
Ten desktop TCP connections returned. The complete five-client matrix passed
in two consecutive windows within 52.258 s of listener return.

| Desktop peer | First positive audio and camera sample in both directions after listener return |
| --- | --- |
| Keeper | ≤15.130 s |
| First browser guest | ≤22.879 s |
| Second browser guest | ≤42.908 s |
| Android | ≤8.692 s, using desktop inbound and outbound counters |

Android's own post-recovery receiver then decoded 44 more frames from the
desktop, 33 from the keeper and 32 and 36 from the two browser guests. The
desktop sent a room message and the keeper replied. Both arrived in the
three browsers, Electron and the Android app. The fixture exited successfully.

### Runs that ended before the interruption

One preliminary room was healthy at 91.010 s. Android's own decoder rose by
49 frames for desktop and 35–37 for each browser. During a deliberate wait
for the original planned interruption, the complete matrix appeared at
242.478 s. The next three samples had 10, 8 and 10 of 12 web/desktop media
directions. At 269.827 s all 12 returned and three of the four native links
met the media check. All four instrumented clients had four connected peers
and the node answered its status check. The runner withheld the interruption
and closed the room when the two-window precondition timed out.

One ordinary setup ended before desktop admission. Another reached the full
five-client baseline at 91.352 s, then stopped because its web observer had
captured the initial credential expiry on three of four clients. The fixture
now requires all four initial web observations only in the scenario that
compares their later refresh times. Neither setup applied an interruption.

## Repeat the source-built RC5 trial

For the signed desktop and deployed web test, use the [shipped-client trial](shipped-call-trial.md).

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
  --android-release 0.6.191 --apk "$ANDROID_APK" --kithmoot-revision v0.1.194
```

Pass `--kithmoot-revision` with an immutable commit to exercise a candidate
available in the supplied KithMoot checkout. For independent five-client
rooms, run the command once with `--ordinary-only` and again with
`--expiry-only`. The latter records the four current desktop TURN/TLS
credential expiries, stops the isolated listener at least 65 seconds before
the earliest one, and keeps it down until after the last one. The runner
checks signed node access, the credentials on all four replacement desktop
connections, media in two consecutive windows, both chat messages on all
five clients, and Android's decoded frame counters for each sender.

Reserve coordinator TCP ports `127.0.0.1:19443` and `[::1]:443`, emulator
host port 19443, Docker networks `172.28.51.0/24` and `172.28.52.0/24` and
the `fsn-call-*` Docker names. Docker chooses the Chromium control port.
The fixture creates a named AVD for the run. The driver emits per-window
results and removes the run's generated credentials, containers, networks,
temporary files and AVD on exit.

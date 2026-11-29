# RC4 mixed-client call trial

On 29 November 2026, three Chromium profiles, the macOS Electron client and the
signed Android app on a separate M4 Mac joined one disposable managed room
through the RC4 Link adapters. A browser keeper paired the node, approved each
guest and exchanged chat with all four guests. The Android reply appeared on all
four browser and desktop profiles.

## Fixture

| Component | Revision or setting |
| --- | --- |
| Room Link | ARM64 Linux candidate SHA-256 `d28c0b55768d7253b8857e4f8044e4363361abd89a2fe4bc87c43fb4fab8af72` on both ends, default 128 streams |
| Link relay | `e589d449`, WSS with a pinned lab certificate |
| Managed room bundle | `2a5b6d8eeb193261d4b20067de4e68db418be62c0955da73f9e8ba7cf5f884fd`, 128 Spry relay ports (49160–49287), 8,000,000 bytes/s aggregate |
| Browser and desktop | KithMoot v0.1.194 source `1612010e`. Debian Chromium 156.0.8078.114 with isolated profiles. macOS Electron 44.4.1 ran the release source with a fresh test profile |
| Android | KithMoot v0.6.191, signed production APK SHA-256 `7a121e81618bf9015a5ef258db7126541fadeced5d10886108f8a5f73b10446c`. Android API 35 ARM64 emulator with virtual cameras |

The home node and its gateway shared a private network namespace. A separate
edge forwarded TCP 443 over Link. The Chromium profiles and Android emulator
could send application traffic only to the lab's TCP edge. The desktop used an
IPv6 loopback TCP 443 listener. The M4 reached the same edge through SSH. The
applications received their ordinary ICE server URLs from the node. WebRTC
samples checked selected relay-to-relay pairs over TURN/TLS. Browsers and
desktop generated 320×240 camera pictures, audio tones and a moving 640×360
presentation. The account relay, Nostr identities, room and certificates were
disposable.

## Observed call and recovery

| Check | Observation |
| --- | --- |
| Five clients in the call | All 12 directed paths among the browsers and desktop had increasing decoded camera frames, received audio packets and audio energy. Each of these four clients also decoded Android camera frames, received Android audio energy and advanced its outbound camera and audio counters towards Android in two consecutive measurement windows. At that checkpoint the edge had 35 TCP sockets and Spry had 24 allocations. |
| Android received video | In the uninterrupted run, the native Connection details sheet showed four connected peers using TURN/TLS with a relay at both ends. Their decoded-frame counters rose from 145 to 165, 177 to 262, 151 to 237, and 440 to 649 across samples. Together with the four instrumented clients, all five receivers showed advancing video from their four peers. |
| Android playback | The 48 kHz AudioFlinger playback track belonging to the native app advanced by 161,024 frames between samples. This measures the emulated mixer. Listening quality and physical speaker output need a listening test. |
| Presenter changes | The browser keeper and a browser guest each shared a moving synthetic slide. Each of the other three browser/desktop receivers decoded advancing share frames while their camera and audio paths remained active. Android screenshots showed 3,005 and 310 changed accent pixels respectively, on the expected moving slide. Both checkpoints sampled 35 edge TCP sockets and 24 allocations. |
| Credential rotation during presentation and reconnect run | All four instrumented clients received later expiries. One sampling window reached the full five-client matrix during rotation. The second consecutive sample required for a pass fell outside the 40-second check. |
| Uninterrupted call across credential expiry | In a fresh call, each of the four instrumented clients received a TURN expiry 274–276 seconds later than its original expiry. The gateway recorded successful native Android credential requests on both sides of the last original browser/desktop expiry. Starting six seconds past that expiry, all 12 browser/desktop media paths advanced. Three of four Android peer paths advanced in the first three windows. All four advanced in the next two consecutive windows, restoring the measured five-client matrix without a deliberate reconnect. Chat also passed. The final two windows each recorded 35 edge TCP sockets and 24 Spry allocations. |
| Browser reconnect | One browser guest went offline for four seconds, then returned online and sent chat to all four browser/desktop participants including itself. The full audio and camera measurements from the five-client check passed in two consecutive windows. The final checkpoint recorded 35 edge TCP sockets and 24 allocations. |
| Desktop transport interruption | In a separate run following the Android application crash, stopping the desktop's fixture TCP forwarder closed 11 active connections. Seven reopened after restart. Three peers resumed native media. That run did not regain the complete call matrix within its observation window. |

Across 34 samples in the presentation and reconnect run, the highest observed
counts were 47 established edge TCP sockets and 32 Spry allocations. These
values describe one five-client room with synthetic media. Physical microphones, loudspeakers,
phone camera effects, mobile-network handoff and a public-internet path remain
outside these measurements.

## Android camera effects

With the default plain backdrop, opening the emulated front camera terminated
the Android application process with `SIGILL`. The crash buffer named
`libmediapipe_tasks_jni.so` at PC `0x95d754` in the `drishti` thread. The
emulator and the other clients stayed running. Reopening the signed app and
selecting **More → Effects → Hide what is behind you → Off** before enabling
the camera kept the native capture session running. This exposes only the
synthetic room on this emulator. Camera effects on a physical phone require a
separate check.

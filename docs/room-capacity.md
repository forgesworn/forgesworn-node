# Room and call capacity

ForgeSworn Node hosts rooms independently. A room uses the node named in its
signed invitation. If four friends host their own family rooms, each node
serves its own rooms and the friends choose a host for each shared room. Size
the host for its busiest calls and the chat connections that stay open during
them. [Community setup](private-kithmoot-between-nodes.md#choose-a-host-for-each-room)

## Measured capacity

| Route | Measured result | Test conditions |
| --- | --- | --- |
| Direct managed node, group call | Six people on seven browser profiles, including five guests, for 45 minutes. Media progressed on all 42 directed paths across TURN credential renewals. | Earlier loopback fixture, synthetic capture and a 512-port Spry profile. Peak of 212 allocations. [Group endurance](https://github.com/forgesworn/kithmoot/blob/main/docs/node-call-endurance.md) |
| Direct managed node, separate rooms | 64 hosted rooms and 191 device grants with no calls. Four simultaneous two-person calls passed in a separate trial. | Earlier loopback fixture. Enrolments were paced. A synthetic audio-source stall made the six- and eight-call runs inconclusive. [Concurrent room and call report](https://github.com/forgesworn/kithmoot/blob/main/docs/node-room-capacity.md) |
| Home node through Link with the original stream budget | One keeper and four guests exchanged chat. Two callers passed audio, camera and a screen share. Adding a third caller with all five chat profiles open left two of six directed media paths working. | Link `61299b4`, client UDP blocked. The three-caller sample had 15 established edge TCP sockets. |
| Home node through Link with the larger stream budget | Five web callers exchanged audio and camera video on all 20 directed paths. A keeper and a guest each shared to all four peers in turn. Chat passed during the call. | Link `e589d449`, client UDP blocked. Sampled 31 established edge sockets and 20 Spry allocations during each share. |
| Five callers through a short outage and emulated Android handoff | Signed desktop/web 0.1.199 and signed Android 0.6.194 qualified 20/20 first-sound directions after one desktop outage and at all three Android network changes. A repeat outage qualified 16/20. Both messages and the Android reply produced all 14 observations at each change. | Single M4, virtual audio endpoints, four guest vCPUs and signed-client camera checks. [Measured times and sampling coverage](shipped-call-trial.md#m4-mixed-client-recovery-with-signed-android-06194) |
| Two five-person rooms through one Link home node | Ten web callers exchanged audio and camera video on all 40 directed paths after the original TURN credentials expired. Each room received its own chat. | Published ARM64 adapter, KithMoot v0.1.194 and 320×240 synthetic cameras at up to 12 fps on an M4. [Two-room measurements](#two-simultaneous-five-person-calls) |
| RelaySwarm and Sapflow realtime preview | Eight participants decoded audio and video through public Spry UDP. At eight, average sender upload was about 17 kB/s forwarded and 119 kB/s on the same-codec direct mesh. | Synthetic 320×180 video at 12 fps. The preview covers a separate path. Normal KithMoot calls still use their configured call route. [Realtime preview measurements](https://github.com/forgesworn/kithmoot/blob/main/docs/research/realtime-adapter-qualification-20261024.md) |

### Link home-node load test

The five-caller test used the Linux ARM64 KithMoot Node `0.1.0-rc.1` bundle
(manifest `2a5b6d8e`), KithMoot web `f5ae6377` and the Link home gateway.
One Chromium `156.0.8078.114` process ran five isolated profiles on Docker
Desktop with 2 vCPUs and 3.8 GiB available. The browser could reach the app
and edge on TCP 443. The Link relay and the home node shared a separate
Docker network. The test trusted a disposable CA and used a synthetic
microphone, 320×240 cameras at up to 12 fps and a 640×360 share at 10 fps.
Spry had 128 relay ports and an 8 MB/s aggregate budget. Carrier speed,
latency and packet loss require field measurements.

Link opens one QUIC stream for each guest TCP connection. Its initial budget
is 16 incoming bidirectional streams, including the one reserved for Link
control. With the original dependency, HTTPS, Wok WebSockets and TURN/TLS
shared the remaining 15. The five chat profiles used 11 established TCP
connections at the first measurement. With those profiles active, the third
caller needed more streams than could be opened. [Link transport settings](https://github.com/forgesworn/forgesworn-link/blob/61299b4e53284be569c76b2d2c9de92dcba4600f/crates/link-endpoint/src/endpoint.rs#L968) · [Control stream](https://github.com/forgesworn/forgesworn-link/blob/61299b4e53284be569c76b2d2c9de92dcba4600f/crates/link-endpoint/src/session.rs#L239)

Both adapters enforce the configured connection cap, which defaults to 128.
The home adapter grants extra stream credit on each authenticated session
because Quinn batches credit for closed streams. The bridge test holds 144
sockets at a custom cap, checks data and forwarded source addresses, and
confirms that the edge refuses a new socket. It closes one socket and
verifies that a replacement works with the other 143 still open. It repeats
the checks after reconnect. [Quinn stream credit](https://github.com/quinn-rs/quinn/blob/quinn-proto-0.11.19/quinn-proto/src/connection/streams/state.rs#L879-L890)

A separate Link test checks the default credit and verifies that a session
granted 24 application streams can use all 24 while the next stream waits.
An earlier transport probe held 36 TURN/TLS connections open after STUN
Binding exchanges. A separate connection still read the room API. The probe
used zero allocations.

An earlier four-caller run used about 2 Mbit/s in each direction on the home
interface during the short share sample, including Link framing and ACKs.
Early five-caller runs had patchy audio even with spare stream and allocation
capacity. The passing run generated sound with an output-free Web Audio sink
so that the synthetic microphone could run without a speaker device. Each
directed path had to show decoded video frames or advancing audio packets and
energy across consecutive samples. Candidate stats confirmed TURN/TLS on TCP
443 on both sides of the call. The trial was short and used light synthetic
streams.

`verify --link-home` also passed from a separate container. It reached the
room API, upgraded the Wok WebSocket and received a STUN Binding reply over
trusted TURN/TLS on TCP 443. The edge refused unsigned status and the storage
routes exercised by the verifier.

### Mixed clients

The [RC4 mixed-client trial](rc4-call-trial.md) records a later five-device call
using desktop, three browser profiles and signed Android v0.6.191 on the M4
emulator, including the camera setting used and the observed media paths.
The [RC5 mixed-client trial](rc5-call-trial.md) repeats that call with Android's
default camera effect enabled and records per-peer results after interrupting
the desktop's TCP route.

Three browsers, the macOS desktop build from `f5ae6377` and the signed
Android release `0.6.190` exchanged chat in one room. Desktop and the three
browsers passed all 12 audio and camera paths at 28–29 edge sockets and 15
Spry allocations before Android joined the call. The desktop fixture
forwarded local port 19443 to TCP 443 at the edge because the Mac already
had a service on 443.

The Android API 35 emulator first resolved the room hostname to a private
address. Its public-node policy refused the room after keeper approval.
The passing admission used a public-shaped address translated inside the
emulator to the lab edge, with packets confined to the lab. The Android app's
address checks stayed active. After joining the call, Android showed remote
camera video and detected an active speaker. The emulator's synthetic
microphone injector crashed. Android microphone output, camera publishing
and screen-share playback still need end-to-end confirmation on a phone.

### Two simultaneous five-person calls

On 29 November 2026, ten KithMoot v0.1.194 web clients shared one Link
home node in an M4 Docker VM with 16 vCPUs and 15 GiB of RAM. Calls used the
published RC4 ARM64 adapter, the managed RC1 node, the standard gateway,
128 relay ports and the default 128 Link connections.

One 325-second run observed later TURN credentials issued to all ten callers.
In the final window, every directed path carried advancing audio and camera video.
The slowest receiver decoded 11.12 frames/s and the median was 12.10.
Maximum reported audio jitter was 12 ms, with zero measured packet loss
in that window. The run peaked at 80 established edge TCP sockets and 48
Spry allocations, settling to 62 and 40 respectively. Some sampling windows
during reconnection did not show advancing media on every path.

A second run tracked the selected TURN/TLS connection and the credential
configured on it for each sender and receiver. All 40 paths carried media
on replacement connections by 245 seconds. All 40 passed again in two
consecutive windows after the latest original credential expired. Both
rooms exchanged chat again at 322 seconds. Of 60 sampled windows, 54
showed all 40 paths advancing. The remaining windows occurred during
startup and credential rotation. The peak was 86 edge sockets and 48 Spry
allocations. In the final window the minimum and median decoded camera frame
rates were 11.52 and 11.72 frames/s, maximum audio jitter was 11 ms, and the
receivers reported zero audio packet loss.

#### Repeat the trial

The capacity trial uses ten isolated Chromium profiles on one disposable Link
home node. The same keeper creates both rooms. Five guests call in one room
while the keeper and four other guests call in the other. Each group sends
chat to its own members. The runner checks decoded video, audio packets and
audio energy for every ordered pair on TURN/TLS through TCP 443. It records
the edge socket count, relay allocations, frame rate, audio loss and jitter.

On an ARM64 Docker host with Node 24 and the managed room image from the
[mixed-client trial](rc5-call-trial.md), use a KithMoot checkout containing
tag `v0.1.194`. The fixture installs its locked npm dependencies. Set
`LINK_RELAY` to the Linux ARM64 relay from Link `e589d449` and `ADAPTER_PACKAGE` to the
published RC4 ARM64 archive. The driver verifies the archive before use.
The fixture creates its own identities, CA, node and two Docker networks.

```sh
python3 tests/mixed-call/fixture.py --two-rooms \
  --kithmoot "$KITHMOOT_CHECKOUT" --relay "$LINK_RELAY" \
  --adapter-package "$ADAPTER_PACKAGE"
```

## Size the node for the call route

The managed Compose profile starts at 16 rooms. Guided setup defaults to 32
Spry ports on the direct profile and 128 on a fresh Link home node. Set
`SPRY_RELAY_PORTS` in `.env` before initialisation to choose the range. The
five-caller trial used `SPRY_RELAY_PORTS=49160:49287` and the default
`AGGREGATE_BYTES_PER_SECOND=8000000`. During a relay-only mesh call, each
participant sends one copy to every other participant. With
one selected allocation per side of each peer connection, the call needs at
least the following. Parallel ICE attempts, reconnects, credential renewals
and simultaneous calls can use more.

| Devices publishing | Directed media paths and minimum TURN allocations |
| ---: | ---: |
| 2 | 2 |
| 4 | 12 |
| 5 | 20 |
| 7 | 42 |
| 8 | 56 |
| 12 | 132 |

On the TCP-only home route each selected TURN/TLS allocation uses a Link
stream. Wok and HTTPS also need slots to stay responsive while calls run.
Twelve devices using full mesh would exceed the adapter's default 128
connections with media alone.
Monitor home uplink and downlink, Spry allocations and refusals, and Link
stream occupancy during active calls. Per-room device counts alone give
no picture of current media demand. Use [local monitoring](monitor.md)
for sampled allocations, forwarded bytes and the home adapter's stream counters.

### Choose the Link connection budget

Keep the adapter's 128-connection default for a home node intended to handle
two simultaneous five-device calls. Guided `setup --link-home` sets
`SPRY_RELAY_PORTS=49160:49287` on fresh nodes without an explicit range.
For an existing managed node, [preview a resize](link-home.md#resize-the-spry-relay-range)
with `./bin/forgesworn-node capacity --ports 49160:49287`.
The two-room probe passed three times with those settings and the standard
gateway. Each run held 40 original and 40 replacement Spry allocations,
plus Wok and HTTPS. A fresh room API
connection and a fresh authenticated Wok connection brought the observed
total to 102, leaving 26 Link slots. The earlier 32-port profile accepted the
20 steady allocations in a single five-device room, then refused eight of
the 20 replacements with TURN error 486.

The probe used the `0.1.0-rc.1` managed bundle and pinned Link `e589d449` on
Linux ARM64 in Docker with two CPUs. Temporary adapter builds varied the
limits on both sides of the same authenticated WSS route. Every device had
one authenticated Wok WebSocket and one HTTPS connection. Each peer pair
had two TURN/TLS allocations. The probe checked bidirectional datagrams on
the original paths while opening replacements, repeated the check on both
sets, then released the old connections. The comparison used 512 Spry relay
ports to leave room for both sets of allocations.

| Workload | Link cap | Result during connection replacement |
| --- | ---: | --- |
| One five-device room | 48, 64 | 48 refused replacement allocations and fresh HTTPS and Wok. 64 passed three times at 52 established connections. |
| Two five-device rooms | 64, 96, 128 | 64 and 96 passed steady media. Both refused replacement allocations and new connections at peak. 128 passed with 102 established connections. |
| One eight-device room | 128, 160 | With the standard gateway, 128 failed and 160 was inconsistent. Nginx logged exhaustion of its 256 connections per worker. With 512 connections per worker, 160 passed at 130 established Link connections. |
| One ten-device room | 192, 256 | With 512 connections per Nginx worker, 192 refused replacements and fresh HTTPS and Wok. 256 passed at 202 established Link connections. |

Nginx counts both sides of each proxy hop against its per-worker limit. Plan
Link slots, Spry allocation ports and Nginx capacity together for a larger
profile. The eight- and ten-device passes used short synthetic datagrams.
Sustained media quality and recovery on a carrier network need field testing.

## First-party path to larger rooms

- **Small private rooms.** Use KithMoot with ForgeSworn Node as the primary
  host, Wok for chat, Spry for media and Link for a home node that requires
  a reachable edge. Qualify the equivalent room package on Archipelago with
  the same call and guest checks.
- **Larger calls.** The RelaySwarm and Sapflow preview carries encrypted audio
  and video with one publication upload per sender. The chosen operator
  forwards copies to recipients and still needs enough outbound bandwidth.
  Qualify it in the normal KithMoot call flow, including restrictive networks
  and the native clients. Large rooms also need explicit counts for concurrent
  publishers and listening guests. [Realtime preview delivery](https://github.com/forgesworn/kithmoot/blob/main/docs/research/realtime-release-20261024.md)
- **Storage and protected messaging.** Wildbloom provides owner storage. Room
  attachments need room-scoped Wildbloom grants, encrypted file keys and
  revocation before they share this route. Vennel's protected profile has
  separate membership, metadata and mixed-client qualification. [Wildbloom group grants](https://github.com/forgesworn/wildbloom-node/blob/main/docs/GROUP-GRANTS.md) · [Vennel status](https://github.com/forgesworn/vennel/blob/main/STATUS.md)

### Rehearse the handoff on the M4 emulator

Use the [shipped-client fixture setup](shipped-call-trial.md#run-the-trial)
and add `--handoff-only --client-release 0.1.197 --android-release 0.6.193`
to repeat the handoff. This creates one five-client room and switches its
disposable Android 35 emulator from Wi-Fi to virtual mobile data and back.
Public Internet validation is disabled on this isolated guest so that Android
can select Wi-Fi on a network that serves only the test node.
The runner checks Android's active default network and app process, two full
media windows, advancing incoming video on the four native connections and
a new chat exchange in each direction after each switch. It checks for each
of the four remote callers' synthetic tones in the Android virtual speaker
mix and for its virtual microphone signal in each remote receiver. Each source
must be detected in the first, middle and final thirds of the listening window.
The fixture counts the app's outbound bytes per interface. A Wi-Fi default can coexist with
traffic on standby mobile data. After observing the ordinary return to
Wi-Fi, the fixture turns off mobile data and checks the full room and chat
again. Both single-network checks require traffic on the selected interface
and zero bytes on every other interface. With both radios available, the
selected interface must carry app traffic. The byte totals include
signalling and chat alongside media. Each timing starts at the first
observation of the new Android default. The two media windows come from
the three browsers and desktop. The later checkpoint records Android sound,
native video and chat, along with its completion time. Both virtual networks reach the same
private Link edge through the M4 host. The physical worksheet covers carrier
routing and handset acoustics.

In a 30 November 2026 run with the emulator's default audio backend and the
earlier 0.1.197 web deployment (`d669df20…`), the
Android virtual speaker received all four remote tones after each switch.
The mobile-only checkpoint counted 3,752,266 bytes from the app to the test
edge on mobile. On ordinary return to Wi-Fi it counted 4,311,767 bytes on
Wi-Fi and 1,378 on standby mobile. With mobile data switched off, the app
sent 2,995,437 bytes on Wi-Fi and zero elsewhere. Video advanced and chat
arrived both ways at all three checkpoints.

The signed 0.1.197 desktop, final 0.1.197 web deployment (`d0247263…`) and
signed Android 0.6.193 then repeated the handoff with a synthetic microphone
and a recording of the virtual speaker. The timings below start when Android
reported the new default network. The network change itself took 0.64 s on
the way to mobile and 4.20 s on the return to Wi-Fi.

| Android default | Two receiver windows | Full checkpoint finished | App bytes to edge on Wi-Fi | App bytes to edge on mobile |
| --- | ---: | ---: | ---: | ---: |
| Mobile only | 21.70 s | 53.80 s | 0 | 2,448,589 |
| Wi-Fi with mobile available | 19.94 s | 51.93 s | 2,333,931 | 3,508 |

In the final Wi-Fi-only check, the app sent 3,712,290 bytes to the edge
over Wi-Fi and zero on other interfaces. Video advanced on all four native
connections, chat arrived in both directions and four distinct remote
tones reached Android at every checkpoint. The Android microphone had
zero decoded samples above the −50 dBFS threshold at all four receivers,
on all three checkpoints. Android reported its in-call recording session
as active and unsilenced. The fixture returned a shortfall for outgoing
Android audio.

A separate five-caller diagnostic used the same signed clients. Android's
own microphone meter showed Quiet while all four remote speakers showed
Speaking. Muting and re-enabling the Android microphone produced a short
burst above −50 dBFS on all four receivers. Silencing all four remote tone
generators for 27 seconds did not restore sustained outgoing speech. During
the same call a direct read at the emulator's audio input measured −16.0 dBFS.
In a separate two-peer call using the production Android WebRTC library, the
same synthetic speech measured −11.4 dBFS at the receiver with normal audio
processing enabled. In a five-caller 0.6.192 run, the emulator audio driver
repeatedly reported PCM input errors and inserted 16 ms blocks of silence.
These runs leave sustained microphone capture through the stock virtual
audio driver unqualified.

With the emulator input buffer increased from 32 ms to 128 ms, all four
receivers detected the signed Android microphone in every third of all three
listening windows. Android also received all four distinct tones in each
third. The room kept its Android process, exchanged new chat in both
directions and decoded video from every sender. The signed APK, web bundle
and desktop application were identical to the previous handoff.

| Android default | Network switch | Two receiver windows after switch | App bytes to edge on Wi-Fi | App bytes to edge on mobile |
| --- | ---: | ---: | ---: | ---: |
| Mobile only | 0.584 s | 17.111 s | 0 | 3,551,532 |
| Wi-Fi with mobile available | 4.250 s | 5.248 s | 3,070,887 | 15,023 |
| Wi-Fi after withdrawing mobile | Already selected | Separate media and chat checkpoint | 3,612,591 | 0 |

The virtual speaker recorded 34.71 of 35.23 s on mobile, 28.12 of 29.42 s
on return to Wi-Fi and 33.97 of 34.54 s on Wi-Fi alone. The natural Wi-Fi
recording contained all four tones in its final third. Its duration covered
about 87% of that third under the fixture's WAV clock calculation. That
leaves the timing of the last part unverified. The runner now requires 95%
sample coverage in each third before accepting speaker timing.

A fresh repetition with the larger buffer and the stricter timing check
kept all camera paths and both directions of chat working. It detected all
four tones in every third on Android. The speaker clock passed on mobile
and fell short of the per-third requirement on the two Wi-Fi checkpoints.
None of the four remote receivers detected Android's microphone in any
third of this run. The larger buffer demonstrated sustained speech in the
previous room and did not make capture reliable across fresh rooms.

For an independent measurement of the signed client's audio path, the
ordinary and handoff fixtures accept `--android-input framework`. Android
routes synthetic speech to the installed KithMoot UID's voice communication
recorder and the emulator console records its speaker.
Use `--android-input wav` to repeat the virtual hardware measurements above. Each trial names
the selected source. [Framework input setup and evidence](../tests/mixed-call/audio_policy/README.md)

### Signed Android framework-input handoff

On 30 November 2026, the M4 ran the signed Android 0.6.193 client in a
five-caller room with signed desktop 0.1.197 and its matching published web
build. At the healthy baseline and all three checkpoints, Android reported
the same unsilenced 48 kHz voice communication recording on the framework
remote submix (device type 25). The fixture generated synthetic speech
specifically for the installed KithMoot UID. Its PCM SHA-256 was
`681823ad5440679c3adb97426a2b417420d406f8e55f1c1cd0d8ea812aa5b250`.
The browser and desktop receivers measured the decoded audio from Android.
Android's emulator console recording supplied the reverse-direction audio.

| Android network | Network switch | Two receiver windows after switch | Remote clients hearing Android in all thirds | Remote tones heard by Android in all thirds | Measured speaker samples in listening window |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mobile only | 0.701 s | 18.948 s | 4 of 4 | 4 of 4 | 92.76% |
| Wi-Fi with mobile available | 4.373 s | 9.345 s | 4 of 4 | 4 of 4 | 92.55% |
| Wi-Fi after withdrawing mobile | Already selected | Separate media and chat checkpoint | 4 of 4 | 4 of 4 | 91.79% |

The four receivers each detected Android speech at least 14 times per third
across these checkpoints. Android detected each remote tone in at least 89
100 ms windows per third. All video and chat checks passed. The virtual
speaker clock fell below the required 95% sample coverage per third, so the
overall trial reported a shortfall. For the 29.229, 31.224 and 33.408
second listening windows, the corresponding full recordings yielded
28.584, 30.697 and 32.461 seconds of decoded samples. The coverage
calculation counts overlapping frame times once and excludes gaps. The result qualifies framework speech injection for
the signed client in this emulator. Physical handset pickup and cellular
handoff require a separate trial.

A separate five-caller room repeated the ordinary desktop interruption
with signed Android 0.6.192 and the same 0.1.197 desktop and web build.
The same input policy passed at baseline and after recovery. All four
renderers detected Android speech in every third, including the restored
desktop, which first heard it 7.373 seconds after return. Following an
8.626 second interruption, two consecutive room media windows passed at
16.732 seconds. The Android console produced 77 Vorbis frames of 1,024
samples at 44.1 kHz. They contained 1.788 seconds of audio over at least
28.820 seconds of recording, with a median 348 ms gap between frames.
Only 6.23% of the listening window had decoded speaker samples. The
fixture measured pre- and post-interruption audio on 16 of 20 directions.
The four directions received by Android lacked speaker tone observations.

### Physical GrapheneOS handoff

Use a disposable room on a public Link edge. Join with a physical GrapheneOS
phone, a desktop and three browser callers, including a guest. Record the
client versions, GrapheneOS build and Node release. Leave the other four
callers on their original networks for both handoffs.

1. On Wi-Fi, have each caller speak and move on camera. Verify that the phone
   hears and sees each person and that all four hear and see the phone. Send
   chat both ways. Pass the screen share between two callers.
2. Open **More → Connection details** on the phone, desktop and three browsers. For each
   other device, note the selected media route and transport, bytes received
   and decoded frames twice, at least two seconds apart. Use the local node
   dashboard to note Spry allocations and Link streams at the same time. A
   change in these totals alone cannot identify a particular caller's route.
3. With mobile data enabled, turn off Wi-Fi on the phone. Start a stopwatch at
   the switch and note when Android shows mobile data. Have callers say short
   numbered phrases and keep their cameras moving. Time the first intelligible
   phrase and first moving picture in each direction for each phone–peer pair.
   Ask the other callers whether their conversations with each other broke up.
   Send a new chat message each way and repeat the connection readings.
4. Enable Wi-Fi and repeat. Keep the same room and call open through a TURN
   credential renewal. Note any manual rejoin, one-way sound, video flash or
   stalled picture at its elapsed time. If a path never recovers, record the
   time observation ended. If a path stays usable, record continuous media.

Use one row per direction for each handoff. Give participants local labels
such as `phone`, `desktop` and `guest-1`. Record unavailable readings as
`unknown`. The route shown as **Last selected** belongs to the preceding
connection. Compare current observations from both ends with the node
counters before attributing a freeze to the relay.

| Switch | Sender → receiver | First speech | First motion | Selected routes before → after at both ends | Chat / rejoin / flash |
| --- | --- | --- | --- | --- | --- |
| Wi-Fi → mobile | phone → desktop | | | | |
| Wi-Fi → mobile | desktop → phone | | | | |

The field result needs two-way intelligible speech, moving video and delivered
chat after both switches, with all five callers still in the original call.
Keep any interruption duration alongside the result. Repeat with a second
room on the same node, then on separate hosts, before increasing the supported
headcount. [How the clients report selected routes](https://github.com/forgesworn/kithmoot/blob/main/docs/call-connection-details.md)

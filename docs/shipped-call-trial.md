# Shipped-client recovery trial

A browser keeper, two browser guests, the signed macOS desktop and signed Android share one disposable Link home node. The browser profiles load the bytes deployed to KithMoot's public web app. The macOS package opens its own renderer and uses its own temporary user profile. APK tests use the Android 35 ARM64 emulator with its default camera effect.

## Run the trial

Use the two-Mac [RC5 setup](rc5-call-trial.md#repeat-the-source-built-rc5-trial). The coordinator needs the managed Linux ARM64 room image and the Link relay executable built at `e589d449`. The KithMoot checkout must contain the tag for the selected release. The fixture defaults to the newest verified client release in `tests/mixed-call/client-releases/`. It fetches the RC5 adapter, that release’s macOS archive and matching public web files, and the Android 0.6.192 APK. It checks the archive digests, Apple signing identity and the complete deployed web tree before admitting clients.

```sh
TMPDIR=/tmp python3 -B tests/mixed-call/fixture.py \
  --m4 "$EMULATOR_SSH_HOST" --kithmoot "$KITHMOOT_CHECKOUT" --relay "$LINK_RELAY_ELF"
```

For a single-Mac trial, replace `--m4 "$EMULATOR_SSH_HOST"` with `--local-emulator` on an Apple Silicon Mac with the same Android SDK/image, Docker, KithMoot driver checkout, relay and decoder tools. The disposable AVD connects directly to the coordinator’s loopback edge on port 19443. The fixture performs the same APK verification, AVD ownership checks and cleanup. The `fixture-room` record identifies the emulator host mode and the selected virtual speaker source.

Use `--local-emulator --host-gpu` to compare Android rendering on the Mac’s GPU. The fixture boots the same four-core, 3072 MiB guest with `-gpu host`. After boot it checks the owned guest’s SurfaceFlinger GLES renderer for the Apple GPU model. A software fallback or an unrecognised renderer fails setup. The `fixture-room` record identifies the requested mode, and `android-gpu` records the observed model and whether the driver reported Metal. The default remains `swiftshader_indirect`. Use the same selection on each side of a comparison.

For a downstream speaker measurement on that Mac, install `grpcurl` and run the ordinary or handoff case with `--android-input framework --grpc-speaker`. The fixture opens an authenticated gRPC service on the disposable AVD’s loopback interface and reads the emulator’s PCM output through the SDK’s `EmulatorController.streamAudio` method. The report records the selected emulator output alongside the signed app’s playback inside the Android framework and the emulator console’s own recording. Use `--widen-framework-speaker-ring` to reproduce the larger, digest-checked buffer in the disposable Android 35 image. The calibration exercises four known frequencies at scheduled times. The five-caller preflight repeats the measurement with all four senders playing. Each measurement requires actual sample coverage of at least 95% of every third. First-sound timing also allows for queued audio and the observed maximum gap between packets.

Add `--skip-console-diagnostic` alongside `--grpc-speaker` to omit the console’s video and audio recording and reduce capture work on the coordinator. The Android framework playback tap and authenticated gRPC speaker still run with the same calibration, preflight and recovery gates. The fixture manifest records the selection, and each diagnostic receipt carries `status: skipped-by-option`.

The command runs three independent calls. The first takes the desktop briefly offline. The second keeps it offline until all four desktop TURN credentials expire. In the third, the operator replaces the certificate during the call. Each gets a new node identity, room, desktop profile, browser profiles and Android AVD. Use `--ordinary-only`, `--expiry-only` or `--rotation-only` to select a single case. To compare a source revision in the same scenario, also supply `--kithmoot-revision COMMIT`.

For an offline copy of the release inputs, pass `--desktop-zip`, `--apk`, `--adapter-package` and `--shipped-web`. The last argument is the complete deployed `j/` directory. Use `--client-release 0.1.195 --android-release 0.6.191` to repeat the original release trial. Supply its archived web directory once the public app moves on. The original deployment contains 625 files and its tree digest is `5c6e7b3693657e22971da6b9335f82978f2459561d7834a8e1b69a97f14e1593`.

### Signed candidate before publication

Use `--candidate-release /path/to/record.json --desktop-zip /path/to/archive.zip --shipped-web /path/to/j` with the same fixture command. The trusted local JSON uses the fields in the [0.1.195 record](../tests/mixed-call/client-releases/0.1.195.json). Supply the full local driver commit in the record. Candidate trials need no published tag. Both local artefacts are required, and the evidence log labels them as candidates.

The web tree digest covers every regular file in POSIX relative-path order. For each file, hash its UTF-8 path, one NUL byte and the raw 32-byte SHA-256 of its contents into the running SHA-256. The inventory count includes `sw.js`. The extra paths are deployed files absent from both the driver's `app/public` tree and the service worker's precache. Once a release is published, verify its archives and public deployment and add its record under `client-releases/<version>.json`.

The ordinary-outage and mobile-handoff trials use file-backed Android audio. On the M4 they require the SDK’s Android 35 default ARM64 system image revision 2 on APFS. The fixture clones that image into the run directory, verifies the logical vendor partition and increases the emulator audio HAL buffer from 32 to 128 ms. A five-caller workload can overrun the stock buffer and make Android insert silence. The fixture verifies the running guest’s setting and removes the clone with the AVD.

### Select the Android package

The Android default is 0.6.192. To repeat the 0.6.191 trial, pass `--android-release 0.6.191`. The fixture checks the APK digest, production signing certificate, application ID, version name and version code using the coordinator’s Android SDK Build Tools (`apksigner` and `aapt`). It verifies the installed base APK digest on the disposable emulator’s primary profile. The published checksums and signing identity are recorded in the [KithMoot release metadata](https://github.com/forgesworn/kithmoot/blob/v0.1.196/site/android-release.json).

To exercise a signed Android candidate, add `--android-candidate /path/to/record.json --apk /path/to/candidate.apk` to the mixed-client command. Supply a trusted record in the format of the [published Android record](../tests/mixed-call/android-releases/0.6.191.json) using the candidate’s actual version, version code and SHA-256. The candidate must carry the established application ID and production signer. This selection works with `--kithmoot-revision`, `--client-release` and `--candidate-release`.

After publication, independently verify the published APK before adding its record under `android-releases/<version>.json`. Records become selectable immediately. Changing the default is a separate edit after the published release and field verification.

### Running the current signed clients

To repeat the hardware-accelerated M4 comparison, select the signed desktop, web and Android releases explicitly. Run once with `--ordinary-only` and once with `--handoff-only`. The baseline uses the same command with `--client-release 0.1.198`. Both releases require their own archived web files once the public site advances.

```sh
--client-release 0.1.199 --android-release 0.6.194 --android-input framework \
  --local-emulator --host-gpu --grpc-speaker --widen-framework-speaker-ring \
  --skip-console-diagnostic
```

Before callers join, the fixture plays a timed four-tone sequence on the disposable emulator. Once five callers are exchanging media, it checks all four remote tones again for twelve seconds. The `android-speaker-calibration` and `healthy-five/android-speaker-preflight` records report sample coverage and tone detections on Android's communication playback mix and on the emulator's virtual speaker. Each recorder must cover at least 95% of each third to qualify its own timing. The room's endpoint verdict also requires the tones at the virtual speaker. A local framework trial with `grpcurl` can pass `--grpc-speaker` to select the emulator’s authenticated `streamAudio` output. Its parallel console recorder provides an independent diagnostic. `--widen-framework-speaker-ring` selects the larger PCM ring for a separate emulator comparison.

During recovery, `<stage>/reconnect-stages` times the room socket, access response, TURN credentials, negotiation, peer connection and first positive audio sample against the same network event. Each direction includes its own baseline and clock qualification. Missing transitions may indicate the existing connection survived. Check the peer instance before calculating intervals between transitions. A missing or unqualified first sound has no elapsed-time estimate.

Each `<stage>/chat-probes` record identifies the sender, the send actions and the recipients for each unique test message. A sender's own chat entry and a remote client's received entry are recorded separately. The timestamps give the first time the fixture observed the entry. On Android this includes the time needed to open the conversation and read its accessibility tree. The `recoveryChat` entry in the trial summary retains these results.

## Read the measurements

The three browsers and Electron report the first observed increase in incoming audio packets and audio energy, and the first increase in decoded camera frames, for each peer. The clocks start at the first observed desktop listener readiness or the first successful check of the replacement certificate. Signed access, fresh TURN credentials, signalling and ICE transitions have separate timestamps. Two consecutive full media windows, Android's decoded-frame counters and chat arriving on all five clients provide the end-to-end checks. Android exposes each sender’s decoded camera frames in its connection sheet. The [physical field trial](room-capacity.md#first-party-path-to-larger-rooms) checks audio through the handset’s speaker and microphone and recovery when switching between Wi-Fi and mobile data.

### Align signalling, repair and sound across clients

Use `--client-release 0.1.198 --android-release 0.6.194` with either `--ordinary-only` or `--handoff-only`. The 0.1.198 public web inventory has 632 files, including the four content-addressed camera runtime files. Select the Android release explicitly when reproducing this pairing.

Both scenarios arm the four renderer analysers and Android virtual speaker before the fault. Each `/reconnect-stages` record uses milliseconds from the first observed desktop listener readiness, the coordinator observing Android’s new default network, or the coordinator observing withdrawal of mobile data on the final Wi-Fi-only checkpoint. Negative values precede that observation. `faultMs` locates the observed desktop cut or the request to change the Android network. The Android control script runs on the coordinator and observes the guest through ADB. Polling introduces delay between the actual switch and its observation.

The desktop readiness probe reads the owned nginx sidecar’s TCP table for a listening socket on port 443. The `/listener-readiness` event keeps the Docker start request and completion, the earliest possible readiness, and the start and completion of the first positive probe. The earliest bound is the last negative probe’s start or, if there was no negative probe, the Docker start request. The positive probe’s completion provides the latest bound and the recovery reference. `interruptionBoundsMs` gives the interval from the observed cut to those two boundaries. To bound elapsed recovery from actual listener readiness, add `readinessBoundMs` to the time measured from the positive observation. The probe verifies the listening socket. Signed access and TURN response checks time when those operations succeed.

For each renderer the report gives room-socket close/open times and successful signed access and TURN credential responses. For each named direction it gives the first observed SDP signalling transition, peer connection entering connecting and connected, and first positive receiver sound. Instance numbers distinguish replacement renderer connections. Other events remain in `/first-media`. A maintained socket or peer may have no transition. The signed Android app supplies anonymous native signalling, transport and repair events in `/android-repair`, with its clock round trip and process continuity. Its anonymous link numbers cannot identify a remote sender.

`firstObservedSoundMs` shows the raw post-reference observation. `qualifiedFirstSoundMs` requires a pre-fault positive sample and consistent renderer-to-coordinator clock offsets across the window, or a passing Android speaker capture-duration and per-third coverage check. It excludes detections whose analysis window straddles the time reference within measured clock uncertainty and requires a pre-fault observation clear of that uncertainty. The first qualifying detection must fall inside the recovery budget. A room window completing after its deadline is logged as late. The report lists the eight affected directions and any missing qualified sound timings. It preserves the offset measurements, their round trips, actual renderer sampling gaps and speaker coverage. A sound observation can include buffered audio. The repeated media windows, post-recovery native checks, waveform and chat gates keep their independent results. The handoff additionally repeats its sustained-microphone and sustained-speaker checks after recovery.

### Measure receiver audio during a short desktop outage

The ordinary five-caller scenario also samples audio and camera at the receiving clients throughout a short interruption. Run each repetition in a new room using `--ordinary-only`. Keep the Android version constant and reverse which desktop/web version goes first on alternate pairs. The coordinator needs `ffmpeg` to decode the emulator's virtual speaker output.

For five pairs, run the releases in the order A/B, B/A, A/B, B/A, A/B. This Bash example uses the public client release pins and fixes Android at 0.6.192. Place each verified macOS archive and archived web tree under its version in `RELEASE_INPUTS`. Set `RESULTS` to a new directory for this series. Each file contains one complete attempt including setup or call failures.

```bash
mkdir "$RESULTS" || exit 1
versions=(0.1.196 0.1.197 0.1.197 0.1.196 0.1.196 0.1.197 0.1.197 0.1.196 0.1.196 0.1.197)
for index in "${!versions[@]}"; do
  version=${versions[$index]}
  log="$RESULTS/$(printf '%02d' "$((index + 1))")-$version.log"
  TMPDIR=/tmp python3 -B tests/mixed-call/fixture.py --ordinary-only \
    --m4 "$EMULATOR_SSH_HOST" --kithmoot "$KITHMOOT_CHECKOUT" --relay "$LINK_RELAY_ELF" \
    --android-release 0.6.192 --client-release "$version" \
    --desktop-zip "$RELEASE_INPUTS/$version/KithMoot-$version-mac-arm64.zip" \
    --shipped-web "$RELEASE_INPUTS/$version/j" > "$log" 2>&1
  echo "$version run $((index + 1)) exited $?"
done
python3 -B tests/mixed-call/summarise-outages.py "$RESULTS"/*.log > "$RESULTS/receiver-observations.json"
```

To investigate virtual microphone dropouts, add `--observe-android-audio` to an ordinary-only trial. The fixture's filtered reader on its named emulator counts PCM read errors, inserted-silence notifications and signed-app recorder lifecycle events. Compare the `first-cut/android-audio-input` report with `first-cut/receiver-media` at the same boundaries. Check the clock round trips, reader health and signed process continuity before attributing a loss to the virtual input.

The three browsers and signed desktop tap each remote track into an output-free Web Audio analyser. A sample counts as signal when the unmuted decoded track reaches −50 dBFS RMS. The sampler targets 120 ms between observations. A separate WebRTC stats reader checks for an increase in decoded camera frames. The report gives actual sampling intervals and clock round trips by receiver. Browser observations refer to the decoded remote track, ahead of any physical speaker.

The four browser/Electron callers each transmit a different tone. The emulator repeats a locally synthesised spoken phrase through its WAV microphone. The M4 macOS sandbox denies the process access to physical microphones. Both QEMU audio devices use files in the disposable emulator directory. The runner reads the virtual speaker WAV bytes written between its start and stop observations. The runner seeks each source tone in 100 ms windows with a Hann window, a −50 dBFS RMS floor and rejection of adjacent frequencies. Speaker timing requires decoded samples to cover at least 95% of each third of the listening interval. The report retains coverage when the recording falls short. The start/stop round trips and the difference between PCM duration and wall time expose clock error. A virtual audio clock that advances slowly can shift the tone times and leave part of the wall-clock interval unobserved. Fixture cleanup deletes the recording and the WAV files with the disposable emulator. The Android connection sheet additionally reports decoded frames by caller on selected TURN/TLS paths. Its two-second refresh and scrolling make the first observed native frame advance a coarser upper bound.

The `first-cut/receiver-media` event reports every direction. Audio times start at the first observed desktop listener readiness. Each receiver includes its last positive sample before the cut, first positive sample after that reference, and longest interval without a positive observation up to the end of sampling. A positive-detection gap includes sampling delay and any gap in the source. A receiver can also play buffered audio. These timestamps describe the observations at that receiver. A missing pre-cut signal leaves its gap unavailable. Quiet samples and missing tracks are counted separately on the renderers. The ordinary waveform gate requires a positive sample before the cut and after the readiness observation on each of the 20 named directions. The report lists the missing directions for each boundary and those without a positive sample in the final third. It allows a disconnected desktop to be quiet during the interruption. The two-window room gate checks advancing RTP audio and camera statistics. Android frame counters, chat and signalling have separate checks. A room can pass these checks even when a remote waveform stays below the audio threshold.

## KithMoot 0.1.195 and Node RC5

The signed desktop reported version 0.1.195 with Electron 44.9.3. Its archive SHA-256 began `f8d4daa3`, the Android APK `7a121e81` and the Linux ARM64 adapter `6a985a75`. Fetching the web app from the public origin reproduced the complete tree hash above. Each scenario used a separate room.

| Desktop outage | Time offline | All four desktop peers first observed with incoming audio energy and decoded camera | Two consecutive complete room windows |
| --- | ---: | ---: | ---: |
| Short | 9.245 s | ≤14.247 s | 20.750 s |
| All four active TURN logins expired | 194.503 s | ≤54.918 s | 60.043 s |

During the longer cut, all six media directions between the three browsers and all three remaining Android links advanced at the midpoint. All four desktop logins expired offline. Signed access and the new credential arrived 1.325 s and 1.369 s after the restart request. All four selected desktop connections then used newly minted credentials. The last desktop peer reached connected at 39.740 s after listener return. The largest gap between media samples was 13.986 s, so the observed media times are upper bounds.

The three unaffected browsers logged four room WebSocket closes during the short outage and its recovery. They logged 68 during the long outage itself and another three after listener return. The keeper has two room sockets. This gives the isolated-peer signalling change a directly observable comparison.

### Certificate replacement on 0.1.195

The operator installed a fresh leaf for both names with the existing key and issuing CA. HTTPS and TURN/TLS presented the replacement within 1.859 s of the request. Spry and the gateway restarted, and all 25 original relay allocation sockets disappeared.

All media paths advanced in the window from 61.268 to 70.422 s after the new certificate was served. The next windows lost the keeper’s Android path while the 12 web and desktop directions continued to carry audio and camera. Several replacement connections appeared for the same Android peer. The trial missed the two-consecutive-window check within its 120 s budget. At the later Android checkpoint, all four senders advanced by 21–45 decoded frames. Messages from the keeper and desktop reached Android, and its reply reached all four other clients.

## Isolating the desktop and web change

With the [desktop and web change](https://github.com/forgesworn/kithmoot/pull/953) built from `6668328a` and Android still on 0.6.191, the short outage lasted 8.809 s. The three unaffected browsers kept their room sockets open throughout. The last desktop peer showed incoming audio energy and decoded camera by 18.737 s, and two full windows completed at 29.988 s. Android decoded all four senders and exchanged chat. This run took longer than the signed 0.1.195 short-outage run.

During a separate 108.569 s interruption, all four desktop TURN credentials expired and the other callers continued sharing media. The unaffected browsers logged one room socket close during the cut and one after it. All four desktop peers acquired new credentials. Each showed incoming audio energy and decoded camera by 71.292 s, but the keeper and desktop repeatedly lost their shared path. The 120 s check missed two consecutive complete windows, and Android showed advancing frames for only two senders at the later checkpoint. One run of each build is too little to estimate typical recovery time.

In the certificate trial, both listeners served the replacement leaf within 2.259 s. All 26 original allocation sockets closed. The room reached two complete media windows 26.682 s after the certificate changed and had 28 new allocation sockets. Android decoded all four senders, received the keeper’s and desktop’s messages and sent a reply to all four.

## Signed desktop and web 0.1.196 with Android 0.6.192

The fixture used the notarised macOS archive (`bab595a8…`), the complete 625-file production web build (`5b31b0d0…`) and the production-signed Android APK (code 215, `cf8edb9b…`). It also checked the hash of the installed APK on Android 35. Each scenario started in a fresh room with all five callers.

A short desktop outage lasted 8.551 s. All four desktop paths showed incoming audio energy and decoded camera by 19.588 s after the listener returned. Two full room windows completed at 24.879 s. All three unaffected browsers kept their signalling sockets open. Android independently decoded 33–43 additional frames from each sender and received both recovery messages.

The desktop then spent 214.012 s offline in a separate room, long enough for all four original TURN credentials to expire. At the midpoint, all six directions between unaffected browsers and their three Android links still carried media. No signed access or mint succeeded during the cut. After the restart request, signed access took 3.080 s and the first fresh credential took 3.118 s. All four new desktop connections selected fresh credentials. Incoming audio energy and decoded camera advanced on all four by 39.548 s after the listener returned. Two full room windows completed at 47.229 s. The unaffected browsers recorded zero room socket closes during the cut or recovery. Android subsequently decoded 32–47 additional frames from each of the four senders and received both messages.

Both listeners served the replacement certificate within 1.758 s. All 28 original allocations closed. The call reached two complete windows 42.587 s after the new leaf was served, with 28 replacement allocations. Android’s diagnostic recorded four transport failures, four failure-triggered repairs and four connected replacements in the same app process. The native checkpoint showed all four senders advancing by 30–43 decoded frames. Both recovery messages reached Android and its reply reached the other four clients.

In a separate offline Android 35 upgrade check, 0.6.191 created and reopened a saved Bluetooth-only room. Installing the signed 0.6.192 APK in place preserved the app UID and original install time. The same saved room reopened from Chats. Both installed APK hashes matched the signed release inputs.

The fixture enables the Android app's opt-in `KithMootRepair` tag on the disposable AVD before launch. Android 0.6.192 candidates that emit the tag can report a connection's signalling and transport states and the app's stated reason for requesting repair. The `<scenario>/android-repair` row records native process age when available, clock calibration round trip, process continuity and event times relative to listener return or the replacement certificate becoming available. Negative times fall before that reference. Each `nativeLink` number identifies one object within the observed app process. The tag carries no remote peer identity or retry count. A fresh link alone cannot establish who initiated a replacement.

The reader retains up to 4,096 recognised events in memory and has a 15-minute device-side timeout. Its output includes dropped-event and reader-stop indicators. Older APKs can yield an empty trace. Media and chat gates use the same sampling and pass criteria on both versions.

## Repeated short desktop outage on 0.1.196 and 0.1.197

On 30 November 2026 each trial started a fresh five-caller room with signed macOS desktop, three copies of its matching public web build and the same signed Android 0.6.192 APK on an M4 Android 35 emulator. The five pairs alternated their starting version. Each interruption stopped only the desktop listener for approximately eight seconds. The record includes per-direction observations, sampler timing and the full hashes of the verified inputs. [Machine-readable trials](../tests/mixed-call/results/2026-11-30-short-outages.json)

The eight desktop directions consist of the desktop receiving from the four other callers and those four callers receiving from the desktop. The other twelve directions join two callers who remained online. The audio column gives the latest first positive reading among the measurable desktop directions. The video column gives the latest observed decoded-frame advance across those eight directions. The room column ends when two full RTP and camera windows pass. The unaffected browser gap includes sampling delays across the six tone-carrying directions between the three browsers. The WAV offset compares the end of the recorded Android audio with the coordinator’s stop time. A negative value means the virtual speaker PCM clock covered less time than elapsed on the coordinator. All times in the table are seconds.

| Pair and release | Cut | Audio directions with pre/post signal | Desktop audio (directions) | Desktop video | Two room windows | Unaffected browser audio gap | Android WAV offset | Unaffected socket closes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 · 0.1.196 | 8.45 | 16/20 | 17.02 (7/8) | 16.53 | 26.90 | 1.17 | -1.15 | 0 |
| 1 · 0.1.197 | 9.06 | 16/20 | 17.08 (7/8) | 18.95 | 29.40 | 2.22 | -1.43 | 0 |
| 2 · 0.1.197 | 8.52 | 16/20 | 11.82 (7/8) | 12.14 | 22.03 | 1.78 | -0.08 | 0 |
| 2 · 0.1.196 | 8.55 | 16/20 | 19.56 (7/8) | 20.59 | 31.44 | 1.29 | -11.03 | 0 |
| 3 · 0.1.196 | 8.60 | 16/20 | 14.27 (7/8) | 16.65 | 61.70 | 9.16 | -4.16 | 0 |
| 3 · 0.1.197 | 8.37 | 12/20 | 6.03 (6/8) | 10.28 | 15.11 | 0.75 | -24.65 | 0 |
| 4 · 0.1.197 | 8.46 | 16/20 | 15.64 (7/8) | 17.19 | 24.28 | 0.65 | -3.75 | 0 |
| 4 · 0.1.196 | 8.38 | 16/20 | 9.08 (7/8) | 12.62 | 15.03 | 0.57 | -0.99 | 0 |
| 5 · 0.1.196 | 8.37 | 16/20 | 14.55 (7/8) | 19.54 | 21.42 | 0.81 | -0.06 | 0 |
| 5 · 0.1.197 | 8.53 | 16/20 | 17.83 (7/8) | 21.85 | 25.10 | 0.77 | -0.09 | 0 |

All ten rooms passed both media windows. Android decoded all four remote cameras and received both recovery messages in every room. All 200 directed camera observations showed advancing frames. The three unaffected browsers recorded zero room-socket closes. Two-window recovery had a median of 26.90 s (15.03–61.70) on 0.1.196 and 24.28 s (15.11–29.40) on 0.1.197. The newer build reached this gate sooner in two of the five matched pairs. Five runs per release give little precision for a typical call.

On the six desktop/browser directions, the latest first positive audio reading had a median of 14.27 s on 0.1.196 and 15.64 s on 0.1.197. For all eight desktop camera directions the medians were 16.65 s and 17.19 s. Signed access returned at medians of 2.93 s and 3.34 s after the listener, and the first fresh credentials at 4.17 s and 3.78 s. The last desktop connection reported connected at medians of 14.22 s and 15.47 s.

One baseline room took 61.70 s to confirm both full windows. During that room the keeper went 9.16 s between positive readings from guest 2. Guest 2’s samples from the keeper stayed below threshold over a 6.56 s span. The longest gap between observed decoded-frame advances on that unaffected pair was 10.05 s. Browser sampling itself paused for up to 4.50 s on that release and up to 2.22 s on 0.1.197. The largest renderer clock round trip was 0.44 s. Native connection-sheet readings for an individual sender could be 21.20 s apart.

The speaker recorder and renderer probes found pre-cut and post-return audio on 156 of 200 directed observations. The four Android-sourced waveforms in each room peaked between −94.8 and −66.1 dBFS, below the −50 dBFS threshold throughout. During the fourth arm Android’s emulator audio HAL logged failed PCM reads followed by insertion of 16 ms of silence. An isolated WebRTC call with the same synthetic speech had decoded audio at −11.4 dBFS. The signed APK’s virtual uplink had insufficient signal in these ten rooms for a recovery-time estimate.

The Android speaker contained all four caller tones before and after the cut in nine rooms. In pair three’s 0.1.197 arm the virtual writer produced 1.718 s of PCM over 26.37 s of coordinator time, leaving all four post-cut speaker observations unavailable. Only three recordings finished within one 100 ms analysis window plus the start/stop clock round-trip uncertainty. The other recordings establish tone presence where observed, with uncertain wall-clock placement. Missing PCM cannot distinguish silence from a recording gap.

Three 0.1.196 calibration rooms used earlier microphone or recorder settings. A separate 0.1.197 pilot used the initial web promotion `d669df20` and reached both room windows in 24.05 s. The five counted 0.1.197 rooms all used the final 631-file tree `d0247263`. One scheduled fixture was cancelled before its room opened. A 0.1.196 room and a 0.1.197 room failed during admission before reaching the cut. Their retries used new rooms. The accompanying record retains those seven excluded attempts and all ten completed outages.

## Repeated outage with a wider Android emulator audio buffer

A second series on 30 November 2026 used the same signed inputs, cut and five callers. Each fresh Android 35 guest verified its enlarged audio HAL buffer before joining. A signed five-caller handoff had already demonstrated that this configuration could deliver sustained speech. The order was fixed before the second series started. Each of the five pairs began with the opposite version from its corresponding pair in the first series. [Per-direction values, speaker coverage and HAL observations](../tests/mixed-call/results/2026-11-30-widened-audio.json)

The room column gives seconds from the return of the desktop listener until two complete RTP and camera windows passed. Raw waveform counts require positive audio on both sides of the interruption. The next column also requires the Android speaker to have decoded audio covering at least 95% of each third of the measured interval, with the expected total sample duration. When this check fails, the four paths received on Android cannot qualify for timing. Browser and Electron observations remain independently timed. Each of the three unaffected Android uplink paths can qualify for the “all thirds” column when its receiving browser detected speech at least once in each third. Pauses inside a third remain possible.

| Arm and desktop/web | Room (s) | Pre/post audio | With clock coverage | Android uplink pre/post | Unaffected uplinks, all thirds | Uplinks in final third | Android speaker coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 01 · 0.1.197 | 25.70 | 19/20 | 19/20 | 3/4 | 0/3 | 0/4 | 98.77% overall, 96.32% minimum third, pass |
| 02 · 0.1.196 | 39.02 | 20/20 | 20/20 | 4/4 | 3/3 | 4/4 | 98.52% overall, 95.57% minimum third, pass |
| 03 · 0.1.196 | 20.94 | 20/20 | 16/20 | 4/4 | 3/3 | 4/4 | 98.26% overall, 94.79% minimum third, miss |
| 04 · 0.1.197 | 26.45 | 20/20 | 16/20 | 4/4 | 3/3 | 4/4 | 97.99% overall, 93.97% minimum third, miss |
| 05 · 0.1.197 | 17.80 | 16/20 | 12/20 | 0/4 | 0/3 | 0/4 | 97.43% overall, 92.30% minimum third, miss |
| 06 · 0.1.196 | 27.13 | 20/20 | 20/20 | 4/4 | 3/3 | 4/4 | 98.56% overall, 95.67% minimum third, pass |
| 07 · 0.1.196 | 20.74 | 20/20 | 16/20 | 4/4 | 3/3 | 4/4 | 97.72% overall, 93.17% minimum third, miss |
| 08 · 0.1.197 | 32.69 | 20/20 | 20/20 | 4/4 | 3/3 | 4/4 | 98.79% overall, 96.36% minimum third, pass |
| 09 · 0.1.197 | 29.14 | 16/20 | 16/20 | 0/4 | 0/3 | 0/4 | 98.87% overall, 96.62% minimum third, pass |
| 10 · 0.1.196 | 16.55 | 16/20 | 16/20 | 0/4 | 0/3 | 0/4 | 100.00% overall, 100.00% minimum third, pass |

All ten rooms reached two complete RTP and camera windows, exchanged the recovery chat and showed all four incoming cameras advancing at Android. All 200 directed camera observations advanced. The three unaffected browsers recorded zero room-socket closes. The frozen fixture recorded six overall passes. The other four reached the room gate and missed the speaker-recording timing check. Replaying the later 20-direction waveform gate on the unchanged observations gives six waveform passes. Three rooms met both the waveform and speaker-coverage checks. All ten reached their outage on the first setup attempt.

Median two-window recovery was 20.94 s (16.55–39.02) on 0.1.196 and 26.45 s (17.80–32.69) on 0.1.197. The newer build was quicker in two of five pairs. The latest first audio on the six browser/desktop directions had medians of 10.27 s and 16.57 s. All eight desktop camera directions had medians of 14.82 s and 19.70 s. The largest gap in unaffected browser waveform observations was 1.99 s. The largest actual renderer sampling gap was also 1.99 s, with a maximum 0.40 s clock round trip. Native camera readings for a sender could be 21.22 s apart.

The probes found pre-cut and post-return waveforms in 187 of 200 directions. Requiring the speaker transport check for native receive timings leaves 171. All 40 incoming Android speaker paths had pre/post tones. All four Android-sourced receivers still had speech in the final third in six rooms. In the first room, the three unaffected receivers’ last native speech samples fell between 12.66 and 14.74 s after listener return. The native link reported connected at 13.68 s. Those intervals overlap. This room had no clock-aligned audio HAL trace.

A separate read-only observer covered the full measurement window of arms 03–10. It counted PCM read errors and explicit silence insertions on the disposable emulator and used one-second bins around the desktop cut. Five arms with sustained native speech recorded 0.688–0.928 s of inserted silence over 29.978–41.810 s, with one PCM I/O error across those arms. Three arms with missing post-return Android speech had sustained virtual input failure on both client releases.

| Arm | Observed interval | HAL silence notifications summed | PCM I/O errors | Ten seconds before the cut |
| --- | ---: | ---: | ---: | ---: |
| 05 · 0.1.197 | 26.568 s | 26.320 s | 180 | 0.144 s inserted |
| 09 · 0.1.197 | 38.335 s | 38.336 s | 262 | 10.000 s inserted |
| 10 · 0.1.196 | 26.036 s | 26.032 s | 179 | 10.000 s inserted |

In arm 05 the first second after the cut already contained four PCM errors and 592 ms of inserted silence. Arms 09 and 10 were replacing virtual input with silence before the cut. Each of these three arms had another 10.000 s of reported insertion during the ten seconds after the measurement window. Summed event durations can cross a wall-clock bin boundary. The six arms with signed-app recorder lifecycle logging, 05–10, each saw one recording start and no recorder stop, restart or read error. The HAL observer’s independent end-of-window clock check agreed within 71 ms.

Future runs can collect comparable signed-process and HAL counts with the ordinary trial’s optional `--observe-android-audio` flag. The eight historical HAL traces above came from the independently clocked side observer. The signed-room and receiver observations came directly from the fixture in every arm.

## Short outage with Android framework speech input

The final five-pair comparison on 30 November 2026 fixed the signed Android client at 0.6.192 and repeated the same desktop interruption with verified 0.1.196 and 0.1.197 inputs. To repeat it, use the ordinary-only fixture command above with `--android-input framework` and the matching Android 35 system stubs. Start the first pair with 0.1.197 and reverse the order in each subsequent pair.

The signed Android 0.6.193 handoff qualified the input before these rooms. Android reported an unsilenced 48 kHz virtual audio device for the signed call, and all four other callers detected Android speech in every listening third at each handoff checkpoint. The emulator console recorded the receiving speaker on a separate clock. A speaker recording qualifies for wall-clock timing only when its actual decoded samples cover at least 95% of every third and satisfy the capture-duration check.

The first reached 0.1.197 ordinary outage was designated arm 01 before it ran. The complete series counts each room that reached the intended interruption, including partial measurements and failed fixture checks.

The record contains the original fixture outcome, verified input route at each checkpoint, missing waveform directions, decoded camera times and audio-frame coverage. The later waveform gate was also replayed on these archived observations. [Full per-direction results](../tests/mixed-call/results/2026-11-30-framework-audio.json)

| Arm and desktop/web | Two room windows (s) | First Android speech on repaired desktop (s) | Raw audio before/after | Audio with speaker-clock coverage | Android speaker paths with pre/post tone | Actual speaker frame coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 01 · 0.1.197 | 16.73 | 7.37 | 16/20 | 16/20 | 0/4 | 6.23% |
| 02 · 0.1.196 | 16.66 | 7.10 | 16/20 | 16/20 | 0/4 | 6.23% |
| 03 · 0.1.196 | 24.15 | 6.62 | 20/20 | 16/20 | 4/4 | 93.64% |
| 04 · 0.1.197 | 22.60 | 9.31 | 20/20 | 16/20 | 4/4 | 94.01% |
| 05 · 0.1.197 | 16.40 | 7.32 | 20/20 | 16/20 | 4/4 | 93.02% |
| 06 · 0.1.196 | 25.32 | 14.28 | 20/20 | 16/20 | 4/4 | 93.91% |
| 07 · 0.1.196 | 23.63 | 14.05 | 20/20 | 16/20 | 4/4 | 92.72% |
| 08 · 0.1.197 | 24.58 | 9.52 | 20/20 | 16/20 | 4/4 | 92.78% |
| 09 · 0.1.197 | 24.65 | 14.50 | 20/20 | 16/20 | 4/4 | 93.02% |
| 10 · 0.1.196 | 20.74 | 8.17 | 20/20 | 16/20 | 4/4 | 93.08% |

All ten rooms reached the planned outage on their first setup attempt. The signed app reported the unsilenced 48 kHz remote-submix input both before and after each cut. Every one of the 40 Android-sourced paths had received speech before the cut, after the listener returned and in the final third. The 30 paths from Android to the three unaffected browsers had speech observations in all three thirds. Renderer waveform peaks for Android ranged from −11.3 to −6.4 dBFS.

Both complete RTP and camera windows passed in every room and all 200 directed camera counters advanced. The three unaffected browsers recorded zero room-socket closes. Recovery chat passed in nine rooms. In arm 08 on 0.1.197 the desktop’s message passed the send-and-confirm check across the desktop and three browsers. The same check for the keeper’s message failed. The fixture did not retain the failing action or recipient. Android displayed one of the two recovery messages and reported only the count.

The median room-gate times were 23.63 s (16.66–25.32) on 0.1.196 and 22.60 s (16.40–24.65) on 0.1.197. The newer build reached this gate sooner in two of five pairs. The repaired desktop first received Android speech at medians of 8.17 s (6.62–14.28) and 9.31 s (7.32–14.50). Across the six desktop/browser directions the median latest first sound was 10.55 s and 12.23 s. Across all eight desktop camera directions the corresponding times were 12.33 s and 14.54 s. Five pairs per version leave the ordinary recovery-speed comparison inconclusive.

The longest gap between positive waveform observations on an unaffected browser-to-browser path was 1.56 s. On the final baseline arm, the keeper’s received Android speech had a 6.36 s gap, including a 5.01 s span of quiet samples. The synthetic source includes speech pauses. The largest renderer sampling interval was 1.56 s and the maximum clock round trip was 0.50 s. Android camera-sheet readings for an individual sender could be 21.30 s apart.

The probes observed audio before and after the outage on 192 of 200 directions. Eight rooms had positive readings on all 20 directions and passed the replayed waveform gate. The first two rooms had no confirmed pre/post tones in the Android recording. Each captured just 6.23% of the requested window. The other eight detected four tones on the Android speaker, with 92.72–94.01% of the requested window covered by real decoded audio frames. Every console recording fell short of the unchanged transport check, leaving 160 browser/desktop receiver directions with timing evidence and **zero qualified Android speaker timing runs**. All ten frozen fixture outcomes therefore remain shortfalls. The framework input supplied measurable Android speech in every arm on both signed desktop/web versions. Acoustic playout on a handset and a carrier handoff remain separate field measurements.

## M4 mixed-client recovery with signed Android 0.6.194

A signed 0.1.199 macOS desktop, three browsers running the matching web build and signed Android 0.6.194 shared one disposable node. Each checkpoint recorded the desktop’s and keeper’s messages on all five clients and Android’s reply on the four other clients. Android’s receipt time includes opening its conversation. The ARM64 adapter matched the public RC7 package. [Per-client results and setup attempts](../tests/mixed-call/results/2026-11-30-m4-signed-recovery.json) · [Lossless missing-interval arrays in microseconds](../tests/mixed-call/results/2026-11-30-m4-speaker-gaps.json.gz)

| 0.1.199 interruption | Two complete media windows | Qualified sound paths | Affected sound paths | Chat observations | Downstream PCM coverage during recovery |
| --- | ---: | ---: | ---: | ---: | ---: |
| Brief desktop listener outage, SwiftShader | 19.621 s | 20/20 | 8/8 | 14/14 | 97.39% |
| Brief desktop listener outage, Apple GPU | 21.270 s | 16/20 | 7/8 | 14/14 | 97.46% |
| Android Wi-Fi to mobile | 13.014 s | 20/20 | 8/8 | 14/14 | 99.74% |
| Android mobile to Wi-Fi | 4.366 s | 20/20 | 8/8 | 14/14 | 99.73% |
| Withdraw standby mobile on Wi-Fi | 4.347 s | 20/20 | 8/8 | 14/14 | 99.74% |

During the SwiftShader desktop outage, signed access returned 2.008 s after the fixture observed the TLS listener, and TURN credentials returned at 2.056 s. Android reached the desktop at 13.651 s and the desktop reached Android at 14.266 s, with respective timing margins of 33 ms and 568 ms. The listener-readiness bracket was 173 ms. Idle and five-caller speaker calibration passed with the SwiftShader guest and raw PCM selected. The independent console recorded 92.56% during recovery.

For the handoff, SurfaceFlinger reported the Apple M4 Max GPU and Metal. The fixture held the emulated CPU at four cores and memory at 3072 MiB. The raw endpoint passed the idle tone schedule and reached 99.75% coverage under five-caller load. Its three sustained recordings reached 99.74–99.75% while the fixture opened Android connection details, verified received video frames, read both messages, sent the reply and returned to the call. The Android and renderer waveforms passed in each third. The fixture verified the default network, app egress and continuous Android process across all three checkpoints. These are virtual networks and virtual audio endpoints.

### Comparing the signed releases

Each release used a fresh room with the same five clients and signed Android APK. The table gives seconds from observed listener return or a confirmed Android network change until two consecutive complete media windows. The first outage pair recorded guest playback, the gRPC speaker and the console. The second pair reversed the release order and used the Apple GPU with guest playback and gRPC. The handoff pair used the same Apple GPU configuration. [Signed 0.1.199 release](https://github.com/forgesworn/kithmoot/releases/tag/v0.1.199)

| Recovery checkpoint | 0.1.198 | 0.1.199 |
| --- | ---: | ---: |
| Desktop outage, SwiftShader | 13.177 s | 19.621 s |
| Desktop outage, Apple GPU | 10.793 s | 21.270 s |
| Wi-Fi to mobile | 8.722 s | 13.014 s |
| Mobile to Wi-Fi | 4.415 s | 4.366 s |
| Withdraw standby mobile | 4.387 s | 4.347 s |

Both desktop outages took longer on 0.1.199. In the Apple GPU pair, signed access returned 0.084 s after listener readiness on 0.1.198 and 4.717 s on 0.1.199. Credentials returned at 4.111 s and 4.752 s respectively. This variation in when the client established reachability also affects when it can repair a peer. These pairs provide no evidence of a general end-to-end speed improvement.

In the second 0.1.199 outage, all 20 paths had sound before and after the cut, Android received all four cameras and all 14 chat observations passed. The downstream speaker captured 97.46% overall and 94.65% in the last third. This qualified first-sound timing for 16/20 paths and 7/8 affected paths. The four Android speaker directions have no qualified timing in that run. Its idle calibration and five-caller preflight both passed. The 0.1.198 Apple GPU room qualified all 20 directions.

### Measurement shortfalls

The console-only 0.1.198 outage recovered two full windows in 19.62 s. Internal Android playback covered 97.96% and the console covered 93.21%. Both contained all four tones before and after the interruption. The console-only 0.1.198 handoff reached two complete windows in 8.77 s on mobile, 4.41 s on return to Wi-Fi and 4.37 s when standby mobile was withdrawn, with all 42 chat observations. Its downstream console recordings covered 91.17%, 90.03% and 88.39%. Those earlier runs timed the desktop from Docker start completion and used guest playback for first-sound timing.

With SwiftShader and simultaneous guest, raw and console capture, the first 0.1.199 handoff missed the 95% threshold in the final third of the mobile transition (93.21%) and sustained Wi-Fi recording (94.63%). With the console omitted it qualified all 20 first sounds at every network change, but sustained raw recording missed on Wi-Fi (93.14%) and Wi-Fi-only (94.04%). All four tones appeared throughout the disqualified recordings. Every attempt retains its own result and coverage threshold.

### Isolating the access retry delay

The 0.1.199 runtime can resume a failed peer’s pending repair when the existing signed access poll confirms that the node is reachable. The controlled replay used the same regression and synthetic clock on both signed clients’ source revisions. Its access response and active-access callback both occurred at 5.000 seconds. With the initial access failure at 1, 2 or 4 seconds, 0.1.198 rebuilt the affected peer at 6, 7 or 9 seconds. Version 0.1.199 rebuilt it at 5 seconds in all three cases. Both versions kept the original backoff when access or TURN returned HTTP 429. Every case kept the healthy peer connected, performed one affected-peer rebuild and minted two credentials including initial login. This measures client scheduling. The live room measurements also include signalling, ICE and receiver buffering. [Replay results](../tests/mixed-call/results/2026-11-30-access-retry.json) · [KithMoot fix and regression](https://github.com/forgesworn/kithmoot/pull/961)

To reproduce the nine cases on each revision, use a KithMoot checkout containing the two commits in the results file and dependencies installed from the candidate’s lockfile.

```sh
python3 -B tests/mixed-call/replay-access-retry.py "$KITHMOOT_CHECKOUT" "$KITHMOOT_CHECKOUT/node_modules"
```

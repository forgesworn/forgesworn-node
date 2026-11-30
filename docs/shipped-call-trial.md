# Shipped-client recovery trial

A browser keeper, two browser guests, the signed macOS desktop and signed Android share one disposable Link home node. The browser profiles load the bytes deployed to KithMoot's public web app. The macOS package opens its own renderer and uses its own temporary user profile. APK tests use the Android 35 ARM64 emulator with its default camera effect.

## Run the trial

Use the two-Mac [RC5 setup](rc5-call-trial.md#repeat-the-source-built-rc5-trial). The coordinator needs the managed Linux ARM64 room image and the Link relay executable built at `e589d449`. The KithMoot checkout must contain the tag for the selected release. The fixture defaults to the newest verified client release in `tests/mixed-call/client-releases/`. It fetches the RC5 adapter, that release’s macOS archive and matching public web files, and the Android 0.6.192 APK. It checks the archive digests, Apple signing identity and the complete deployed web tree before admitting clients.

```sh
TMPDIR=/tmp python3 -B tests/mixed-call/fixture.py \
  --m4 "$EMULATOR_SSH_HOST" --kithmoot "$KITHMOOT_CHECKOUT" --relay "$LINK_RELAY_ELF"
```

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

## Read the measurements

The three browsers and Electron report the first observed increase in incoming audio packets and audio energy, and the first increase in decoded camera frames, for each peer. Times are upper bounds from the return of the desktop listener or the first successful check of the replacement certificate. Signed access, fresh TURN credentials, signalling and ICE transitions have separate timestamps. Two consecutive full media windows, Android's decoded-frame counters and chat arriving on all five clients provide the end-to-end checks. Android exposes each sender’s decoded camera frames in its connection sheet. The [physical field trial](room-capacity.md#first-party-path-to-larger-rooms) checks audio through the handset’s speaker and microphone and recovery when switching between Wi-Fi and mobile data.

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

The three browsers and signed desktop tap each remote track into an output-free Web Audio analyser. A sample counts as signal when the unmuted decoded track reaches −50 dBFS RMS. The sampler targets 120 ms between observations. A separate WebRTC stats reader checks for an increase in decoded camera frames. The report gives actual sampling intervals and clock round trips by receiver. Browser observations refer to the decoded remote track, ahead of any physical speaker.

The four browser/Electron callers each transmit a different tone. The emulator repeats a locally synthesised spoken phrase through its WAV microphone. The M4 macOS sandbox denies the process access to physical microphones. Both QEMU audio devices use files in the disposable emulator directory. The runner reads the virtual speaker WAV bytes written between its start and stop observations. Speaker timing also requires decoded samples to cover at least 95% of each third of the listening interval. The report retains measured coverage even when the recording falls short. The runner seeks each source tone in 100 ms windows with a Hann window, a −50 dBFS RMS floor and rejection of adjacent frequencies. It reports clock alignment at the start and end. Fixture cleanup deletes the recording and the WAV files with the disposable emulator. The Android connection sheet additionally reports decoded frames by caller on selected TURN/TLS paths. Its two-second refresh and scrolling make the first observed native frame advance a coarser upper bound.

The `first-cut/receiver-media` event reports every direction. Audio times start at the return of the desktop listener. Each receiver includes its last positive sample before the cut, first positive sample after return, and longest interval between positive observations through recovery. A positive-detection gap includes sampling delay. A missing pre-cut signal leaves its gap unavailable. Quiet samples and missing tracks are counted separately on the renderers. The normal two-window RTP and camera recovery, Android frame counters, chat and signalling checks still run.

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

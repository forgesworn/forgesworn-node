# Shipped-client recovery trial

A browser keeper, two browser guests, the signed macOS desktop and signed Android share one disposable Link home node. The browser profiles load the bytes deployed to KithMoot's public web app. The macOS package opens its own renderer and uses its own temporary user profile. APK tests use the Android 35 ARM64 emulator with its default camera effect.

## Run the trial

Use the two-Mac [RC5 setup](rc5-call-trial.md#repeat-the-source-built-rc5-trial). The coordinator needs the managed Linux ARM64 room image and the Link relay executable built at `e589d449`. The KithMoot checkout must contain tag `v0.1.195`. The fixture fetches the RC5 adapter, KithMoot 0.1.195 macOS archive, matching public web files and Android 0.6.191 APK. It checks the archive digests, Apple signing identity and the complete deployed web tree before admitting clients.

```sh
TMPDIR=/tmp python3 -B tests/mixed-call/fixture.py \
  --m4 "$EMULATOR_SSH_HOST" --kithmoot "$KITHMOOT_CHECKOUT" --relay "$LINK_RELAY_ELF"
```

The command runs a short desktop outage and a separate outage long enough for all four desktop TURN credentials to expire. Each gets a new node identity, room, desktop profile, browser profiles and Android AVD. Use `--ordinary-only` or `--expiry-only` to run one case. Add `--rotation-only` to run a separate room where the operator replaces the certificate during the call.

For an offline copy of the release inputs, pass `--desktop-zip`, `--apk`, `--adapter-package` and `--shipped-web`. The last argument is the complete deployed `j/` directory. The runner checks all 625 files and fails if the public app has moved on. The original deployment's tree digest is `5c6e7b3693657e22971da6b9335f82978f2459561d7834a8e1b69a97f14e1593`.

## Read the measurements

The three browsers and Electron report the first observed increase in incoming audio packets and audio energy, and the first increase in decoded camera frames, for each peer. Times are upper bounds from the return of the desktop listener or the first successful check of the replacement certificate. Signed access, fresh TURN credentials, signalling and ICE transitions have separate timestamps. Two consecutive full media windows, Android's decoded-frame counters and chat arriving on all five clients provide the end-to-end checks. Android exposes each sender’s decoded camera frames in its connection sheet. Per-sender audio playback on the handset and Wi-Fi/mobile handoff remain field checks.

# ForgeSworn standalone node

An operator-owned Spry pairing and STUN/TURN service, private Wok Nostr relay
and Wildbloom encrypted-blob store, without Archipelago. KithMoot remains the
calling application. No ForgeSworn account, telemetry, public administrator or
anonymous credential issuer is installed.

Status: deployment candidate, not a production-qualified release. Spry, Wok and
Wildbloom default to pinned public GHCR image digests. A live public host,
cross-network TURN and physical-device acceptance are separate qualification
steps.

The [private community architecture and setup recipe](docs/private-kithmoot-between-nodes.md)
covers independently owned nodes, overlapping KithMoot rooms, browser guests,
Wildbloom and Vennel, and the work toward encrypted rooms that can survive
losing a host or provider.

[Optional MLS home and restore witness](docs/optional-mls.md) documents
the separate `mls` commands for a private Vennel trial on two nodes.
The standard installation continues to run independently.

## Requirements

- Linux x86-64 with Docker and the Compose plugin. For native ARM64 operation,
  supply an ARM64 build of Wildbloom via `WILDBLOOM_IMAGE`.
- A public IPv4 address assigned to a host interface and free ports. The profile
  uses Linux host networking for the native TURN sockets.
- DNS A records for `relay.example.org` and `turn.relay.example.org` pointing to
  the host's public IPv4, using names you control. TCP 80 and 443, UDP/TCP
  3478, TCP 5349 and UDP 49160–49191 must reach the host. Outbound UDP is still
  required when clients use TCP or TLS.
- An owner Nostr public key and the Nostr relays the owner deliberately uses.
- OpenSSL for the local bootstrap certificate.
- Python 3.10 or later on the host for the operator commands.

## Set up

```sh
./bin/forgesworn-node setup
```

The guided setup asks for one hostname, the owner npub or hex key, the owner's
Nostr relays and an email for certificate notices. It can detect the public
IPv4 with your permission, checks DNS, generates private state, starts the
service, obtains a trusted certificate and verifies the public restrictions,
Wok relay information and TURNS listener. It is safe to resume after correcting
a failed step.

The ACME command registers or uses the configured Certbot account and accepts
its terms. It opens no dashboard. The one-shot Certbot container uses Linux
`DAC_OVERRIDE` to access its mounted state while the operator's directories
stay private at mode 0700. Certificate replacement restarts Spry and closes
active TURN allocations.

Leave `ADMIN_BIND=127.0.0.1` to administer through the SSH tunnel printed at the
end, or set the host's VPN address and restrict that address/port in the host
and VPN firewalls. Clients never need the admin listener. Do not expose it
publicly.

The advanced `.env` file is written with mode 0600. Normal operators do not need
to edit allocation limits, origins or image settings. Do not use
`SPRY_LOCAL_TEST=true` outside generated local fixtures.

For unattended setup, the same command accepts `--public-host`, `--public-ip`,
`--owner-key`, `--control-relays`, `--acme-email` and `--non-interactive`.
For local Compose customisations, place `compose.override.yaml` next to
`compose.yaml`. The node commands apply it after the selected profile overlays,
including Fray and Link home. Check that your override preserves the selected
profile's listener and route settings before running `up`.

Use `./bin/forgesworn-node verify` to repeat the endpoint checks with the
system's trusted CA store. For a private CA, pass `verify --ca-file /path/to/root-ca.pem`.
Local self-signed fixtures can use `verify --self-signed`. The TLS/443 probe
requests a STUN Binding response using the TURN hostname. Prove media relay
with an authenticated call from a separate network.
[Verification, managed identity and recovery](docs/verification.md)

### Dual-stack public gateway

For the dedicated gateway, pass `setup --public-ipv6 ADDRESS` or set
`PUBLIC_IPV6=ADDRESS` in `.env` and run `up`. Use an IPv6 address assigned to
the node. Keep the existing IPv4 DNS and service settings. Add an AAAA record
for `PUBLIC_HOST` and allow IPv6 TCP 80 and 443 at the host and provider
firewalls. The AAAA record must reach the ACME challenge on port 80 when using
the default certificate setup. The TURN hostname and UDP allocation range use
the existing IPv4 setup. On NixOS the setting is `publicIpv6`.

On a configured dual-stack node, `verify` checks the AAAA record and probes
public HTTPS through the configured IPv6 address explicitly. To probe public
HTTPS from another network before DNS has changed, use
`verify --public-host NODE_HOST --public-ipv6 ADDRESS`. This uses the DNS
hostname for certificate validation. With Caddy or a Link edge, configure
the IPv6 listener at that frontend and point the AAAA record there.

## Managed KithMoot rooms

On a fresh Linux host, the private managed-room option runs the KithMoot room
supervisor, `wok-roomd`, Spry and Wildbloom through the standalone gateway.
Use Docker Buildx and Compose 2.24.4 or later. Build a private bundle for the
host architecture using the KithMoot release builder, then use the bundle path
and the `manifestSha256` value it prints. The local image build checks the
manifest and every copied file before running the bundle. Verify the bundle's
provenance before choosing its digest. [KithMoot bundle builder](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-install.md#build-and-verify-a-private-candidate)

```sh
./bin/forgesworn-node setup --room-bundle /path/to/bundle --room-bundle-sha256 MANIFEST_SHA256
./bin/forgesworn-node verify
./bin/forgesworn-node pair
```

Open the one-use pairing link with the owner signer in KithMoot. `OWNER_KEYS`
authorises Wildbloom uploads, while the local pairing establishes the room
owner. The managed route uses the node's own relay and prompts for no public
Nostr control relays. `verify` checks the room API's public readiness, the Wok
WebSocket and TURNS on 443. Use an admitted call to verify media.

Use the dedicated gateway so the certificate covers both the room hostname
and the TURN hostname. Managed Spry advertises both the direct TLS listener
and TURNS on 443. Set `SPRY_RELAY_PORTS` in `.env` before setup based on expected
call size and open that UDP range on the host and provider firewalls. The
managed supervisor derives its allocation capacity from that range. Settings
include `ROOM_MAX_ROOMS`, `ROOM_STORAGE_BYTES` and `ROOM_MIN_FREE_BYTES`. The
supervisor records them at initialisation along with the node identity. Resume
a failed setup with the same settings. After installation, `up`, `restart`, `renew`
and `backup` select the saved profile. Backups include the managed room ledger,
Wok room data and Wildbloom. For recovery, retain the matching verified bundle
and a private copy of `.env` with the original hostname, IPv4 and room settings.

Managed rooms use their own device grants and room stores. KithMoot's
existing-room move flow is a separate client operation. Wildbloom is owner
storage in this profile. Managed room attachments and Vennel protected rooms
are separate integrations. [Private community setup recipe](docs/private-kithmoot-between-nodes.md)

For a home node behind CGNAT, the opt-in Link gateway publishes the room API,
Wok and Spry TURN/TLS on TCP 443 through a paired reachable edge. The home
node keeps the room state and TLS keys. [Home node setup](docs/link-home.md) ·
[Room and call capacity](docs/room-capacity.md) ·
[Five-caller recovery measurements](docs/shipped-call-trial.md)

## Private Git hosting

The optional [Git overlay](docs/git-hosting.md) runs a locally built ngit-grasp
image in GRASP-08 private mode behind your own TLS proxy. All members can
read every repository on the instance. Choose a dedicated Git hostname and
review the membership before running `setup --git`. Run `doctor` locally and
`verify --git` to check the Git endpoint.

## Fray game discovery

An operator can opt into a shared Nostr relay for [Fray](https://github.com/forgesworn/fray)
games. Use `setup --fray-relay`, or set `FRAY_RELAY=true` in `.env`, run
`./bin/forgesworn-node up` and run `./bin/forgesworn-node verify`. On NixOS set
`frayRelay = true`. Configure public hosts and players in each game to use
`wss://PUBLIC_HOST/fray/relay`. The relay accepts ephemeral kind `24787` for
the draft Fray public room protocol, `24786` for Winter Grid's original Quick
Play protocol, and `20910` and `20911` for join negotiation. New listings
identify one room with an indexed topic scoped to the game and its compatible
versions. A single relay can serve all participating games. [Fray integration guide and wire format](https://github.com/forgesworn/fray/blob/main/docs/public-discovery.md)

The backend listens on loopback TCP 7791. The node's HTTPS gateway provides
TLS. The pinned `nostr-rs-relay` image is Linux x86-64. On native ARM64, set
`FRAY_RELAY_IMAGE` to your compatible ARM64 build of the relay image or use
`frayRelayImage` on NixOS. The existing `/winter-grid/relay` URL reaches the
same relay. RC11 configuration keys and `--winter-grid` are also accepted.

After [upgrading an existing Compose node](#upgrade-a-compose-installation)
with the relay enabled, reload the running relay and gateway to pick up
changes to mounted event lists and routes.

```sh
$(python3 -B bin/compose_profile.py) restart winter-grid-relay gateway
```

Its SQLite database uses a memory-backed directory cleared on restart.
HTTP access logging is disabled on the relay route. The gateway can see
connecting IP addresses and the relay sees public listings and event
metadata. New-protocol join offers encrypt addresses to the listed room's
private key holder. With legacy Winter Grid public invites, an observer of
the public listing and offer can read the joiner's offered addresses.
Game traffic travels over UDP. The membership-protected Wok relay
is served at `/events` under its own access rules.

Use the [Fray playtest guide](docs/fray-playtest.md) to check discovery and
gameplay from a player's network and measure latency in a full match.

From another network, run
`./bin/forgesworn-node verify --fray-relay --public-host NODE_HOST`. Include
`--public-ipv6 ADDRESS` to test the WebSocket over IPv6 directly. This checks
the TLS and WebSocket handshake. The optional
[`--fray-roundtrip` check](docs/verification.md#fray-discovery-and-signalling)
also exchanges a signed listing, an encrypted offer and a refusal between
two test clients. To check the UDP path, join a match from the
player's network and confirm the selected address, latency, jitter and loss.

To disable the relay, stop the Compose service before setting
`FRAY_RELAY=false`, then run `./bin/forgesworn-node up`.

```sh
$(python3 -B bin/compose_profile.py) stop winter-grid-relay
```

### Optional Fray fallback relays

The gateway uses only its local relay by default. To keep discovery and join
negotiation available during a local relay outage, choose up to four trusted
Fray relays whose operators agree to handle your traffic. Set the following
in `.env` and run `./bin/forgesworn-node up` between sessions.

```dotenv
FRAY_RELAY=true
FRAY_RELAY_FALLBACKS=wss://first.example.org/fray/relay,wss://second.example.org/
```

Use distinct external WSS URLs with lowercase DNS names and an explicit
path. Omit spaces, credentials, queries and fragments. Avoid routes back
to your own node. On NixOS, set `frayRelayFallbacks` to a list of URLs.
Clear the setting and run `up` to return to local-only operation.

For new WebSocket connections, the gateway tries the local relay first.
On HTTP 502, 503 or 504 during the handshake it tries the listed relays
in order. Each connection stays on one relay. Listings are ephemeral and
are never copied between relays. Hosts and players may need to reconnect
and announce again when availability changes. The gateway itself must
remain reachable. This setting leaves Wok, TURN and gameplay unchanged.

The fallback receives the gateway's IP, public listings and event metadata.
Legacy offers can reveal player addresses. The gateway omits client IP
headers, authorisation, cookies and query strings on the upstream handshake.
Tell players which other operators may receive their events.

### The Winter Grid Quick Play

Launch a Winter Grid dispatch with announcements enabled and use the node's
HTTPS address for `--rendezvous`. From the Linux game package:

```sh
WHITEOUT_ANNOUNCE_DISPATCH=1 ./winter-grid serve-quick-play 7819 DISPATCH_IP \
  --rendezvous https://node.example.org ./dispatch-state
```

Use the dispatch's reachable IPv4 or IPv6 address and allow UDP 7819 at its
host and any upstream firewall. The dispatch can be on a different machine
from the node. Quick Play advertises one address. If a dispatch advertises
IPv6, each player needs a working IPv6 route to that address. A player behind
IPv4 CGNAT can usually join a reachable IPv4 dispatch using outbound UDP.
To host behind IPv4 CGNAT, use reachable IPv6 for an IPv6-capable group or run
the dispatch on a public host reachable by all players.
Players enter the same node address under **Co-op → Quick Play → Quick Play
server**. They use a temporary game identity. Private crew passes still join
the saved world directly.

## Existing Caddy host

Docker hosts already serving other HTTPS sites can use `--shared-proxy`. This
keeps Caddy on public 80/443, binds the node's public HTTP gateway to
`127.0.0.1:9080`, and adds an SNI-only route for `turn.PUBLIC_HOST` to Spry's
TLS listener. Other Caddy sites stay on their existing TLS path. The shared
profile defaults to TURN 3479, TLS 5350, relay ports 49500–49531 and Wildbloom
`127.0.0.1:3743`; change those values if the host already uses them. Open the
selected TURN UDP/TCP and relay UDP ports in both host and provider firewalls.
The direct TLS port needs no public rule: Caddy reaches it over the host's own
public address and external access remains through TLS/443. TLS/443 still
requires outbound UDP for the peer connections it relays.

Render `caddy/forgesworn-node.Caddyfile.template` with `PUBLIC_HOST` and import
it from Caddy. Render `caddy/layer4-turn.route.template` with `PUBLIC_HOST`,
`PUBLIC_IP` and `SPRY_TLS_PORT`, then insert it inside the
existing `servers :443` layer4 listener wrapper, before Caddy's normal `tls`
wrapper; this requires Caddy's layer4 plugin. Validate the complete Caddy
configuration and reload it. Do not replace an existing layer4 configuration or
its other routes. The public site and `turn.` site each need their own Caddy
certificate. Spry's direct TLS URL is omitted in this profile because that
certificate is for the TURN name; the SNI-proxied TLS/443 URL remains. Caddy's
existing ACME account and terms are reused; shared setup needs no separate ACME
email and does not run Certbot.

Install `caddy/forgesworn-node-certs.service` and `.timer`, adjust the unit's
`/opt/forgesworn-node` path if needed, then enable the timer. The service runs
`caddy/sync-certs.sh` as root to copy both certificate pairs out of Caddy's
private store and restarts Spry and the gateway after copying changed files.
Run `./bin/forgesworn-node sync-certs` once after Caddy has issued both
certificates, then `./bin/forgesworn-node verify`. `setup --shared-proxy` also
runs this certificate step. Certificate replacement closes active TURN
allocations, as in the dedicated profile.

This is shared-host operation, not machine isolation: the containers share the
host kernel, network, firewall and capacity with every other tenant. Host
networking remains in use. Keep the owner UI on loopback or a restricted VPN
address and review host/provider logging separately.

## Default profile public and private paths

Open the owner URL through the private administration path and choose
**Pair with KithMoot**. Public TCP 443 routes `turn.PUBLIC_HOST` to Spry's TURN
TLS listener and `PUBLIC_HOST` only to these signed API paths:

- pairing claim and removal;
- room grants, device registration, vouching and removal;
- short-lived credentials and peer registration.

`PUBLIC_HOST/events` is the Wok WebSocket endpoint. Every room read and write
requires NIP-42 authentication as an operator-listed keeper or as a guest with
a current signed room grant. Its unauthenticated NIP-11 document names no
keeper or guest. Ordinary guest grants cover room text and presence, not calls,
new invitations, rekeys or protected MLS.

Wildbloom accepts signed uploads and mirrors from owner keys at `/upload` and
`/mirror`, plus signed listing at `/list/<pubkey>`. Blob downloads by SHA-256
need no token, as Blossom intends. Uploads are capped at 256 MiB and total
storage at 10 GiB. Direct HTTPS mirrors accept only publicly reachable sources;
loopback origins are refused. Discovery and checkout remain closed.

The public gateway returns 404 for the owner UI, owner statistics, status and
anonymous public-credential path. `SPRY_PUBLIC` remains off.

## Operate

Run commands from the installation directory with `./bin/forgesworn-node`.

| Task | Command |
| --- | --- |
| [Check local settings, images, storage and certificates](docs/doctor.md) | `doctor` or `doctor --json` |
| [Test the public route and confirm a managed identity](docs/verification.md) | `verify` or `verify --expected-service-key HEX` |
| [Record a local sample or view the last 24 hours](docs/monitor.md) | `monitor` or `monitor --history` |
| [Review image updates](#upgrade-a-compose-installation) | `upgrade` |
| [Preview a managed relay resize](docs/link-home.md#resize-the-spry-relay-range) | `capacity --ports 49160:49287` |
| [Rehearse backup extraction without stopping the node](docs/backups.md) | `backup-check` |

The optional monitoring and backup timers are off by default. Monitoring
records aggregate samples locally. It can miss short peaks and outages.

For a managed-room node, run `./bin/forgesworn-node admin` from the node
operator's terminal and open the printed link. The dashboard listens on
`127.0.0.1:8788`. For a remote Linux node, forward the same port with
`ssh -L 8788:127.0.0.1:8788 <node>` and start the dashboard in that SSH
terminal. The link grants operator access for the life of the dashboard.

The service pages show room and device counts, Spry allocations and transport
settings, Wok relay connections and storage, Wildbloom quota and upload limits,
and the gateway's installed HTTPS certificate. **Run checks** tests the local
services for the selected profile. On a Link home node it checks room
identity, the Wok WebSocket and TURN/TLS through the loopback Link gateway.
The Gateway and Network & privacy pages show the home adapter’s paired-edge
state, active streams, capacity and refusals when its status socket is
available. The edge has its own counters. Public reachability requires a
check from a separate network. [Link setup and status](docs/link-home.md)

The **Network & privacy** page takes a local snapshot of host routes and the
default DNS interface, Tor process and SOCKS handshake, node network mode and
published bindings. It shows the fields in unsigned gateway responses and the
configured log limits. The gateway check uses the node's loopback HTTPS
listener and records field names only. On the managed profile, the unsigned
room status can reveal pairing and room, device and pending-operation counts.
Wildbloom health can reveal blob counts, stored bytes and quota.

Host route lookups identify the interfaces selected for those sample
destinations. Measuring actual Docker Internet egress, client DNS and WebRTC
routing, upstream NAT filtering, and public reachability requires an
independent observation point. The page uses no public IP lookup service.
[Docker Desktop networking](https://docs.docker.com/desktop/features/networking/) ·
[NAT behaviour discovery](https://www.rfc-editor.org/rfc/rfc5780.html) ·
[WebRTC IP handling](https://www.rfc-editor.org/rfc/rfc8828.html)

The local Tor check reports process and SOCKS availability. Tor circuit
bootstrap needs separate evidence. Spry's UDP paths are separate from Tor.
[Tor transport overview](https://support.torproject.org/about-tor/how-tor-works/overview/)

Each service page shows container health, uptime and resource use. A restart requires
confirmation. Room management, Spry and Wok restart together. On the local
Docker Desktop stack, Wildbloom supplies the shared network, so restart it
with the stack.

```sh
./bin/forgesworn-node status
./bin/forgesworn-node restart
./bin/forgesworn-node renew
./bin/forgesworn-node down
```

For a dedicated gateway on a systemd host, install the supplied timer after
setup has issued the initial certificate. If you already schedule `renew`, keep
one schedule. The service expects the installation at `/opt/forgesworn-node`;
adjust the copied service's `ExecStart` for another location.

```sh
sudo install -m 0644 certbot/forgesworn-node-renew.service certbot/forgesworn-node-renew.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now forgesworn-node-renew.timer
```

Use `journalctl -u forgesworn-node-renew.service` to check renewal results.
The shared profile uses its Caddy certificate timer. Both restart the affected
services when certificate files change. For Link home, use your DNS-01 client, then run
`./bin/forgesworn-node install-tls --if-idle FULLCHAIN KEY`. Exit 75 defers
installation when TURN allocations are active or their count is unavailable.
Retry between calls and allow time before the installed certificate expires.
Matching files leave active allocations running on all three profiles. If a
restart fails, rerun the certificate command for your profile to finish it.
[Optional installation timer for Link home](docs/link-home.md#schedule-link-home-certificate-installation)

`state/` contains the TURN root secret, private TLS material and ACME state,
plus the non-secret generated Wok configuration. Pairing state is in
`spry-state`, Wok events and grant authority in `wok-state`, and encrypted
blobs and their metadata in `wildbloom-state`. Keep all three volumes and the
host directory private and include them in every backup. Compose secrets are
mounted into containers rather than placed in their inspected environments.
Spry and Wok run as uid 10001 with read-only roots and no capabilities. The
state directories are mode 0700. Secret and private-key files beneath them are
mode 0644 so Docker's bind-mounted secrets remain readable by that uid; do not
broaden the containing directory permissions. Host networking reduces
network-namespace isolation; the host firewall remains an exposure boundary.

### Upgrade a Compose installation

Keep a [checked backup](docs/backups.md) and a private copy of the matching
`.env`. Update the installation source to the release you intend to run.
Review the plan before applying it between calls. On NixOS, update the
module and its image settings through your system configuration instead.

```sh
./bin/forgesworn-node upgrade
./bin/forgesworn-node upgrade --apply
./bin/forgesworn-node doctor
./bin/forgesworn-node verify
```

The preview compares recognised earlier Spry, Wok and Wildbloom defaults
in `.env` with this checkout. Custom pins stay in place. Managed nodes use
their own bundle for Spry and Wok, so only Wildbloom qualifies there.
The earliest standalone Wok pin lacks the required health probe. Later
probe-capable versions can keep running while you prepare the upgrade.
Resolve conflicting shell or Compose overrides before applying an update.

Wok 0.10.0 upgrades the event store to schema 6 at first start. Before
applying the upgrade, keep a checked offline backup of the whole Wok
volume, including room authority, and the matching configuration and
image digest. Older versions refuse the upgraded store. To roll back,
stop Wok and restore the pre-upgrade volume and settings together.
Restoring only the previous image or `.env` cannot recover the old store.
Any subsequent writes need separate reconciliation.

`--apply` checks Compose, fetches missing images, checks for local bundles
and verifies that standalone Wok advertises the required probe. When pins
change, it saves the previous settings in `backup/pre-upgrade.env` and
atomically replaces `.env`. It asks Compose to apply the current configuration
to running services only. This can also apply pending local changes and
disconnect clients. A stopped installation stays stopped until you run `up`.

If startup fails, inspect `status` and `doctor` before retrying. Some services
may already have updated their data. The command leaves the selected versions
in place so you can check compatibility before any downgrade.

### Use another certificate authority on the dedicated gateway

Certbot defaults to Let's Encrypt. To use another issuer that supports ACME
HTTP-01 and issues a certificate for all your configured names, set `server`
to its ACME directory URL in `state/letsencrypt/cli.ini`. Add the issuer's
external account binding settings there if required. Keep this file private.
Choose an issuer trusted by the devices that use the node.
[Certbot configuration guide](https://eff-certbot.readthedocs.io/en/stable/using.html#changing-the-acme-server)

For an existing node, run `./bin/forgesworn-node certify --force-renewal` once
between calls, then run `./bin/forgesworn-node verify`. This requests the new
certificate before installing it, keeps the same hostnames and room identity,
and restarts the gateway and Spry. The existing `renew` timer can continue to
run with the new issuer configuration. For a fresh installation, configure
`cli.ini` before running `setup` and let it obtain the first certificate.

## Privacy and scope

Spry handles connecting and peer addresses, credential identifiers, allocation
state and forwarded encrypted packets. Pairing state and public keys persist.
Wok stores public keys, signed grants, event metadata and whatever clients send;
its relay grant does not replace KithMoot's invitation or room-key admission.
Wildbloom stores ciphertext, blob hashes and signing keys; anyone with a hash
can request the ciphertext. None of these services receives room media keys.

Nginx access logs are disabled, and the gateway logs only what stops it
starting. Its other error lines name the connecting address: to see them while
debugging, set `error_log` in `gateway/nginx.conf` (`nginx.shared.conf` in the
shared profile) to `warn` and run `./bin/forgesworn-node restart`.

Each container's output is kept in one file of at most 1 MiB, which
`compose.yaml` sets whatever the host's Docker default is, and it goes when the
container is removed. The cap limits how much is kept; this bundle makes no
claim about what Spry, Wok and Wildbloom write there.
Host, journald, crash, VPN and provider logging require separate inspection.
This is metadata minimisation, not a claim of no metadata or no applicable law.

## Back up and restore

```sh
./bin/forgesworn-node backup
./bin/forgesworn-node backup-check [backup/forgesworn-node-YYYYMMDDTHHMMSSZ.tar.enc]
./bin/forgesworn-node restore [backup/forgesworn-node-YYYYMMDDTHHMMSSZ.tar.enc]
```

Backup stops the writers and archives `state/` and the selected profile's data
volumes. It restarts only previously running containers before encrypting and
authenticating the snapshot. Schedule this interruption between calls.
`backup-check` authenticates and extracts into isolated storage while the
node stays online. [Recovery rehearsals and scheduled backups](docs/backups.md)

At a terminal the passphrase is hidden and `backup` asks for it twice. It reaches
OpenSSL through a pipe, so neither the passphrase nor the keys derived from it
appear on a command line. Keep the encrypted archive, its `.meta` file and a
separately stored passphrase for off-host recovery. Restore uses the profile selected by the installation's
`.env`. It authenticates and stages the archive before it prompts to stop the
node (`FORGESWORN_RESTORE_YES=1` confirms unattended restores).

Allow spare space in Docker for the extracted candidate and in `backup/` for
the decrypted archive or an uncompressed copy of the original data, whichever
is larger. With writers stopped, restore saves and checks the original host and
volume data. It keeps that copy until Compose reports the replacement healthy.
A failed restore rolls back and restarts the previously running services.
Backup, restore, certificate changes and operator restarts take the same
installation lock. If another operation holds it, wait for that command to
finish and retry. After an interrupted certificate installation, finish
`renew` (dedicated), `sync-certs` (Caddy) or `install-tls` (Link home) before
taking another backup.
You can still restore a known-good archive once the certificate writer exits.

After a power cut or a failed rollback, keep the installation, its Docker
volumes and `backup/.restore/` together. Run the following command with the
same Compose project and profile before starting the node or taking another
backup. Recovery can be retried after freeing space or restoring Docker access.

```sh
./bin/forgesworn-node restore --recover
```

Test recovery with your room and storage clients after restoring.

### Restore managed rooms on a replacement IPv4 address

Prepare the replacement with the verified managed image for the backup's
profile. Keep the original `PUBLIC_HOST`, bundle digest and other managed
settings in the replacement's `.env`, and set `PUBLIC_IP` to the IPv4 address
Spry will use on the replacement. Bring the original node offline before
starting the replacement with its identity.

```sh
./bin/forgesworn-node restore --rebind-relay-ip /path/to/backup.tar.enc
```

Keep the archive and its `.meta` file together. The restore changes the relay
IP in the staged managed configuration and uses the original service key,
TLS files, room data and grants from the archive. It checks service health
before accepting the replacement. It refuses a different hostname or a running
destination node configured for a different host or IP.

Before changing DNS, compare the replacement with the public `serviceKey`
recorded from the original managed node. Use the original hostname, the
replacement's IPv4 and your independently saved key.

```sh
./bin/forgesworn-node verify --managed --public-host "$ROOM_HOST" \
    --public-ip "$NEW_IPV4" --expected-service-key "$SAVED_SERVICE_KEY"
```

The probes connect directly to that address and still require valid certificates
for `PUBLIC_HOST` and `turn.PUBLIC_HOST`.

Then point both DNS records at the replacement. Repeat the same check
without `--public-ip` and check room history and a new call from an external client.
Use the ordinary restore command when retaining the existing relay IP.

### Recover the same room hostnames with another DNS operator

Keep a current portable zone export with the room recovery material and retain
separate access to the registrar or parent zone that controls the delegation.
Prepare the complete zone on the new DNS service. Include both node A records,
certificate issuance records and the records for other services in that zone.
Review provider-specific features such as proxied records and flattened CNAMEs
before importing them. Hetzner supports importing a BIND-format primary zone.
[Hetzner zone import](https://docs.hetzner.com/networking/dns/getting-started/creating-a-zone/)

Query each proposed authoritative nameserver directly before changing the
delegation. Check the SOA, the full set of NS records and the answers for both
node names. Use DNS-only A records for a directly reachable node and TURN
listener. Check any AAAA records against the listeners you actually serve.
Coordinate the trust chain with your DNS and registrar operators if the parent
publishes a DNSSEC DS record.

```sh
dig @NEW_NAMESERVER +norecurse example.org SOA
dig @NEW_NAMESERVER +norecurse example.org NS
dig @NEW_NAMESERVER +norecurse relay.example.org A
dig @NEW_NAMESERVER +norecurse turn.relay.example.org A
```

Confirm the authoritative (`aa`) flag and repeat the node queries over TCP
with `+tcp`. After changing the delegation, check both names from outside the
hosting network, run ordinary `verify` and test history and a call in a saved
room. Allow for caches of both the address records and the parent delegation.
A child zone delegated by Cloudflare still depends on its parent when cached
delegation expires. A full Cloudflare-loss drill needs delegation from a parent
that is reachable without Cloudflare.

## Acceptance checks

`acceptance/` holds two end-to-end checks for a disposable default-profile
node set up on the same host with `--self-signed`. They reach it through
127.0.0.1, trust its certificate in `state/tls/` and expect the Compose
project name `forgesworn-node`.

- `api.mjs` creates and claims a pairing, renews a TURN credential across a
  Spry restart, then removes the pairing and expects refusal.
- `wildbloom.mjs` uploads and downloads a blob, checks closed routes and
  refusals, and downloads the blob again after a Wildbloom restart.

Both sign as a fixed test owner key (`01` repeated, or `OWNER_SECRET_KEY` for
`api.mjs`), so the node's owner must be that key. They restart containers
through the Docker socket. Never run them against a node people use.

```sh
npm ci --ignore-scripts --prefix acceptance
node acceptance/api.mjs
node acceptance/wildbloom.mjs
```

## NixOS

Import `nix/` and set the same inputs. For example:

```nix
services.forgesworn-node = {
  enable = true;
  publicHost = "relay.example.org";
  publicIp = "203.0.113.10";
  ownerKeys = [ "1b84c5567b126440995d3ed5aaba0565d71e1834604819ff9c17f5e9d5dd078f" ];
  controlRelays = [ "wss://relay.primal.net" ];
  acmeEmail = "operator@example.org";
  acceptAcmeTerms = true;
};
```

The module runs the default profile only. Its bundle leaves out the managed
room, Link home and existing Caddy host files, so set those profiles up from a
checkout as described above.

The module enables Docker, applies the public firewall ports and reuses the
Compose bundle and backup commands. Its Nix store bundle uses an explicit file
allowlist: local `.git`, `state/` and `backup/` content is never copied. It
creates no Nostr secret and accepts no ACME terms unless `acceptAcmeTerms = true`.
Keep `adminBind` on loopback or a VPN address. The module selects Docker 29:
NixOS 25.11's default Docker 28 package is now refused by Nixpkgs as insecure.
A complete NixOS 25.11 machine configuration, its assertions, firewall and
service commands evaluate successfully. The generated ARM64 bundle builds with
the required filenames and no operator state. The module has not been exercised
on a NixOS host. Docker on Linux is the tested deployment path.

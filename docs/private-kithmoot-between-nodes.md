# ForgeSworn private communities

Each person can run a node for their own household and join rooms hosted by
friends. The same four friends can have private one-to-one conversations,
different group rooms and a room for all four. They can invite someone with
just a browser into a specific room for chat, audio, video and screen sharing.
ForgeSworn Node is the primary install. Archipelago is a second way to run the
room backend.

## End state

- **Members hold the keys and decide who joins.** Each person controls their
  identity and their node. Room keepers approve and remove devices for their
  rooms. Guest access is scoped to the visit and expires. A guest starts with
  access to the visit's content. Members can recover their identities and
  choose new hosts using software they control, without a ForgeSworn account.
- **End-to-end encryption covers chat, calls and storage.** Admitted devices
  encrypt messages, audio, video and shared screens. Clients encrypt files and
  their private metadata before storing them in Wildbloom. File keys travel
  inside encrypted room messages, subject to room membership. Servers can
  route ciphertext and enforce access with public keys and signed grants.
- **Only approved infrastructure carries room traffic.** Members can choose
  nodes and relays they operate or trust. The client shows the path it uses.
  If every approved path fails, delivery waits for an approved path to recover.
  The policy covers admission, messages, signalling, media and attachments.
- **The community survives losing a provider.** Independent operators host
  different rooms, and each community can approve encrypted copies and a
  recovery host for a room it needs to keep. Members can move to a new node or
  relay with their identities and current access rules intact. The recovery
  design below is still to build and qualify.

## Choose a host for each room

Alice, Bob, Charlie and Dee run Nodes A, B, C and D respectively. Their private
rooms can coexist with any mix of shared rooms. A KithMoot client joins a
friend's room through its signed invitation and retains its own node pairing
for hosting. To join, the client needs a route to the chosen host. The keeper
grants access to individual devices in that room. Wok isolates rooms even when
they run on the same host.
[KithMoot room admission](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-clients.md#guest-and-retained-room) · [Wok room relay](https://github.com/forgesworn/wok/blob/main/crates/wok-roomd/README.md)

| Example room | Host | Who can join after admission |
| --- | --- | --- |
| Each person's family room | That person's own node | Its keeper and invited family |
| Alice and Bob | A | Alice and Bob |
| Alice, Bob and Charlie | C | Alice, Bob and Charlie |
| Bob and Dee | D | Bob and Dee |
| Alice and Dee | D | Alice and Dee |
| All four friends | B | Alice, Bob, Charlie and Dee |
| A fresh room for a visit | B in the diagram | The four friends and one browser guest |

```mermaid
flowchart LR
    Alice["Alice"] --> PrivateA["Node A<br/>Alice's private rooms"]
    Bob["Bob"]
    Charlie["Charlie"] --> PrivateC["Node C<br/>Charlie's private rooms"]
    Dee["Dee"] --> PrivateD["Node D<br/>Dee's private rooms"]
    Guest["Browser guest"]

    subgraph NodeB["Node B"]
        PrivateB["Bob's private rooms"]
        Shared["Group room for the visit"]
    end

    Bob --> PrivateB
    Alice --> Shared
    Bob --> Shared
    Charlie --> Shared
    Dee --> Shared
    Guest -->|After room admission| Shared
```

The managed room's signed record pins one host, one Wok relay and that host's
Spry service. Wok stores encrypted room events and carries chat and call
signalling. Spry relays peer-to-peer WebRTC packets for audio, camera and
screen tracks. The keeper's client holds the signing authority and gives
each admitted device its room keys. The node stores encrypted events and
device access records. [KithMoot room transport and keys](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-clients.md)

The keeper authorises admission and removal. The chosen host serves room
history and live delivery. Its downtime pauses delivery in its rooms. People can
still use rooms hosted on other nodes. KithMoot keeps node rooms pinned during
failures and network changes. [Node calls and network changes](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-network-recovery.md)

## What runs today

| Component | Available today | Work for this setup |
| --- | --- | --- |
| ForgeSworn Node Compose | The default profile provides signed Spry pairing and TURN, standalone `wokd`, and Wildbloom. The opt-in managed profile builds from a verified private KithMoot bundle and adds the room supervisor with managed Wok and Spry. The public pilot serves the default profile. [Managed installation](../README.md#managed-kithmoot-rooms) | Qualify the managed package on an externally reachable host with actual clients. |
| KithMoot managed rooms | A private Linux candidate provides signed room invites, per-device grants, `wok-roomd` and managed Spry. Local browser and native guest tests cover admission and two-way video. Files are off in this profile. [Installer](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-install.md) · [Guest and call evidence](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-ui-review.md#browser-and-android-media) | Qualify overlapping rooms on independently operated nodes and a group call with a browser guest. |
| Archipelago | The hosted room candidate has an Archy package. Spry also has a paired-node media profile on an existing mesh such as FIPS. [Room delivery record](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-delivery-20261103.md) · [Spry on Archy](https://github.com/forgesworn/archipelago-apps/tree/main/apps/spry) | Run the same guest-room recipe against the Archy package's guest-reachable endpoints. |
| ForgeSworn Link | Paired native nodes can try direct QUIC or use an approved WSS relay. Bothy uses Link, and KithMoot has a scoped browser text route to Bothy. The standalone node has an opt-in home-to-edge route for rooms and guests. [Home node setup](link-home.md) · [KithMoot browser carrier](https://github.com/forgesworn/kithmoot/blob/main/docs/browser-link.md) | Qualify the home-to-edge route on the friends' networks. Add native routes from participating nodes to the chosen room host. |
| Wildbloom | Bundled owner-operated Blossom storage in both Compose profiles. Wildbloom clients encrypt files locally and store the ciphertext on their chosen node. [Client encryption](https://github.com/forgesworn/wildbloom/blob/main/docs/ENCRYPTION.md) | Integrate and qualify room-scoped files. |
| Vennel | The privacy profile for private routing, visible delivery paths and stronger messaging modes. Its signed room grant is used by KithMoot's standalone Wok text route. [Private room routing](https://github.com/forgesworn/kithmoot/blob/main/docs/browser-room-activation.md) | Complete the protected Invitation Preview, then decide which profile to support on the node. |

## Set up each node

1. **Give each operator their own install.** Use separate hostnames, owner
   signers, private keys, data directories and backups. For a first test across
   independent networks, give each server a routable IPv4 and two DNS names.
   For example, use `node-a.example.org` and `turn.node-a.example.org` for A,
   and the corresponding names for `node-b.example.org`, `node-c.example.org`
   and `node-d.example.org`. Keep each owner's pairing and administration
   paths private.
2. **Install the managed room profile.** On a clean Linux host, build or
   obtain a verified private KithMoot bundle for that architecture. With the
   port range and DNS ready, use the standalone setup command and the
   manifest digest for that bundle. Repeat for B, C and D with their own
   hostnames and signers. The separate systemd installer is available for
   the hosted candidate and Archy package.
   [Managed Compose setup](../README.md#managed-kithmoot-rooms) · [KithMoot installer](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-install.md)

   ```sh
   ./bin/forgesworn-node setup --public-host node-a.example.org \
     --room-bundle /path/to/bundle --room-bundle-sha256 MANIFEST_SHA256
   ./bin/forgesworn-node verify
   ./bin/forgesworn-node pair
   ```

3. **Check the managed room host from outside its network.** Confirm trusted
   TLS, the host's signed identity on pairing, and reachable WSS at `/events`.
   In the managed profile, `/node/v1/info` returns the advertised room profile
   and `/node/v1/status` reports readiness. `verify` covers the gateway path.
   Use a real admitted call to prove external TURN allocation and media.
   [Room API](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-operations.md#public-api-behind-the-tls-front)

The managed standalone gateway serves the room routes and bundled Wildbloom
API on the same HTTPS name. The TURN name serves Spry. Pair with the local CLI
over an SSH terminal.

```mermaid
flowchart TB
    Clients["KithMoot clients"]
    Operator["Node A operator"]
    subgraph Host["Node A"]
        Web["node-a.example.org<br/>HTTPS and WSS"]
        Turn["turn.node-a.example.org<br/>TURN TLS"]
        Desk["Room supervisor"]
        Wok["Wok room relay"]
        Spry["Spry"]
        Storage["Wildbloom<br/>Blob storage"]
        Web -->|Room API| Desk
        Web -->|Events| Wok
        Web -->|Blossom API| Storage
        Turn --> Spry
        Desk -->|Access grants| Wok
        Desk -->|Access grants| Spry
    end
    Clients -->|TCP 443| Web
    Clients -->|TCP 443| Turn
    Clients -->|TURN 3478 or 5349| Spry
    Operator -->|SSH and local pairing| Desk
```

With the hosted profile, clients make outbound HTTPS and WSS connections to
the room host. Spry offers UDP/TCP TURN and TURN over TLS on TCP 443 at the
TURN hostname. Keep the documented UDP allocation range and outbound UDP
available on the **server**, including when clients use TLS. Browser guests
need a reachable room HTTPS/WSS endpoint and Spry. [Standalone network requirements](../README.md#requirements) · [Spry private-node profile](https://github.com/forgesworn/spry-turn/blob/main/docs/standalone.md#private-node-profile)

## Create the rooms and invite guests

1. Each owner pairs their KithMoot client with their own managed room host.
   Use **New room → Host on my node** on each client to create a private room
   for that owner. Check **Hosted on** in each room.
2. For each combination of friends, one owner creates the room on the chosen
   host and shares its signed invitation link with those friends. Each
   recipient uses **Ask to join**. The keeper opens KithMoot and chooses
   **Let in**. The signed grant covers that device in that room on its host.
   Start with pairs on A and D, then add an overlapping trio on C and the
   all-four room on B to check that clients open each room on its own host.
3. Pass the room's invitation link to a guest who uses a supported browser.
   KithMoot creates the guest's signing identity locally, so they can ask to
   join without an account or a node. A member can pass on the link the keeper
   shares. In the present profile the room keeper approves access.
   Delegating approval to other participants would need a change to the
   room's authority model. [Guest journey](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-ui-review.md#screens-and-expected-results) · [Grant rules](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-clients.md#keeper)
4. For a one-off invitation, create a separate room with just the intended
   participants. Admission grants access to the selected room and its keys.
   A new room keeps the friends' earlier conversations out of that visit.
   Once admitted, exchange a message, join the call and use **Share screen** on
   a supported browser or app. Check both sending and receiving on the target
   devices. Browser screen capture depends on the OS and browser permissions.

```mermaid
sequenceDiagram
    participant Guest as Browser guest
    participant Wok as Wok room relay
    participant Keeper as Keeper client
    participant Node as Room supervisor
    participant Spry as Spry TURN
    Keeper-->>Guest: Sends invite link
    Guest->>Wok: Sealed join request
    Wok-->>Keeper: Delivers request
    Keeper->>Node: Signed device grant
    Node->>Wok: Apply room access
    Node->>Spry: Apply TURN access
    Node-->>Keeper: Both paths granted
    Keeper->>Wok: Sealed answer
    Wok-->>Guest: Sealed grant and keys
    Guest->>Wok: Encrypted room events
    Guest->>Spry: TURN credentials and call media
```

Use the room's **Remove** action when someone should lose access. The keeper
revokes that person's device grants and changes the room key. Verify loss of
Wok access and live TURN allocations, including attempted reuse of a cached
login. Use the room's close operation to end the whole room. Device copies and
provider snapshots have their own retention. [Removal and closure](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-ui-review.md#screens-and-expected-results)

## Add Link between the nodes

Pair each node that needs a Link route with the host of that room. In the
proposed setup, A, C and D can each reach the group room on B through their own
nodes. That room needs at most three host pairings for these four operators.
For a room on C, C is the host and peers can approve routes to C. Each route
needs the two operators' approval for the peer and the specific room. The
room's keeper still grants access to individual devices.

Use the [paired Link quickstart](https://github.com/forgesworn/forgesworn-link/blob/main/docs/paired-quickstart.md)
to check relayed transport with a disposable file. The [Link recovery probe](https://github.com/forgesworn/forgesworn-link/tree/main/acceptance/iroh-recovery)
covers direct paths and a simulated UDP outage. The proposed room integration
would preserve the server identity and signed device grants while carrying
only the approved room's admission and Wok traffic. Node administration stays
local. Spry on the host handles media, and browser guests connect to the host's
reachable endpoints.

```mermaid
flowchart TB
    A["Node A"] -->|Link| B["Node B<br/>Link endpoint"]
    C["Node C"] -->|Link| B
    D["Node D"] -->|Link| B
    A -.->|WSS fallback example| Relay["Approved Link relay"]
    Relay -.-> B
    B --> Room["Node B<br/>Group room admission and Wok"]
    Guest["Guest's browser"] -->|HTTPS and WSS| Room
    Clients["Four friends' KithMoot clients"] -->|TURN media| Spry["Node B<br/>Spry"]
    Guest -->|TURN media| Spry
```

Use Link pairing to authenticate transport peers and the keeper's grant to
authorise room access. A friend of a friend can use the room's signed invite
to ask to join, and the keeper admits their device separately. Private-room
state stays with its chosen host in the first trial.

### Home nodes and restrictive networks

For a standalone home node behind CGNAT, select the opt-in Link profile and
pair the home node with an approved, reachable edge. Both adapters connect
outbound to the operator's chosen WSS relay. Guests use the normal HTTPS and
WebSocket room endpoints and Spry TURN/TLS through the edge on TCP 443. The
home node terminates TLS, serves admission and Wok, and runs Spry. Each home
operator can choose their own pair and keep their own room state.
[Home node setup](link-home.md)
[Link relay and transport](https://github.com/forgesworn/forgesworn-link/blob/main/docs/paired-quickstart.md#what-the-relay-sees)

The direct profile uses a reachable Linux host for the room and Spry. If a
client's VPN blocks UDP, Spry's TURN TLS path on TCP 443 can keep media
working where the VPN permits that traffic. Spry carries browser and native
call media.
[KithMoot network recovery](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-network-recovery.md)

The home-to-edge profile forwards the existing signed node hostname so
invitations keep binding the room authority and its endpoints. Native routes
from one friend's node to another remain part of the planned integration.

## Use Wildbloom for files

Each standalone node includes its own Wildbloom store. Point the Wildbloom
client at that node's HTTPS origin and use an authorised signer to upload a
client-encrypted file. The pilot's Wildbloom health endpoint returned `200`
on 28 November 2026. The current gateway checks the owner signature for uploads
and mirrors. Anyone with a blob hash can fetch its ciphertext. The file key
stays with the client. An owner can instruct their store to fetch a copy of a
blob by hash from a publicly reachable HTTPS source. [Standalone storage routes](../README.md#default-profile-public-and-private-paths) · [Wildbloom Node](https://github.com/forgesworn/wildbloom-node)

Room attachments are a separate integration. The managed KithMoot room profile
sets files off, and a chat or TURN grant carries no upload rights. Wildbloom
already has a closed-group mode with keeper-signed device grants and
authenticated reads. Start shared files there. Clients need to encrypt each
file with a fresh key, send its reference and key inside the encrypted room,
and grant and revoke access to the store with room membership. File retention
and copying between authorised group stores need their own rules. [Wildbloom group grants](https://github.com/forgesworn/wildbloom-node/blob/main/docs/GROUP-GRANTS.md) · [Managed room API](https://github.com/forgesworn/kithmoot/blob/main/docs/kithmoot-node-operations.md#public-api-behind-the-tls-front)

## Where Vennel fits

Vennel defines how private messages travel through authorised routes, how
clients show the path actually used and when they hold delivery because the
required route is unavailable. It composes the app and signer with transports
such as Link and a circle-owned Bothy. Its stronger profiles aim to reduce
metadata exposure with quiet delivery and manage membership and message keys
with Messaging Layer Security (MLS). MLS gives the group a way to protect old
messages from later key compromise and recover future protection after a
compromised device is removed. The standalone Wok room grant and the scoped
browser route to Bothy are available pieces of this work. [KithMoot private room routing](https://github.com/forgesworn/kithmoot/blob/main/docs/browser-room-activation.md) · [Browser Link carrier](https://github.com/forgesworn/kithmoot/blob/main/docs/browser-link.md) · [MLS standard](https://www.rfc-editor.org/rfc/rfc9420.html)

As of 28 November 2026, the protected Invitation Preview is still in
qualification. The contract is merged and there is lab evidence for parts of
joining, messaging, restart, removal and rejoin. It still needs one exact
mixed browser and Android candidate covering the remaining faults, invitation
and revocation metadata, and a removed member's old keys failing to decrypt
post-removal messages. Independent security, physical signer and device, and
release acceptance follow. The four-friend chat and call recipe uses KithMoot's
managed room admission, Wok and Spry. The browser MLS route remains a
development preview. [Browser MLS preview](https://github.com/forgesworn/kithmoot/blob/main/docs/browser-mls-room-custody-preview.md)

## What each participant and operator can see

| Who | Boundary for a private room |
| --- | --- |
| Admitted devices | They can read the messages and files they receive, and capture calls and screens they see. Revocation must cut off future grants and keys. Copies already made remain with the recipient. |
| Node, relay and hosting operators | Wok sees room-scoped device keys and encrypted events. Wildbloom sees ciphertext sizes, hashes and access. Spry forwards DTLS-SRTP between members' devices. Operators can observe IP addresses, connection times and traffic volume. Enforce retention for access logs, grants and backups. |
| Other members and internet intermediaries | With relay-only ICE, the candidates exchanged between members carry the relay's address. Network providers can still see a client's connections and traffic patterns. Check actual network contacts through admission, calls, attachment fetches and failure. |
| Browser app delivery | Browser code handles plaintext on the device, so a guest trusts the code served by the app origin as well as the browser and extensions. Qualify the exact browser build alongside installed clients. Independently hosted builds let the guest path survive losing a web host. |

For calls, bind WebRTC signalling and peer fingerprints to the admitted
devices and prove that they remain the encryption endpoints across relays,
network changes and credential renewal. Protection of future messages, files
and live tracks after removal needs its own tests. Match those tests to the
chosen room profile. [WebRTC security architecture](https://www.rfc-editor.org/rfc/rfc8827.html) · [KithMoot node metadata map](https://github.com/forgesworn/kithmoot/blob/main/docs/design/2026-11-02-kithmoot-node.md#4-metadata-map) · [Wildbloom threat model](https://github.com/forgesworn/wildbloom/blob/main/docs/THREAT-MODEL.md)

## Censorship resistance and recovery

Separate nodes keep their own rooms running when another host goes down.
KithMoot can move an existing room onto its first managed node by preparing
device grants, backfilling encrypted history and publishing its signed
destination. Once pinned, the room needs the original hostname and node
identity for a backup restore. Moving an already pinned room after losing
its host or name requires a keeper-authorised replacement protocol.
[Existing room migration](https://github.com/forgesworn/kithmoot/blob/main/docs/plans/2026-11-08-existing-room-node-migration.md) · [Standalone backup and restore](../README.md#back-up-and-restore)

Add room history and file replicas on nodes approved by the keeper and those
operators. Encrypt exports and keep recovery keys separately under member
control. Verify the signed move against the room's authority and reconcile
membership against the latest trusted state. Reject stale routes and grants,
then re-admit devices with fresh keys for future traffic.

Qualify recovery on infrastructure run by different operators. Disable the
original host and its route in the test, start the chosen replacement, and
check that the same room identity, authorised history and files can be
recovered. The replacement must reject revoked devices and old grants.
Members must still be able to obtain the signed app and room route through
another source they control. A backup on the same provider helps with a disk
failure. The provider-loss test requires an independent copy and route.

### 3 December 2026 recovery drill

This isolated Docker trial used two independently paired test operators on one
ARM64 host, ForgeSworn Node `3954811b6`, KithMoot SDK `945ba35f3`, and the
KithMoot Node RC1 managed bundle with manifest SHA-256
`2a5b6d8eeb193261d4b20067de4e68db418be62c0955da73f9e8ba7cf5f884fd`.
The replacement booted from a verified copy of the bundle mounted into a
cached container image. The mirror was staged before the simulated outage.

| Check | Result |
| --- | --- |
| Android from an independent copy | A network-isolated mirror supplied both APKs and the signed release manifest. Verification accepted the original manifest, rejected a modified copy and checked the APK digest and signing certificate. An offline Android API 35 emulator installed production `0.6.203` (226), then upgraded in place to `0.6.204` (227) with the original install time preserved. |
| Public Android copies | Zapstore's signed catalogue resolved to the same `0.6.204` APK as the GitHub release. Both public downloads matched SHA-256 `8f36847a378766d6dc75294aa4e4543b7a79dfce03dcc3f40276d0b358078a14`. GitHub also served exact copies of the direct release manifest and signature from the pinned KithMoot revision. [Android release](https://github.com/forgesworn/kithmoot-android/releases/tag/v0.6.204) · [Zapstore APK](https://cdn.zapstore.dev/8f36847a378766d6dc75294aa4e4543b7a79dfce03dcc3f40276d0b358078a14.apk) · [Signed manifest and signature](https://github.com/forgesworn/kithmoot/tree/945ba35f36da5ad4ed96473eb84fb7ec38ea2276/site) |
| Existing room on a new hostname and identity | The original node and HTTPS route were removed from the fixture network. The fresh replacement paired successfully. The saved room contacted only the original signed origin and ignored an unsigned substitution. The cold copy of the original state also refused startup with the changed managed configuration. |
| Original hostname with a new relay IP | Startup refused the copied room state even though it retained the original hostname and service identity. The managed configuration check requires the original advertised relay IP. |
| Cold rehome with the established settings | A new container using the copied state, original hostname and advertised relay IP recovered the same service identity. Two active devices used fresh authenticated connections to decrypt retained chat and exchange a new encrypted message. Spry accepted a fresh UDP TURN allocation. The revoked device stayed removed and Spry refused its previously issued credentials while they were still unexpired. |

The room trial copied a stopped test data volume. The separate CLI backup and
restore suite passed all seven tests on the same checkout, including the
encrypted archive restore on a fresh installation.

```sh
FORGESWORN_TEST_DOCKER=1 python3 -B -m unittest discover -s tests -p test_backup.py -v
```

The current direct Android updater uses one origin for the manifest, signature
and APK. The published Android alternative distributes the signed APK. The
public ForgeSworn Node RC1 release has no managed bundle attached, so the staged
mirror's copy is a prerequisite for this restore drill. [Direct updater source](https://github.com/forgesworn/kithmoot-android/blob/a3d6a9a48554ecc7a28a67a7a33bcfaf4e559b11/app/src/main/kotlin/dev/forgesworn/kithmoot/update/UpdateFlow.kt#L42) · [Node RC1 release](https://github.com/forgesworn/forgesworn-node/releases/tag/v0.1.0-rc.1)

### Relay IP restore follow-up

A follow-up used the same ARM64 managed bundle and KithMoot SDK, this time with
two Compose installations on distinct isolated subnets. The original booted
with relay IP `192.0.1.243`, wrote encrypted chat and issued TURN credentials.
The CLI made an encrypted backup, then the original containers and their
network were removed. Ordinary restore refused the changed IP
and rolled the replacement back to an empty installation.

`restore --rebind-relay-ip` then loaded the same archive on the replacement
with the original hostname and service key. Spry accepted a fresh UDP TURN
allocation that advertised `192.0.1.251`. Two active devices decrypted
retained chat and exchanged a new message through fresh authenticated WSS
connections. The removed device stayed revoked and its unexpired TURN
credentials were refused. [Replacement IPv4 restore](../README.md#restore-managed-rooms-on-a-replacement-ipv4-address)

### Local DNS cutover with call media

On 3 December 2026, the [RC8 release](https://github.com/forgesworn/forgesworn-node/releases/tag/v0.1.0-rc.8)
restored an encrypted backup of the ARM64 managed bundle named above. The
source was shut down and its HTTPS address was unreachable before the test DNS
server changed the A records for `room-cutover.test` and its TURN hostname
from `192.0.1.243` to `192.0.1.251`. Both HTTPS and TURN certificates matched
the originals. KithMoot SDK `c4cc67593` verified the original signed origin
and service key. Both admitted devices decrypted the retained message, and the
second device sent an encrypted reply that the first device read.

Two Chromium 151 contexts verified the HTTPS address and negotiated a fresh
WebRTC call before and after the cutover. The peers kept their signed TURN
hostnames and used a selected relay-to-relay candidate pair at the expected
IPv4 address in each phase. One peer used UDP on port 3478. The other used
TURN over TLS on port 443.

| Phase | Incoming audio samples, UDP / TLS | Decoded video frames, UDP / TLS |
| --- | ---: | ---: |
| Source | 35,520 / 36,960 | 16 / 16 |
| Replacement | 35,520 / 35,520 | 16 / 15 |

Both directions registered nonzero audio energy and displayed video. The trial
used a single isolated Docker bridge, a private DNS server and a test
certificate. The harness supplied signalling and created fresh peer
connections.

### Public IPv4 cutover within Hetzner

Later on 3 December, the RC8 release ran on two disposable Hetzner VMs in
Helsinki and Nuremberg. Both ran Ubuntu 24.04 on AMD64. The verified ARM64
managed-room image ran under QEMU user-mode emulation, and RC8's pinned
AMD64 Wildbloom image ran natively. Two isolated Chromium profiles used the
published KithMoot web app, with synthetic media and accounts. The harness
kept test accounts off public Nostr relays. The app used the real node's HTTPS,
WSS and signed TURN endpoints.

Helsinki had served authenticated room chat and a two-way call over TURN/TLS
before it shut down. Nuremberg restored the encrypted RC8 archive with
`restore --rebind-relay-ip`. Public HTTPS and TURN/TLS on port 443 presented
the original Let's Encrypt certificate, and the node reported the original
service key. Both DNS-only records had a 60-second TTL. The two authoritative
servers and the Cloudflare and Google public resolvers all returned the
replacement IPv4 address six seconds after both record edits were submitted.
The interval from the original becoming unreachable to those DNS checks was
79 seconds.

Both original KithMoot tabs recovered the active call and exchanged a new
message. Neither tab had reloaded or gone through room admission again.
After reopening, both devices read the retained chat, exchanged a fresh reply
and started a new call. Chromium's selected relay pairs used the expected
public IPv4 address. Each receiver registered nonzero audio energy and a
visible remote picture.

| Call phase | Selected TURN transports | Incoming audio samples | Decoded video frames |
| --- | --- | ---: | ---: |
| Helsinki before outage | TLS / TLS | 60,000 / 69,120 | 13 / 17 |
| Nuremberg in the original tabs | TLS / TLS | 84,960 / 86,880 | 19 / 19 |
| Nuremberg after reopening | TLS / UDP | 96,480 / 94,560 | 14 / 17 |

Wildbloom rejected an upload signed by an unrecognised key. The owner uploaded
a disposable encrypted blob before the backup and downloaded it after the
cutover. The ciphertext matched its original SHA-256 digest and decrypted
locally to the original bytes. The replacement also returned a public UDP
STUN binding response on port 3478.

RC8's default `verify` used the installed certificate chain as its trust
store and rejected the public issuer. On the Ubuntu replacement,
`verify --ca-file /etc/ssl/certs/ca-certificates.crt` passed the restricted
public API, readiness, Wok WebSocket, Wildbloom health and trusted TURN/TLS
checks.

Relay IP rebinding requires the original hostname. A saved managed room
pins the signed room descriptor, including its origin and service key. The
ordinary-room move flow announces its signed destination through the source
room's live control channel. Recovery after loss of the original hostname
or service identity needs a keeper-authorised destination that saved clients
can verify and discover while the source is unreachable.

The public drill used two locations under one hosting account and retained
Cloudflare DNS and Let's Encrypt. Qualifying DNS-provider loss requires
serving the original hostnames from independent authoritative DNS and checking
resolution and recovery with existing clients. Public issuer replacement,
loss of the hosting account, physical GrapheneOS, and installation through
the Zapstore app also remain unqualified.

## Prove the setup

The standalone Docker trial used KithMoot node `0.1.0-rc.1` on Linux ARM64
and the pinned Wildbloom image on emulated AMD64. On an isolated network with
a test certificate, it passed owner pairing, guest admission, two-way SDK
chat, signed TURN allocations including TLS on 443, guest revocation, a
Wildbloom ciphertext round trip and backup restoration. Run the following
checks with the actual devices and networks to qualify the shared rooms.

### Restrictive network tests

On 28 November 2026, a disposable copy of the managed Compose node at
`b0052c2` issued signed TURN credentials to two Chromium 156 peers on separate
Docker LANs. Each LAN had an outbound-only source NAT router. Firewall counters
confirmed the allowed paths and blocked packets. The peers exchanged signalling
through the test harness and used the node's advertised TURN URLs for media.

| Client egress | Observed result |
| --- | --- |
| UDP 3478, STUN only | Both peers gathered NAT-mapped candidates. The call stayed disconnected. |
| UDP 3478, TURN | Both peers selected UDP relay candidates and exchanged media. |
| TCP 3478, UDP blocked | Both peers selected TCP relay candidates and exchanged media. |
| TCP 443 only | Both peers selected TURN over TLS through the node gateway and exchanged media. |
| UDP 3478 on one LAN, TCP 443 on the other | The peers selected their respective UDP and TLS relay paths and exchanged media. |
| Relay ports blocked on both LANs | Both peers stayed disconnected with no direct fallback. |

In each connected case, both browsers received synthetic audio, decoded two
video tracks modelling camera and screen share, and exchanged data-channel
messages. The signalling carried only relay candidates, with no client IPs in
their related-address fields. [WebRTC statistics](https://www.w3.org/TR/webrtc-stats/)

On the public Spry 0.4.2 pilot, a Mac using Proton VPN and a client on a separate
Hetzner host exchanged authenticated TURN packets in both directions over
TLS/443 with certificate validation. The test also passed between a TLS client
and a UDP peer through the pilot's public relay port.

### Two-host browser guest trial

On 29 November 2026, a Mac keeper in Chromium 151 paired KithMoot web with a
disposable managed Compose node running KithMoot Node `0.1.0-rc.1`. A fresh
Chromium 156 guest on a separate Hetzner host joined over private SSH forwards.
The guest container had no external network interface. Its test routes
carried TCP to the app and to the node's HTTPS, Wok WSS and Spry TURN/TLS
gateway. Both browsers selected relay candidates and TURN over TLS on 443
using the node's signed credentials.

The guest waited for approval before chat opened. After admission, both
browsers exchanged chat, microphone audio and moving camera video. Inspection
of the Wok frames found zero plaintext matches for the two test messages or
raw ICE candidate lines. On KithMoot web `2d822c64`, stopping a share left the
last frame on the remote screen for over 30 seconds. The browser's playback
clock was still advancing after new video frames stopped arriving.

With the local KithMoot playback fix (`f5ae6377`), both participants shared
moving synthetic screens and the other browser cleared each one within nine
seconds of stopping. Camera and audio continued. The guest lost its room
access after removal and the node confirmed that it revoked access and
purged stored messages when the keeper closed the room.

KithMoot's wider Chromium media suite passed eight of ten cases on its first
run with the fix. The dual-camera case passed both retries. The two-person
camera case was intermittent with both the original and patched web builds.

This trial used a fixture CA and synthetic capture. The field trial below
uses a reachable managed-room host and the participants' actual clients,
networks and screen capture.

### CGNAT browser trial

On 29 November 2026, two Chromium 156 browsers on separate Docker LANs ran
KithMoot web with the local screen-share fix (`f5ae6377`). The room used the
ForgeSworn Node gateway at `b0052c2` and KithMoot Node `0.1.0-rc.1`. Each LAN
router translated its browser's source address into `100.64.0.0/10`. A
carrier router then translated both subscribers to a single outward IPv4
address. Linux firewall counters confirmed both translations and counted
blocked UDP in the TCP-only runs. [RFC 6598](https://www.rfc-editor.org/rfc/rfc6598.html#section-7)

| Network | Selected Spry path on both browsers | Result |
| --- | --- | --- |
| Clients behind CGNAT, reachable node, UDP available | TURN on UDP 3478 | Two-way Wok chat, microphone audio, moving camera video and screen sharing passed. |
| Clients behind CGNAT, reachable node, TCP 443 only | TURN over TLS on TCP 443 | All four passed in both directions. |
| Clients and home node behind CGNAT, TCP 443 via an outbound forward from the home node | TURN over TLS on TCP 443 | All four passed in both directions. |

In the home-host run, the carrier dropped a direct inbound probe. The guest
could reach the room only while the home node's temporary outbound SSH forward
to the test edge was up. The edge passed encrypted TCP traffic and TLS
terminated on the home node. Room admission, Wok and Spry all ran on that
node. The edge could observe connections and traffic timing.

All three runs required keeper approval for a fresh guest, selected
relay-only media candidates and cleared each stopped screen share in about
6.5–7.5 seconds while camera and audio continued. The node reported revoked
access and purged stored messages after closure. The test used a fixture CA,
synthetic capture and two web clients. The field checks still need a real
carrier connection and the desktop, Android and web clients used by the group.

### ForgeSworn Link home-node trial

On 29 November 2026, the Link home profile was exercised with the same
KithMoot web fix (`f5ae6377`), KithMoot Node `0.1.0-rc.1` and ForgeSworn Link
`61299b4` in locally built adapters. The home node and both Chromium 156 clients
were on separate LANs behind the simulated carrier. The carrier allowed only
the needed TCP 443 destinations, counted blocked UDP and dropped a direct
inbound probe to the home LAN. The home and edge adapters connected through the
approved Link WSS relay with its TLS certificate pinned.

The keeper admitted a fresh guest. Two-way Wok chat, microphone audio,
moving camera video and screen sharing passed. Both peers selected relay-only
TURN over TLS on TCP 443. The other browser cleared each stopped share
within 7.5 seconds while audio and camera continued. Wok frame inspection found
zero matches for the sample messages or raw ICE candidate lines. Removing the
guest cleared its saved device access. Room closure reported revoked access and
purged messages.

External checks verified room identity, WSS and TURN/TLS, and confirmed that
Wildbloom, the dashboard and unsigned room status were private. The edge
closed new connections while the home adapter was stopped. The same node was
reachable after restarting either adapter and after restoring a blocked home
connection to the WSS relay. This used synthetic capture and two browsers.
Field qualification needs the actual carrier networks and clients.
[Link home recipe](link-home.md)

### Four friends and a guest

Four friends and a browser guest means five active devices if each person
joins once. A full-mesh relay-only call needs at least 20 TURN allocations
for five devices. ICE gathering, additional devices and connection replacement
during credential renewal can require more. Size the chosen host using measured
peak allocations and media bandwidth for the actual group and other concurrent
calls. The Link home profile also shares a stream budget across Wok,
room admission and TURN. [Room and call capacity](room-capacity.md)

| Check | Pass condition |
| --- | --- |
| Independent rooms | Each keeper can chat in their own room. Friends and the browser guest get access only to the rooms that admitted their devices. Test this for separate rooms hosted on the same node as well as across nodes. |
| Overlapping rooms | The pairs, trio and all-four room can exchange chat and reopen on their expected hosts. Check that one client can switch between admitted rooms across A, B, C and D while retaining its own node pairing. |
| Browser guest | A fresh browser can request access. After admission all five can exchange chat, reconnect and read the expected history in the visit room. The guest remains outside the earlier rooms. |
| Calls on restrictive networks | All four friends join the guest from their usual networks and VPNs. Everyone can hear and see each other. Log selected relay candidates and intended Spry counters. In a controlled test, block client UDP and verify TURN TLS on 443 through credential renewal. Check peak allocations and bandwidth. |
| Screen sharing | A friend and then the browser guest share a screen from a supported platform. The other participants can read it. Stopping the share clears it for every viewer while audio and chat continue. |
| Wildbloom owner storage | Encrypt a disposable sample in the client, upload with an authorised signer and fetch the same ciphertext by hash. Verify local decryption and confirm that room admission alone gives a guest no upload rights. |
| Failure and revocation | Stop one host in the test environment and confirm the clients keep its rooms pinned while other hosts' rooms work. After recovery, remove a guest and verify that the guest loses chat and call access, including cached TURN logins. The other rooms still work. |
| Link route when integrated | Test direct and forced WSS paths from three peers to the group host. Revoke one route and verify that the other peers still work. Verify separately that withdrawing a room grant ends its access even when the Link pairing is active. |

Record the exact node and client versions, selected routes and results. Exercise
the actual desktop, Android and web clients that will use the room. Complete
the fresh-room trial before migrating a conversation with existing history.

## Work towards release

1. **Qualify the managed room package with four owners and a guest.** The
   standalone Compose option now bundles the room supervisor, Wok, Spry and
   Wildbloom. Run the same checks on the standalone and Archy packages with
   desktop, Android and web clients on separate networks.
2. **Wire in private room files and qualify home-node routes.** Test an encrypted file
   round trip with a fresh device, then check retrieval and upload denial on
   removal. Exercise the Link room route from real home networks and an
   approved WSS relay with UDP blocked. Verify the guest path independently.
3. **Qualify Vennel's protected profile alongside the node work.** Complete
   the mixed-client invitation, key-change and metadata gates. Measure what
   the room host, relay and network can see on direct, relayed and failed
   paths. Require the protected profile's security and device evidence before
   enabling it.
4. **Prove provider independence.** Restore a room on a second operator's
   install, with the first host and relay absent. Check the encrypted history,
   file access and new calls across the replacement paths. Confirm the member
   and guest clients stay on approved infrastructure throughout.

# Optional MLS home and restore witness

This is a private trial. The clients run Messaging Layer Security (MLS).
The Node home runs Bothy's Vennel MLS service for encrypted delivery,
invitations and device grants. The independent witness records the latest
confirmed state so the home can check for rollback on restart.

Use two machines with independent, persistent storage. This release pins
one witness per home. A witness cannot replace the home or reconstruct
messages. Extra Wildbloom copies do not form a witness quorum. Keep
the witness available for covered writes and restarts.

## What changes

- The normal Spry, Wok, Wildbloom, Link Home, TLS and room commands keep
  their current configuration. Existing rooms stay on their current protocol.
- Each role uses a separate Compose project, a labelled external volume,
  a local image ID and a private `.mls/` directory. No automatic image pulls,
  public service ports, direct peer connections, push, event replication,
  public blob hosts or Cadence worker are enabled by this profile.
- The home has a 1 GiB event budget with 256 MiB minimum free space. Each
  daemon has a 1 GiB local pool. These limits do not reserve physical disk.
- The daemon retains the Bothy keeper model. The signed `master-1` profile
  needs no Stash identity. The master still has keeper authority. It links
  the signer and node public keys on the chosen Nostr relays. Devices need
  separate grants. Do not sign a claim for an unknown node.

## Prepare both machines

Use a matching reviewed checkout of Bothy containing `master-1`,
`witness init --new-node`, `vmls init --require-master-claim` and `vmls check`. From that checkout on each host,
build the image locally for its own architecture.

```sh
docker build --target mls-runtime -f deploy/Dockerfile \
  -t local/forgesworn-bothy-mls:master-1 .
```

Review the source and local image before use. The CLI checks the capability
labels and records the immutable ID of the selected image. A label does
not authenticate the publisher. Use Docker Compose v2 or newer and Python 3.
Run the remaining commands from this Node checkout on the indicated host.

Provide a private Link relay and a private Nostr relay accessible to the
keeper and both roles. The Nostr relay must accept their signed owner
claims and status events. Check its access policy first. This command
does not change Wok permissions, start a public relay or provision tunnels.
Set `LINK_URL` and `NOSTR_URL` to the agreed relay URLs in your shell.
Keep credentials out of the URLs. Secure WebSockets are supported. For
a closed SSH trial, the following is an example once the forwards exist.

```sh
export LINK_URL=ws://127.0.0.1:17443
export NOSTR_URL=ws://127.0.0.1:17445
```

Every participant needs the same approved Link URL, including scheme,
port and path. For loopback each machine must forward to the same relay.
On Linux the service uses host networking. On Docker Desktop it uses a
bridge and forwards only the configured unprivileged loopback ports to
the same ports on the Mac. These forwards listen on container loopback
only. Keep the SSH sessions up throughout the trial. Do not enrol a live
device against a temporary route.

## Device admission from different networks

For a Link relay with device admission, choose its exact canonical WSS
URL on every device. Build the admission-capable MLS image and add
`--require-link-grant` to both setup commands below. Before pairing
or starting either role, install that role’s own grant on its host.

```sh
./bin/forgesworn-node mls set-link-grant < /private/path/to/this-node.key
```

Use a protected file containing a single 64-character lowercase hex
grant. The command copies the grant into the stopped service’s private
volume. Run it again while stopped to replace a grant. Revoke the old
one at the relay. Use a different grant per installation. The signed
relay URL, the profile and the process arguments contain no key.

Check client support before creating a live profile. Each client needs
an admission-capable Link transport. Keep the signed claim and status
relay on a private path. The grant does not replace either the keeper
claim or a mailbox grant.

## Initialise and enrol once

1. On the independent witness, run the following. Keep the witness node ID
   for the next step.

   ```sh
   ./bin/forgesworn-node mls setup --role witness \
     --image local/forgesworn-bothy-mls:master-1 \
     --link-relay "$LINK_URL" --nostr-relay "$NOSTR_URL"
   ./bin/forgesworn-node mls init
   ./bin/forgesworn-node mls pair
   ```

   Scan the code with the updated Bothy keeper in a private terminal.
   Choose **Set up MLS without Stash**. Verify owner delivery and publication.
   The keeper may also ask you to sign the phone's own claim. Pairing codes
   expire and are single use. Keep them out of tickets, logs and chats.

2. On the home, set `WITNESS_ID` to that ID. Initialise once.

   ```sh
   ./bin/forgesworn-node mls setup --role home --witness "$WITNESS_ID" \
     --image local/forgesworn-bothy-mls:master-1 \
     --link-relay "$LINK_URL" --nostr-relay "$NOSTR_URL"
   ./bin/forgesworn-node mls pair
   ```

   Use the same owner and the same master-only option. After successful
   delivery, run `./bin/forgesworn-node mls init`. This places the signed
   owner claim under the restore gate. A missing claim stops the command.

3. Transfer the exact `mls enrol` command printed by the home to the
   witness through a trusted session. Check the installation, writer,
   subject and initial digest against the home before running it there.
   The public enrolment record is retained locally in `.mls/enrolment.txt`.

4. Start the witness first and then the home. On each host run
   `./bin/forgesworn-node mls up` and `./bin/forgesworn-node mls status`.
   On the home run `./bin/forgesworn-node mls check`.

## Check and operate

`status` reports process and saved installation state. `check` asks the
running home to apply its restore read gate. It can reconcile a held
installation. Only `active` returns success. This confirms the state
since opening. Each covered write still requires witness confirmation.

If held, check both owner claims, shared private status relay, Link
addresses, SSH sessions, clocks and witness availability. If fenced,
preserve both stores for recovery. Never clear the volume, create a fresh
witness with the old identity or retry initialisation to clear a refusal.

## Pair a KithMoot device

After establishing a durable route, repeat these steps for each device.
Keep the single-use codes in a private terminal. Never send them through
a room, paste them into reports or redirect the commands to a file.

1. On the running witness, use `./bin/forgesworn-node mls pair-device`
   for KithMoot’s restore witness setup. Verify the device’s enrolment
   details and use `mls enrol` on the witness for its own writer.
2. On the running home, use `./bin/forgesworn-node mls pair-mailbox`
   for KithMoot’s Bothy connection settings. This checks the restore gate
   before asking the daemon for a ten-minute event route code. Older
   installations need the updated Compose file and `mls up` on the home
   to enable its private operator socket. Keep the existing volume.
3. Check the paired node and approve the intended storage permissions
   separately. Pairing alone grants neither group membership nor storage.
   Use a new test group first and verify invitations, receipt, restart
   and revocation on real clients.
A successful home check alone does not cover any of these steps.

`./bin/forgesworn-node mls down` stops that role and preserves storage.
Stop the home before the witness. The ordinary Node backup and restore
do not include this state. Retain the local profile and volume together.
Never restore a witness from the same snapshot as its writer or copy
a live identity to a second running node.

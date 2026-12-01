# Managed rooms behind CGNAT

Use this opt-in profile to host KithMoot rooms on a home Linux node. Guests
open the usual KithMoot invite in their browser. They reach the room hostname
and TURN hostname on TCP 443 at an edge the home operator chooses.

```mermaid
flowchart LR
    Guest["KithMoot keeper and guests"] -->|"HTTPS, WSS and TURN/TLS on TCP 443"| Edge["Reachable edge"]
    Edge -->|"Outbound WSS"| Relay["Operator-chosen Link relay"]
    Home["Home node behind CGNAT"] -->|"Outbound WSS"| Relay
    Home --- Services["Room admission, Wok and Spry"]
```

The home adapter initiates the pinned ForgeSworn Link session. The edge opens
one Link stream for each accepted TCP connection and passes on its TLS bytes.
The home gateway presents the certificates, serves room admission and Wok,
and hands TURN/TLS to the same node's Spry. KithMoot's signed grants still
enforce admission. Every published room uses the node's existing signed
identity. The loopback gateway accepts only the room and TURN names. The
dashboard, Wildbloom and unsigned room status stay on the local side.

The edge sees its clients' addresses, the hostnames in ordinary TLS handshakes,
connection timing and traffic volume.
The Link relay sees the addresses of the two adapters and their traffic
patterns. The home gateway uses the source address supplied by the paired
edge for the room API. Choose a trusted edge operator. The adapters log Link
session starts and each failed relay connection with its cause. The home
adapter logs lost sessions, and the edge logs failures to accept new
connections. They record no guest addresses, requests or connections.
[Link relay data](https://github.com/forgesworn/forgesworn-link/blob/main/docs/paired-quickstart.md#what-the-relay-sees)

## Set up the room route

1. **Choose a reachable edge and a WSS relay.** The edge needs a public IPv4
   address with TCP 443 reachable. It can use a dedicated listener or share
   the port with an existing TLS proxy that routes by hostname.
   [Share an existing TCP 443 listener](#share-an-existing-tcp-443-listener)
   Set IPv4 DNS records for the node name and its `turn.` name to that address.
   The Link WSS relay
   needs a reachable address distinct from the edge IPv4 address assigned on
   home loopback. The edge and relay can share a machine with distinct
   reachable addresses. Use a certificate-verified relay you chose. If it uses
   admission keys, provide the respective key file to each adapter with
   `--relay-admission-key-file`.
   [Run the Link relay](https://github.com/forgesworn/forgesworn-link/blob/main/docs/paired-quickstart.md)
2. **Prepare the home node.** On a fresh managed install, assign the edge
   address to home loopback with a `/32` so both of the room's Spry allocations
   can exchange packets locally. Keep the alias in the home machine's network
   configuration for reboots. Guided `setup --link-home` uses 128 Spry
   allocation ports on a fresh install. Explicit `SPRY_RELAY_PORTS` values
   take precedence. If you start from `.env.example`, set that value to
   `49160:49287` for the tested profile. Re-running setup on an existing
   managed node keeps its initial relay range. [Room and call capacity](room-capacity.md#choose-the-link-connection-budget)

   Issue a room certificate for both names using your DNS-01 client. The
   certificate and private key stay in the home node's `state/tls` directory.
   The commands below use `EDGE_IP`, `ROOM_HOST`, `OWNER_NPUB`,
   `BUNDLE`, `MANIFEST_SHA256`, `CERT_CHAIN` and `CERT_KEY` from your shell.

   ```sh
   sudo ip -4 addr add "$EDGE_IP/32" dev lo
   ./bin/forgesworn-node install-tls --public-host "$ROOM_HOST" "$CERT_CHAIN" "$CERT_KEY"
   ./bin/forgesworn-node setup --link-home --non-interactive \
     --public-host "$ROOM_HOST" --public-ip "$EDGE_IP" --owner-key "$OWNER_NPUB" \
     --room-bundle "$BUNDLE" --room-bundle-sha256 "$MANIFEST_SHA256"
   ```

   The installer checks that the chain is trusted, covers both hostnames and
   matches the unencrypted private key. Spry accepts RSA (2048–8192 bits),
   ECDSA P-256 or P-384, and Ed25519 keys. For a private CA, set `SSL_CERT_FILE`
   to a PEM file containing its trusted root and configure your clients to
   trust that root as well. The first install writes both certificate pairs
   without starting the node.

   After your DNS-01 client issues a renewed certificate, install it between
   calls using the hostname already configured on the node.

   ```sh
   ./bin/forgesworn-node install-tls --if-idle "$CERT_CHAIN" "$CERT_KEY"
   ```

   If a running service needs to restart, the command checks Spry's local
   TURN allocation count before publishing either file. Active allocations,
   an unavailable count or an uncertain service state defer the operation
   with exit code 75. Retry at
   the next quiet period. A DNS-01 deployment hook should alert on repeated
   deferrals and allow an operator to schedule maintenance before expiry.
   The dashboard also shows the current allocation count. Several allocations
   can belong to one call, and a new allocation can arrive after the check.

   Matching files leave active calls alone. To perform immediate maintenance,
   omit `--if-idle`. A changed pair restarts its running service and can
   interrupt calls. Keep the issued chain and key outside `state/tls` so you
   can rerun the command with those same files if installation stops partway
   through.
3. **Install the adapter on each Linux machine.** The release archives contain
   the native binary and systemd units. They support x86-64 and ARM64 Linux
   with glibc 2.35 or newer. Set `VERSION` to the release you intend to install.
   Run these commands from a fresh download directory as your normal user.

   ```sh
   VERSION=v0.1.0-rc.6
   package="forgesworn-room-link-linux-$(uname -m)"
   base="https://github.com/forgesworn/forgesworn-node/releases/download/$VERSION"
   curl -fLO "$base/$package.tar.gz"
   curl -fLO "$base/SHA256SUMS"
   awk -v archive="$package.tar.gz" '$2 == archive { print }' SHA256SUMS | sha256sum -c -
   # Continue only after sha256sum reports OK for this archive.
   tar -xzf "$package.tar.gz"
   sudo install -m 0755 "$package/forgesworn-room-link" /usr/local/bin/
   sudo install -m 0644 "$package"/systemd/*.service /etc/systemd/system/
   sudo install -D -m 0644 "$package/systemd/forgesworn-room-link.conf" /usr/lib/sysusers.d/forgesworn-room-link.conf
   sudo systemd-sysusers /usr/lib/sysusers.d/forgesworn-room-link.conf
   sudo install -d -m 0755 /etc/forgesworn-room-link
   sudo systemctl daemon-reload
   ```

   To build from a checked-out release, use Rust 1.94.1 with
   `cargo build --release --locked --manifest-path room-link/Cargo.toml`.
   The built binary is in `room-link/target/release/` and the same units
   are in `room-link/systemd/`.

4. **Provision the pair on the home machine.** Use the relay URL you chose.
   For an explicitly pinned relay, add `--relay-cert-sha256` with the
   fingerprint verified through its operator.

   ```sh
   forgesworn-room-link provision --output state/room-link --relay "$LINK_RELAY_URL"
   sudo install -m 0600 -o forgesworn-room-link-home state/room-link/home.json /etc/forgesworn-room-link/home.json
   ```

   Transfer `edge.json` through the edge's private administration channel.
   On the edge, run
   `sudo install -m 0600 -o forgesworn-room-link-edge edge.json /etc/forgesworn-room-link/edge.json`.
   Use a separate pair per home node and protect each operator's backup.

5. **Start the services.** The edge unit defaults to a dedicated TCP 443
   listener. For an edge that already serves HTTPS, configure the socket
   described below before starting it. When the relay requires an admission
   key, install that host's key with mode 0600 owned by its adapter user.
   In the relevant `/etc/forgesworn-room-link/home.env` or `edge.env`, set
   `RELAY_ADMISSION="--relay-admission-key-file /etc/forgesworn-room-link/home.key"`
   (use `edge.key` on the edge). For a custom connection limit, also set
   `LINK_CAPACITY="--max-connections 128"` with your chosen value on both hosts.

   ```sh
   # On the edge
   sudo systemctl enable --now forgesworn-room-link-edge
   # On the home
   sudo systemctl enable --now forgesworn-room-link-home
   ```

   Read live local counts with
   `sudo forgesworn-room-link status --status-socket /run/forgesworn-room-link-home/status.sock`.
   Use the corresponding `forgesworn-room-link-edge` directory on the edge
   to see its capacity refusals. The home dashboard can read its socket when
   the dashboard user belongs to the `forgesworn-room-link-home` group.
   The home status also counts failed session attempts (`connectFailures`)
   and gives the latest reason (`lastConnectFailure`). The dashboard's Link
   home rows show both. The reason stays after a later session succeeds.

   If the edge stays disconnected, read
   `journalctl -u forgesworn-room-link-home` (or `-edge` on the edge).
   A relay certificate that does not match the pin logs
   `invalid peer certificate`, and a key the relay does not accept logs
   `relay admission refused`. While attempts keep failing, the home adapter
   spaces them up to 30 seconds apart.

   If the edge cannot accept a new connection, for example because it has run
   out of file descriptors, it keeps the connections it already carries and
   retries. It logs `Could not accept a room connection` with the cause at
   most once a minute while that continues. Either adapter logs
   `Could not accept a status connection` the same way when its status
   socket is affected. Each connection uses one
   descriptor on each adapter, and systemd usually limits a service to 1024.
   Raise `LimitNOFILE` in a drop-in before setting `--max-connections` near
   that.

   Allow TCP 443 to the edge from the intended clients and outbound WSS from
   both adapters to the approved relay. Use WSS on TCP 443 when the home
   network permits only that port. The home adapter connects only to
   the loopback gateway at `127.0.0.1:9445`. It reconnects to the same pinned
   edge after a session breaks. New guest sockets close while that session is
   unavailable. Each adapter defaults to 128 concurrent connections. For a
   different capacity, set the same `--max-connections` value on both `edge`
   and `home` and restart them between calls. The cap covers HTTPS, Wok and
   TURN/TLS across all rooms on the node. Size Spry and the gateway alongside
   the adapters for larger calls. [Room capacity](room-capacity.md#choose-the-link-connection-budget)

## Share an existing TCP 443 listener

Let the edge site's existing proxy accept the public connection and match the
room and TURN hostnames from its TLS ClientHello. Forward the original
connection to the edge adapter's Unix socket with PROXY protocol v1.
Leave TLS termination for those two hostnames on the home node. Keep the
proxy's ordinary HTTPS handling as the fallback for other hostnames.

```sh
forgesworn-room-link edge --pair /path/to/edge.json \
  --relay-admission-key-file /path/to/edge.key \
  --proxy-socket /run/forgesworn-room-link-edge/rooms.sock
```

The owning service needs write access to the socket directory. Use a private
directory such as mode `0750` and a group restricted to the edge adapter and
its trusted proxy. The adapter creates the socket with mode `0660`.
With systemd, assign that group and use
`RuntimeDirectory=forgesworn-room-link-edge` and `RuntimeDirectoryMode=0750`.
This also clears the socket if the adapter is killed.

With the release units, set the following in
`/etc/forgesworn-room-link/edge.env` and grant the trusted front proxy access
to the `forgesworn-room-link-edge` group. Use that socket path in the proxy
configuration below. Restart the proxy after changing its group membership.

```ini
EDGE_INGRESS="--proxy-socket /run/forgesworn-room-link-edge/rooms.sock"
```

For a front proxy that supports PROXY v1 over a Unix socket, for example
Caddy Layer 4 v0.1.2, put the match before the normal TLS wrapper. Substitute
your two hostnames, then validate the complete configuration on the installed
proxy before reloading it. Check this support when upgrading the proxy.

```caddyfile
servers :443 {
    listener_wrappers {
        layer4 {
            @rooms tls sni rooms.example.org turn.rooms.example.org
            route @rooms {
                proxy {
                    proxy_protocol v1
                    upstream unix//run/forgesworn-room-link-edge/rooms.sock
                }
            }
        }
        tls
    }
}
```

For another home node sharing this edge, give it a distinct pair of hostnames,
its own adapter socket and independent Link credentials. Grant each adapter
only its own relay credential. Any trusted process with access to a socket
can supply the address used by that home node for per-source limits.

## Verify from a separate network

```sh
./bin/forgesworn-node verify --link-home --public-host "$ROOM_HOST"
```

The check covers public room identity, the Wok WebSocket, TURN/TLS with
certificate verification and refusal of private routes. When run from the
matching Link home installation with its managed container running, `verify`
also warns if the stored Spry relay range is below the tested 128-port
profile. The off-network check needs only the public hostname and reports
public reachability. Use the local operator dashboard for room counts and
resource use. It tests the local Link gateway and reads the home adapter's
live counters from the status socket. To exercise the full path, run
`./bin/forgesworn-node pair`
on the home node, pair the keeper in KithMoot and admit a fresh browser into a
disposable room. Exchange messages, audio, video and a screen share each way.
With UDP blocked, check that both clients selected TURN/TLS on TCP 443.
Stop the home adapter while using the disposable room, confirm new
connections fail, then start it and check that the same node is reachable
again.

This profile carries TCP and WebRTC media between allocations on that home
node's Spry. See the [local group results and field checks](room-capacity.md)
for the tested call sizes and limits.

## Resize the Spry relay range

Choose the range for your planned calls. The tested two-room profile uses
`49160:49287` (128 ports). The managed bundle stores the range in
`/data/managed/node.json` inside its `spry-state` volume. Compose needs the
same range in `.env` at startup. Change both between calls, since bringing the
node down disconnects active clients.

1. On the home machine, from the existing installation directory, run
   `./bin/forgesworn-node backup`. Set `BACKUP` to the archive path it prints.
   Keep the archive, its `.meta` and the matching private `.env` copy.

   ```sh
   install -m 0600 .env "$BACKUP.env"
   ./bin/forgesworn-node down
   ```

2. Change `SPRY_RELAY_PORTS` in `.env` to the chosen `first:last` range. Use
   free UDP ports on the home host that do not overlap the node's listeners.
   The relay packets stay on home loopback for this profile, so keep these
   UDP ports private on the edge. In the same Compose project, run the
   managed image once with its normal user and entrypoint bypassed. The
   script updates only the stored relay range, leaving room and pairing
   state in the existing volume.

   ```sh
   unset ROOM_BUNDLE_SHA256 SPRY_RELAY_PORTS
   docker compose --env-file .env -f compose.yaml -f compose.rooms.yaml \
     -f compose.link-home.yaml run --rm --no-deps -T \
     --entrypoint /opt/kithmoot-node/runtime/bin/node spry --input-type=module - <<'NODE'
   import { readFileSync, renameSync, writeFileSync } from 'node:fs'
   const path = '/data/managed/node.json'
   const configuration = JSON.parse(readFileSync(path, 'utf8'))
   const range = /^([0-9]{4,5}):([0-9]{4,5})$/.exec(process.env.SPRY_RELAY_PORTS)
   if (!range || configuration.host !== process.env.PUBLIC_HOST) throw Error('Check the range and node hostname')
   const first = Number(range[1]), last = Number(range[2]), count = last - first + 1
   const listeners = [configuration.deskPort, configuration.spryPort, configuration.shelterPort,
     configuration.turnPorts.udpTcp, configuration.turnPorts.tls]
   if (first < 1024 || last > 65535 || count < 1 || count > 512 ||
       listeners.some(port => first <= port && port <= last)) throw Error('Choose a valid unused relay range')
   const updated = { ...configuration, relayPortFirst: first, relayPortCount: count }
   const temporary = `${path}.relay-resize`
   writeFileSync(temporary, JSON.stringify(updated, null, 2) + '\n', { mode: 0o600, flag: 'wx' })
   renameSync(temporary, path)
   NODE
   ```

3. Run `./bin/forgesworn-node up` and check the allocation range in the
   local dashboard. Verify from a separate network and place a test call in
   an existing room. If you need to roll back, restore the saved `.env`
   first and then restore its matching archive.

   ```sh
   install -m 0600 "$BACKUP.env" .env
   ./bin/forgesworn-node restore "$BACKUP"
   ```

## Certificate maintenance check

A disposable Linux node on 30 November 2026 used the managed ARM64 RC1 bundle
(`2a5b6d8e…`) and the production Link home Compose overlays. With one
authenticated TURN/TLS allocation, `install-tls --if-idle` returned 75. Both
readers kept their original start times and leaf, and the same allocation
accepted an authenticated refresh. Replacing the certificate files atomically
and reloading Nginx alone left both readers' file mounts on the old chain.
Fresh HTTPS and TURN/TLS connections through the gateway still received the
original leaf.

After the client closed its allocation, the guarded installer reported zero,
restarted Spry and Nginx, and both routes served the new leaf. Suspending the
Spry process made its status unavailable. In that case the installer deferred
without changing either pair, and the node operation lock rejected a second
installer during the check.

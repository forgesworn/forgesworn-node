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
edge for the room API. Choose a trusted edge operator. The adapter logs Link
session starts without recording individual guest requests or connections.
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
   install -d -m 0700 state state/tls
   install -m 0644 "$CERT_CHAIN" state/tls/fullchain.pem
   install -m 0644 "$CERT_KEY" state/tls/privkey.pem
   ./bin/forgesworn-node setup --link-home --non-interactive \
     --public-host "$ROOM_HOST" --public-ip "$EDGE_IP" --owner-key "$OWNER_NPUB" \
     --room-bundle "$BUNDLE" --room-bundle-sha256 "$MANIFEST_SHA256"
   ```

   Managed Spry uses the combined certificate for both its TLS paths. To renew,
   install the new chain in `fullchain.pem` and `turn-fullchain.pem` and the
   new key in `privkey.pem` and `turn-privkey.pem`, then run
   `./bin/forgesworn-node restart` between calls.
3. **Build and provision the pair.** From the repository root on each Linux
   machine, build the adapter with Rust 1.94.1 or newer. On the home node,
   provision one pair using the approved relay URL in `LINK_RELAY_URL`.

   ```sh
   cargo build --manifest-path room-link/Cargo.toml --release --locked
   room-link/target/release/forgesworn-room-link provision \
     --output state/room-link --relay "$LINK_RELAY_URL"
   ```

   For a pinned relay, add `--relay-cert-sha256` with the fingerprint verified
   through the relay operator. Transfer `edge.json` through the edge's private
   administration channel and restrict it to the edge service user with mode
   `0600`. Keep `home.json` on the home node. Use a different Link pair for
   every home node and keep the files in each operator's protected backup.
4. **Start the two adapters.** Run these under your service manager as
   dedicated users with read access to their own pair files. Grant the edge
   `CAP_NET_BIND_SERVICE` where the operating system requires it for 443.

   ```sh
   # On the edge, with its private copy of edge.json
   room-link/target/release/forgesworn-room-link edge \
     --pair /path/to/edge.json --listen "$EDGE_IP:443"

   # On the home node
   room-link/target/release/forgesworn-room-link home --pair state/room-link/home.json
   ```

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
  --proxy-socket /run/forgesworn-rooms-edge/rooms.sock
```

The owning service needs write access to the socket directory. Use a private
directory such as mode `0750` and a group restricted to the edge adapter and
its trusted proxy. The adapter creates the socket with mode `0660`.
With systemd, assign that group and use
`RuntimeDirectory=forgesworn-rooms-edge` and `RuntimeDirectoryMode=0750`.
This also clears the socket if the adapter is killed.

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
                    upstream unix//run/forgesworn-rooms-edge/rooms.sock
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
certificate verification and refusal of private routes. Use the local
operator dashboard for room counts and resource use. Its direct-gateway probes
assume a public listener on the node. The off-network command above checks
the Link route. To exercise the full path, run `./bin/forgesworn-node pair`
on the home node, pair the keeper in KithMoot and admit a fresh browser into a
disposable room. Exchange messages, audio, video and a screen share each way.
With UDP blocked, check that both clients selected TURN/TLS on TCP 443.
Stop the home adapter while using the disposable room, confirm new
connections fail, then start it and check that the same node is reachable
again.

This profile carries TCP and WebRTC media between allocations on that home
node's Spry. See the [local group results and field checks](room-capacity.md)
for the tested call sizes and limits.

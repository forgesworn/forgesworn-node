# Test Fray gameplay on a ForgeSworn Node

The Node's `/fray/relay` WebSocket carries public room listings and join
negotiation. After joining, the player and the game host exchange gameplay
over authenticated, encrypted QUIC on UDP. The game host can run on a
different machine from the Node. Use the [public discovery specification] to
add the shared room browser to a game.

## Check discovery and gameplay from the player's network

Enable the [Fray relay] on the Node and configure both game builds to use it.
Give the game host a reachable UDP port. Allow that port through the host
and provider firewalls for every address family you intend to support. The
port is chosen by the game host. The Node's TCP 443 listener serves the relay.

From a machine with public network access, check the relay's WebSocket upgrade
with the Node CLI. Replace the hostname and documentation addresses with the
Node's actual values. The hostname is used for certificate verification.

```sh
./bin/forgesworn-node verify --fray-relay --public-host node.example.org --public-ip 192.0.2.20
./bin/forgesworn-node verify --fray-relay --public-host node.example.org --public-ipv6 2001:db8::20
```

Run the first command for an IPv4 Node and both commands for a dual-stack Node.
On a relay you have permission to test, use the
[two-client delivery check](verification.md#fray-discovery-and-signalling)
to exercise a public listing and encrypted join negotiation before a match.
For [configured fallbacks](../README.md#optional-fray-fallback-relays),
repeat the check during a planned local relay outage on a test node.

Then join a room from the player's usual machine and network. For a transport
smoke test, [start a Fray Starter room] and use the same Fray revision on
both ends. Use a revision that includes [JSON match reporting]. Run the join
from the Fray checkout on the player machine.

```sh
cargo run --locked -p fray-starter --bin fray-starter -- join \
  --name "Field test" --public-relay wss://node.example.org/fray/relay \
  --find-seconds 30 --seconds 30 --report-json > match.json
```

Expect `Found public room` and changing game state on stderr. Confirm the
intended host saw the player join and leave. Keep `match.json` for each
attempt, including failures. A completed report has `status` set to
`completed` and a positive `states_received` count. It includes discovery
and join timings, sampled QUIC RTT, state gaps and link counters. Use
`status`, `last_join_stage` and the [discovery troubleshooting steps] to
locate a failure.

Record the Fray revision, the host and client network types, and the host
region alongside each report. Run on the player's normal connection first.
Label any VPN, tunnel or local fixture runs with the actual route.

| Field test | Evidence to record |
| --- | --- |
| Native public IPv6 | Put the host and player on separate networks with native IPv6. Require a completed match and `link.gameplay_path` equal to `ipv6_udp`. Record the relay's WebSocket address family separately. |
| Carrier-grade NAT | Join a reachable IPv4 host from a confirmed carrier-grade NAT connection with the VPN off. Record the carrier's confirmation or verify that the carrier-facing IPv4 address is in the [shared IPv4 range] `100.64.0.0/10`. For a tether, confirm the phone is using mobile data. Require a completed match and `link.gameplay_path` equal to `ipv4_udp`. |

For example, this checks the completed IPv6 gameplay report.

```sh
jq -e '.status == "completed" and .link.gameplay_path == "ipv6_udp" and .states_received > 0' match.json
```

## Measure a full match

Run the actual game at the intended player count, tick rate and update load.
Record the build, game host region, gameplay address family, network type and
match length. Compare two regions from the same player's connection with the
same build and workload. Keep those results with the match timings.

| Measure | What to look for |
| --- | --- |
| Discovery and join | Time from opening the room browser to a listing, then time from selecting a room to receiving gameplay. Record failures by stage and include failed attempts in the success rate. |
| QUIC RTT, jitter and packet loss | Sample through the match. Include the p50, p95 and p99 RTT. Use game update sequence numbers to measure gaps in each direction. |
| Snapshot age | Sample at a fixed cadence and record p95 and p99. This includes time waiting for the next update or the client's next poll. Use a shared clock for one-way measurements. On separate machines without synchronised clocks, measure echo RTT and intervals between arrivals. |
| Host tick and client frame timing | Compare host step time, time the host starts after its tick deadline, and client frame times. At 60 Hz the host has about 16.7 ms per tick. |
| Queue depth and delivery | Record the peak lossy queue, dropped or superseded updates, and the share that arrived. A short queue helps time-sensitive state stay fresh when bandwidth falls. |
| Reconnect | Interrupt gameplay briefly and long enough to lose the connection. Time from restoring the path to receiving fresh state. Check that the player regained the same seat and that the game state agrees with the host. Treat an address change as a separate test. |

Set the latency target for the game and check that it holds across full
matches. If a run has slow snapshots with a healthy network RTT, check the
game's tick and polling schedules. A headless host can use `EventWaiter`
to wake when data arrives. On the desktop, check that the client maintains
its target frame rate while drawing and processing updates.

## Reproduce timing and queue bottlenecks in the lab

Run these commands from the same Fray checkout. The first pair simulates a
32 ms network round trip and compares a fixed poll sleep with waking on
arrival. Compare `down.delay_us.p99` and `up.delay_us.p99`. The two loop modes
sample snapshot age at different times, so use the delivery delays when
comparing them.

```sh
cargo run --release --locked -p fray-netlab -- run --clients 1 --profile clean --delay-ms 16 --seconds 8 --sleep-ms 16
cargo run --release --locked -p fray-netlab -- run --clients 1 --profile clean --delay-ms 16 --seconds 8 --wait-ms 16
```

The next pair pushes 60 updates per second over a simulated 256 kbit/s
downlink. Compare the delivery delay, `down.delivered_share`, and the peak
queue reported for the host. A smaller lossy queue can deliver fresher state
by discarding stale updates. Reduce snapshot size or update rate when the
game needs a higher delivery rate on the same link.

```sh
cargo run --release --locked -p fray-netlab -- run --clients 1 --profile capped --seconds 12
cargo run --release --locked -p fray-netlab -- run --clients 1 --profile capped --seconds 12 --lossy-queue-bytes 3072
```

The [Fray netlab guide] explains the workload, profiles and result fields.
For a game that can replace older snapshots with newer ones, size the lossy
queue to the game's own payloads using the [Fray low-latency settings]. Retest
in a full match on the networks you intend to support.

[Fray relay]: ../README.md#fray-game-discovery
[public discovery specification]: https://github.com/forgesworn/fray/blob/main/docs/public-discovery.md
[start a Fray Starter room]: https://github.com/forgesworn/fray/blob/main/docs/public-discovery.md#try-discovery-on-a-forgesworn-node
[JSON match reporting]: https://github.com/forgesworn/fray/blob/main/docs/public-discovery.md#record-a-field-test
[shared IPv4 range]: https://www.rfc-editor.org/rfc/rfc6598.html
[discovery troubleshooting steps]: https://github.com/forgesworn/fray/blob/main/docs/public-discovery.md#conformance
[Fray netlab guide]: https://github.com/forgesworn/fray/blob/main/crates/fray-netlab/README.md
[Fray low-latency settings]: https://github.com/forgesworn/fray/blob/main/docs/getting-started.md#low-latency

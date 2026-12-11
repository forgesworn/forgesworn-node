# Verify a node and its identity

Run `./bin/forgesworn-node verify` on the configured installation for the
saved profile. For an external result, run the checks on a separate network.
Supply `--public-host` and select the target profile. A different hostname
does not inherit the local installation's Link, Fray, managed-room or
certificate settings. Standalone verification checks the private owner page
only when running against the configured host without an address override.

For the optional [Git service](git-hosting.md#what-the-checks-cover), run
`./bin/forgesworn-node verify --git` separately. This checks the Git endpoint
without signing in. It cannot confirm that a member can push or clone.

## Managed room recovery

Before migration, record the 64-character hexadecimal `serviceKey` from
the established node. Confirm it against the keeper's existing record and
keep it with the recovery instructions. The service key is public and
distinct from the owner key. An unpinned check prints the observed value
and verifies its format. It cannot establish continuity on its own.

For a direct managed room host, substitute the intended hostname, saved
public key and replacement IPv4.

```sh
./bin/forgesworn-node verify --managed --public-host "$ROOM_HOST" \
    --public-ip "$NEW_IPV4" --expected-service-key "$SAVED_SERVICE_KEY"
```

This uses the original hostname for HTTPS and its TURN name for TURN/TLS.
After the DNS change, repeat without `--public-ip`. For a Link route, use
`--link-home` in place of `--managed` and test from outside the home node.
The home node routes the edge's IPv4 to loopback.

The check fails if the key is absent, malformed or different from the
saved value. A configured dual-stack check compares both HTTPS responses
against the same key. The private Link dashboard checks the room and TURN
IPv4 answers locally. It checks the room name's AAAA answer separately
when `PUBLIC_IPV6` is set. TURN remains IPv4-only. Test the public IPv6
frontend independently with `--public-ipv6 ADDRESS`, which checks HTTPS
and WebSockets only. Finish by opening a saved room, checking history and
placing a call between two networks.

## Fray discovery and signalling

`verify --fray-relay --public-host "$NODE_HOST"` checks TLS and the
WebSocket handshake. The CLI also validates the WebSocket handshake for
managed Wok. For an optional delivery test, use a checkout with Node 24
and a relay you operate or have permission to test.

```sh
npm ci --prefix acceptance --ignore-scripts --no-audit --no-fund
./bin/forgesworn-node verify --fray-relay --fray-roundtrip --public-host "$NODE_HOST"
```

This publishes a short-lived public test listing, encrypted offer and
answer under disposable keys. It checks delivery between two WebSockets
through the named gateway. The gateway can observe your address, timing,
public test keys and event metadata. If its local relay is unavailable,
the gateway may send events to its configured fallback relay. Either
operator may log or retain what it receives. The test sends no
player addresses or real room data. Use `--public-ip` or `--public-ipv6`
to test a specific address and `--ca-file` for a private test CA. A
[gameplay test](fray-playtest.md) remains necessary for UDP, latency and loss.

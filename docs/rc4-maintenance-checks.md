# RC4 maintenance checks

These checks ran on 29 November 2026 in disposable Linux containers on Docker
Desktop. The managed-node fixture used the ARM64 KithMoot Node RC1 bundle
(manifest `2a5b6d8e…`), a pinned Wildbloom image and a disposable TLS issuer.

| Operation | Observed result |
| --- | --- |
| Dedicated certificate renewal, identical lineage | The Spry and Nginx container start timestamps stayed the same. An authenticated TURN/TLS allocation exchanged datagrams in both directions before and after the command. |
| Changed lineage, failed Compose restart, then retry | The first command returned the injected exit code 42 and retained the pending marker. Existing traffic continued. Retrying with the same installed bytes restarted the services and cleared the marker. The replacement leaf was served on direct TURNS, HTTPS/443 and TURN/TLS/443. A new authenticated allocation exchanged datagrams in both directions. |
| Cold managed restore | A keeper paired and admitted a device, which obtained TURN credentials. An encrypted chat event was written over WSS and a signed 65,536-byte blob uploaded. After creating the encrypted backup, the fixture removed the managed and Wildbloom volumes and moved aside host state. Restore regained healthy services, the same TLS leaf, node identity, room and signed device grant. The existing device obtained fresh TURN credentials and fetched and decrypted the original event. The downloaded blob matched byte for byte. |
| Failed or interrupted restore | Disposable Docker tests covered rejection of a wrong passphrase, failure to create the offline snapshot, an unhealthy candidate and a killed restore process. Recovery preserved the original volume contents, numeric ownership and modes, including dotfiles. The separate certificate webroot survived. |

Run the operator tests with `FORGESWORN_TEST_DOCKER=1 python3 -B -m unittest discover -s tests`
on a machine with Docker Compose, Python, OpenSSL and Node 24. The tests create
their own fixture projects. No live ACME order or production node was used for
these measurements.

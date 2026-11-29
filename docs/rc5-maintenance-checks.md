# RC5 Link home TLS maintenance checks

On 29 November 2026, disposable Linux containers on Docker Desktop ran Nginx
1.29.3 (the pinned `trixie` image) with the Link home templates and standalone
Spry TURN 0.4.2. A local client sent the same PROXY v1 header as the home
adapter to exercise the gateway's loopback SNI routing. The fixture used a
disposable private CA and published no ports. A second fixture ran the
ARM64 KithMoot Node RC1 managed image (manifest `2a5b6d8e…`) and pinned
Wildbloom 0.3.5 with the production Compose overlays in a private network
namespace.

| Operation | Observed result |
| --- | --- |
| Install the same chain and key | Spry and Nginx kept their original container start times. The same authenticated TURN/TLS allocation refreshed and relayed datagrams in both directions before and after the command. |
| Install a replacement chain and key | Spry and Nginx restarted and the old TURN/TLS connection closed. The replacement leaf was served on HTTPS and TURN/TLS through the Link gateway, and on direct TURN/TLS. An HTTPS request and STUN Binding responses verified the routes. Both container mounts matched the supplied replacement chain. The fixture's network container kept its original start time. |
| Repeat on the managed RC1 node | Reinstalling the RSA pair kept Spry and Nginx running. An ECDSA P-256 replacement leaf appeared on HTTPS and TURN/TLS through the Link gateway, and on direct TURN/TLS. The room info endpoint returned the same successful response body, and STUN Binding worked before and after rotation. Wildbloom and the network container kept their original start times. |
| Validate before installation and retry an interruption | Operator tests covered a missing intermediate, an untrusted or expired certificate, a wrong hostname or key, and incomplete file publication. A retry following a failed gateway restart restarted only the gateway. The installer rejected an ECDSA P-521 leaf before changing any files after the real Spry fixture demonstrated it could not load that key. |

Run the operator tests with `python3 -B -m unittest discover -s tests`. The
network fixture exercised certificate publication and the local Link gateway.
The separate call trial covers the paired adapters and clients. [RC5 call trial](rc5-call-trial.md)

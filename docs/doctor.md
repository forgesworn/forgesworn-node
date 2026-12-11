# Check the local installation

Run these commands from the node's installation directory as the operator
who manages the Compose project.

```sh
./bin/forgesworn-node doctor
./bin/forgesworn-node doctor --json
```

The command reads local settings, Docker state and live aggregate status.
It makes no public probes, writes no history and leaves services running.
It uses the same Compose profile and local overrides as `up`. A dashboard
session or owner signer is unnecessary.

Each check reports `ok`, `warning`, `failed` or `unknown`. The command exits
with code 1 when a check fails or cannot be completed. Warnings alone leave
the exit code at 0. The JSON object includes a boolean `ok` and a `checks`
list with `name`, `status`, `detail` and an `action` for each problem.
The report omits raw service replies, environment values and certificate keys.

| Check | What to do with the result |
| --- | --- |
| Maintenance | Allow a running operation to finish. For an interrupted one, follow the recovery command shown before restarting services. |
| Configuration and containers | Compare the rendered Compose profile with the running images and environment. Review local overrides and the mounted project before reconciling changes. A managed node also compares its saved configuration with the effective settings. |
| Optional Git service | Check container health, the private profile, the configured loopback address and free space on the Git data mount. Run [`verify --git`](git-hosting.md#what-the-checks-cover) separately for the endpoint. |
| Image defaults | Review `upgrade` for older recognised pins. A standalone Wok build that predates the required health probe prevents a healthy startup. Operator-supplied images still need a compatibility test. |
| HTTPS and TURN certificates | Check the installed leaf dates, DNS subject alternative names and matching keys locally. A certificate with less than seven days left raises a warning. Public trust and the certificate actually served require `verify`. |
| Storage | Read available space on the installation filesystem and inside the Spry and Wildbloom data mounts. Check the saved minimum free space on managed nodes. Ensure the backup destination separately has space for the planned archive. |
| Spry | Check readiness, allocation capacity and current usage when available. Standalone nodes without live allocation counts show the configured limit. On Link home, compare ranges under 128 ports with the tested two-room configuration. Use [capacity](link-home.md#resize-the-spry-relay-range) to preview changes. |
| Link home | Check the home adapter's live status socket and stream capacity. Set `ROOM_LINK_STATUS_SOCKET` for a custom path or [`ROOM_LINK_STATUS_CONTAINER`](monitor.md) for a containerised adapter. A disconnected edge or unavailable counter requires investigation. |

Follow up with the appropriate [public checks](verification.md) and a
call from another network. Local readiness alone cannot confirm a working
public route or media delivery.

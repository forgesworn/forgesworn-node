# Local call health

Run a sample as the installation owner. The command reads Spry's local
status inside the selected Compose service. Link home also reads the home
adapter socket at `/run/forgesworn-room-link-home/status.sock`. Set
`ROOM_LINK_STATUS_SOCKET` to use another local path.

If the home adapter runs as the main process of a Docker container, export
`ROOM_LINK_STATUS_CONTAINER` with its container name when running `monitor`,
`doctor` or `admin`. The CLI then runs `forgesworn-room-link status` inside
that container. Keep the binary on its PATH and the status socket in a private
directory inside the container. Use the in-container path for
`ROOM_LINK_STATUS_SOCKET`. This requires Docker access and no published port.
The container start time distinguishes counter resets across restarts.

```sh
./bin/forgesworn-node monitor
./bin/forgesworn-node monitor --history
./bin/forgesworn-node monitor --history --json
```

The first command records one sample and prints the latest observation
and a summary. Add `--json` for machine-readable output. A failed probe
records a gap and exits non-zero. An unready relay or a disconnected
Link peer also returns non-zero. The history command reads previous
observations without contacting the services.

| Measurement | How to interpret it |
|---|---|
| Peak allocations | Highest sampled count of active TURN allocations. Managed rooms also report the stored allocation capacity. |
| Bytes per second | Change in Spry's forwarded payload bytes divided by elapsed seconds. This is an interval average across calls. |
| Observed disconnects | Transitions from a connected home adapter to a disconnected one between comparable samples. |
| Observed refusals | Increases in the home adapter's stream capacity refusal counter. Inspect the edge separately for its own refusals. |
| Gaps | Missing observations, non-advancing clocks, intervals longer than 90 seconds, restarts and counter resets. Affected rates and transitions remain unknown. |

The standalone Spry profile supplies readiness only. Unavailable counters
are left blank in JSON as `null` or omitted where the service does not apply.
Short peaks and disconnects can fall between samples. Use an admitted
call to assess actual audio and video quality.

## Optional minute timer

On systemd, tailor the supplied service's `User=` to the installation owner
and `ExecStart=` to the installation directory. That user needs access to
Docker and, for Link home, the home status socket. The timer is opt-in.
Run a manual sample successfully first.

```sh
sudo install -m 0644 certbot/forgesworn-node-monitor.service certbot/forgesworn-node-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now forgesworn-node-monitor.timer
```

The timer records quietly. Use `journalctl -u forgesworn-node-monitor.service`
for errors. Disable with `sudo systemctl disable --now forgesworn-node-monitor.timer`.

## Retention

Each write limits `backup/.monitor/history.json` to 1,440 observations
from the previous 24 hours. The file has mode 0600 and is outside the
node's backup archives. Samples include timestamps, service start markers
and aggregate counters. No participant, room, address, event or key is
saved. The monitor sends nothing off the machine. The file remains on
disk when sampling stops. Delete it after stopping the timer if you no
longer need the history.

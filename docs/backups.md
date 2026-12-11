# Encrypted backups and recovery rehearsals

## Take a backup

Run the command from the installation you want to back up. Choose a quiet
period because stopping writers disconnects calls and client sessions.

```sh
./bin/forgesworn-node backup
```

The command prompts for a passphrase, prepares the pinned Debian helper and
records the running containers before stopping the project. It copies the
host state and selected data volumes into a private snapshot. It starts
only the previously running containers, in dependency order, before
encrypting and authenticating the snapshot. A stopped project stays stopped.
Check service health with `./bin/forgesworn-node status` afterwards.

Allow space for the uncompressed snapshot **and** encrypted output. The
`backup/` directory accumulates archives until you move or remove them.
Keep each `.tar.enc` and its matching `.tar.enc.meta` together off the node.
Store a copy of the passphrase separately. Also keep the corresponding
private `.env` and, for managed rooms, the verified bundle.

With [Git hosting](git-hosting.md) enabled, the snapshot also includes the
`git-state` volume. Keep the matching local Git image separately. Use the
same Git profile for rehearsal and restore, even when restoring to a new host.

## Rehearse extraction without downtime

Run the following from a checkout configured for the same profile. Pass a
specific archive to check an off-host copy, or omit the path for the most
recently modified local archive.

```sh
./bin/forgesworn-node backup-check
./bin/forgesworn-node backup-check /path/to/forgesworn-node-YYYYMMDDTHHMMSSZ.tar.enc
```

This runs restore's authentication, decryption, archive checks and isolated
extraction. It checks the expected profile, required files and link targets
in a disposable Docker volume, then removes the staging data. It never
mounts live volumes in the extraction helper or stops or starts services,
even with `FORGESWORN_RESTORE_YES=1`. Allow room for the decrypted archive
in `backup/` and extracted data in Docker. The check returns a nonzero exit
code on failure.

This rehearsal stops before starting a replacement node. Test service
startup, existing room access and storage clients separately using the
[restore procedure](../README.md#back-up-and-restore).

Backup, rehearsal and restore share the installation lock and recovery
journal. If one is interrupted, wait for the original command to exit.
Keep the same Compose project, containers, volumes, profile and
`backup/.restore/` directory in place. Run
`./bin/forgesworn-node restore --recover` before retrying. During a backup
this resumes the saved container selection if necessary and discards the
unfinished snapshot. A failed backup should be taken again.

## Schedule a daily backup with systemd

The optional timer runs at 03:00 local time. It skips missed runs so a
reboot does not trigger an unscheduled interruption. Choose a maintenance
window away from calls and certificate renewal. No timer is enabled by
setup.

1. Run a manual backup and rehearsal first. Check free space and arrange
   off-host copying, retention and failure monitoring.
2. Set `User=` in the installed service to the account that operates this
   installation and can use Docker. The supplied service assumes the
   account `forgesworn-node` and the path `/opt/forgesworn-node`. Adjust the
   executable path if needed.
3. Provision a private, newline-terminated file containing one nonempty
   passphrase at `/etc/forgesworn-node/backup-passphrase`. Use mode 0600
   and the operator account as owner. Keep it outside the installation and
   archives. The service provides this file on standard input. Keep a
   separate recovery copy away from the node.

Install the units and adjust the user, path or time in the installed copies.

```sh
sudo install -m 0644 certbot/forgesworn-node-backup.service certbot/forgesworn-node-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

Run the service once during your maintenance window. Rehearse the resulting
archive with your separately retained passphrase before enabling the timer.

```sh
sudo systemctl start forgesworn-node-backup.service
sudo journalctl -u forgesworn-node-backup.service -n 30
./bin/forgesworn-node backup-check
sudo systemctl enable --now forgesworn-node-backup.timer
systemctl list-timers forgesworn-node-backup.timer
```

Use `sudo systemctl disable --now forgesworn-node-backup.timer` to stop
future runs. A conflicting maintenance operation causes a backup to fail.
Inspect the service journal, resolve the conflict and retry in a quiet
period.

"""Offline restore transaction for the node's host state and profile volumes."""

from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import posixpath
import shlex
import signal
import subprocess
import sys
import tarfile
import uuid

from operation_lock import OperationConflict, node_operation


IMAGE = "debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2"
MANAGED_CONFIGURATION = "spry/managed/node.json"


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def validate_archive(path, managed, git=False):
    roots = {"state", "spry", "wildbloom"} if managed else {"state", "spry", "wildbloom", "wok"}
    if git:
        roots.add("git")
    with tarfile.open(path, "r:") as archive:
        for entry in archive:
            name = entry.name
            root = name.split("/", 1)[0]
            if (root not in roots or ".." in name.split("/") or
                    not (entry.isdir() or entry.isreg() or entry.issym() or entry.islnk())):
                raise ValueError("Unexpected backup entry or archive profile")
            if entry.issym() or entry.islnk():
                base = posixpath.dirname(name) if entry.issym() else ""
                target = posixpath.normpath(posixpath.join(base, entry.linkname))
                if target.split("/", 1)[0] != root:
                    raise ValueError("Backup link points outside its state directory")
            # A blob store can hold millions of members. Only the current
            # header is needed during this sequential check.
            archive.members.clear()


class Restore:
    def __init__(self, root, managed, compose, lock):
        self.root = root
        self.managed = managed
        self.git = False
        self.compose = compose
        self.lock = lock
        self.work = root / "backup" / ".restore"
        self.journal = self.work / "transaction.json"
        self.record = {}

    def run(self, *args, capture=False, data=None):
        # A surviving Compose or helper client keeps the lock across a killed
        # controller. Recovery can then quiesce a detached Docker helper.
        return subprocess.run(args, cwd=self.root, check=True, text=True,
                              stdout=subprocess.PIPE if capture else None, input=data,
                              pass_fds=(self.lock,)).stdout

    def save(self, phase):
        updated = dict(self.record, phase=phase)
        tmp = self.work / "transaction.tmp"
        with tmp.open("w") as output:
            json.dump(updated, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, self.journal)
        self.record = updated
        sync_dir(self.work)

    def helper(self, mounts, script, *args, capture=False, data=None):
        stdin = ["-i"] if data is not None else []
        return self.run("docker", "run", "--rm", "--network", "none", "--read-only", *stdin,
                        "--name", self.record["id"], *mounts, IMAGE, "sh", "-ec", script, "sh", *args,
                        capture=capture, data=data)

    def require_idle_certificates(self, project):
        # A one-off Certbot container can outlive a killed Compose client.
        active = self.run("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                          "--filter", "label=com.docker.compose.service=certbot", capture=True)
        if active.strip():
            raise ValueError("A Certbot container is still running for this project. Wait for it to exit and retry.")

    def volumes(self):
        return set(self.run("docker", "volume", "ls", "-q", capture=True).splitlines())

    def layout(self):
        config = json.loads(self.run(*self.compose, "config", "--format", "json", capture=True))
        entries = ["spry", "wildbloom"] if self.managed else ["spry", "wildbloom", "wok"]
        # The git overlay adds one named volume. An archive carries it only
        # when the saved profile selects the overlay, so profiles cannot mix.
        self.git = "git-state" in config.get("volumes", {})
        if self.git:
            entries.append("git")
        return config, {entry: config["volumes"][entry + "-state"]["name"] for entry in entries}

    def mounts(self, entries, readonly=False):
        result = []
        for entry in entries:
            source = self.root / "state" if entry == "state" else self.record["volumes"][entry]
            result.extend(["-v", f"{source}:/live/{entry}" + (":ro" if readonly else "")])
        return result

    @property
    def stage(self):
        return self.record["id"] + "-stage"

    def stop_helper(self):
        running = self.run("docker", "ps", "-aq", "--filter", f"name=^/{self.record['id']}$", capture=True)
        if running.strip():
            self.run("docker", "rm", "-f", running.strip())

    def discard_stage(self):
        if self.stage in self.volumes():
            self.run("docker", "volume", "rm", self.stage)

    def clean(self):
        self.discard_stage()
        # Remove the journal last. A crash during cleanup resumes this phase.
        for name in ("bundle.tar", "original.tar", "transaction.tmp"):
            (self.work / name).unlink(missing_ok=True)
        self.journal.unlink(missing_ok=True)
        self.work.rmdir()
        sync_dir(self.work.parent)

    def resume_services(self):
        stopped = sorted(set(self.record["services"]) - set(self.record["running"]))
        if stopped:
            self.run(*self.compose, "up", "--no-deps", "--no-start", *stopped)
        if self.record["running"]:
            self.run(*self.compose, "up", "-d", "--no-deps", "--wait", *self.record["running"])

    def rollback(self):
        self.stop_helper()
        phase = self.record["phase"]
        if phase in ("stopping", "replacing"):
            config, volumes = self.layout()
            if config["name"] != self.record["project"] or volumes != self.record["volumes"]:
                raise ValueError("Restore the original Compose project and profile before recovery")
        if phase == "replacing":
            self.run(*self.compose, "down")
            self.discard_stage()  # free the candidate's space before restoring
            old = self.record["original"]
            if old:
                self.helper(["-v", f"{self.work}:/backup:ro", *self.mounts(old)],
                            'for entry do find "/live/$entry" -mindepth 1 -maxdepth 1 '
                            '-exec rm -rf -- {} +; done; tar --numeric-owner -C /live -xpf /backup/original.tar; sync', *old)
            for entry, volume in self.record["volumes"].items():
                if entry not in old and volume in self.volumes():
                    self.run("docker", "volume", "rm", volume)
            if "state" not in old and (self.root / "state").exists():
                self.helper(self.mounts(["state"]),
                            "find /live/state -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +")
                (self.root / "state").rmdir()
        if phase in ("stopping", "replacing"):
            self.resume_services()
            self.save("rolled-back")
        self.clean()

    def recover(self):
        if not self.work.exists():
            print("No interrupted restore to recover.")
            return
        if not self.journal.exists():
            # No helper can start before the initial journal is durable.
            (self.work / "transaction.tmp").unlink(missing_ok=True)
            self.work.rmdir()
            return
        self.record = json.loads(self.journal.read_text())
        self.require_idle_certificates(self.record["project"])
        previous = self.record["phase"]
        self.rollback()
        if previous == "accepted":
            print("Removed completed restore staging. The healthy replacement remains active.")
        else:
            print("Recovery complete. Original state and service selection retained.")

    def restore(self, source, rebind_relay_ip=False):
        backups = self.root / "backup"
        if not source:
            candidates = list(backups.glob("forgesworn-node-*.tar.enc"))
            if not candidates:
                raise ValueError("No backup archive found")
            source = max(candidates, key=lambda path: path.stat().st_mtime)
        config, volumes = self.layout()
        project = config["name"]
        self.require_idle_certificates(project)
        self.work.mkdir(mode=0o700)
        sync_dir(backups)
        self.record = {"id": "forgesworn-restore-" + uuid.uuid4().hex,
                       "project": project, "volumes": volumes}
        self.save("preparing")
        try:
            archive = self.work / "bundle.tar"
            self.run("sh", "-ec", 'ROOT=$1; . "$ROOT/bin/backup.sh"; backup_password; backup_verify "$2" "$3"',
                     "sh", self.root, source, archive)
            validate_archive(archive, self.managed, self.git)
            self.stage_archive(archive)
            archive.unlink()
            if rebind_relay_ip:
                environment = config["services"]["spry"]["environment"]
                self.rebind_staged_relay_ip(environment)
                self.require_matching_running_relay(environment)
            if os.getenv("FORGESWORN_RESTORE_YES") != "1":
                if input(f"Restore {source} and replace current state? [y/N] ").lower() != "y":
                    raise ValueError("Restore cancelled")
            existing = self.volumes()
            old = [entry for entry, name in volumes.items() if name in existing]
            if (self.root / "state").is_dir():
                old.append("state")
            self.record.update(original=old, services=self.services("--all"),
                               running=self.services("--status", "running"))
            self.save("stopping")
            self.run(*self.compose, "stop")
            if old:
                # Keep the private file owned by the host operator on native Linux.
                (self.work / "original.tar").touch(mode=0o600)
                self.helper(["-v", f"{self.work}:/backup", *self.mounts(old, readonly=True)],
                            'tar -C /live -cpf /backup/original.tar "$@"; '
                            'tar -C /live -df /backup/original.tar; sync -f /backup/original.tar', *old)
            self.save("replacing")
            self.run(*self.compose, "down")
            (self.root / "state").mkdir(mode=0o700, exist_ok=True)
            for entry, name in volumes.items():
                if entry not in old:
                    self.run("docker", "volume", "create", "--label", f"com.docker.compose.project={project}",
                             "--label", f"com.docker.compose.volume={entry}-state", name)
            entries = ["state", *volumes]
            self.helper(["-v", f"{self.stage}:/stage:ro", *self.mounts(entries)],
                        'for entry do find "/live/$entry" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; '
                        'cp -a "/stage/$entry/." "/live/$entry/"; done; sync', *entries)
            self.run(*self.compose, "up", "-d", "--wait")
            self.save("accepted")
        except BaseException:
            print("Restore interrupted or failed. Recovering original state.", file=sys.stderr)
            self.rollback()
            raise
        self.clean()
        print("Restore completed and services are healthy. Run verify and your room/storage checks.")

    def stage_archive(self, archive):
        required = [f"state/tls/{prefix}{name}.pem" for prefix in ("", "turn-")
                    for name in ("fullchain", "privkey")]
        required += [MANAGED_CONFIGURATION] if self.managed else ["state/wokd.toml", "state/spry-turn-secret"]
        # Extract with just the empty staging volume writable. Verify resolved
        # links in the extracted tree, including chains of relative links.
        self.helper(["-v", f"{archive}:/archive:ro", "-v", f"{self.stage}:/stage"],
                    '''tar --numeric-owner -C /stage -xpf /archive
                    cd /stage
                    for root in state spry wildbloom; do test -d "$root"; done
                    if [ "$1" = default ]; then
                        test -d wok && test ! -s spry/managed/node.json || exit 1
                    fi
                    if [ "$2" = git ]; then test -d git || exit 1; else test ! -e git || exit 1; fi
                    shift 2
                    for path do test -f "$path" && test -s "$path" || exit 1; done
                    find . -type l -exec sh -ec 'for link do
                        path=${link#./}
                        top=${path%%/*}
                        target=$(realpath -m -- "$link")
                        case "$target" in "/stage/$top"|"/stage/$top/"*) ;; *) exit 1 ;; esac
                    done' sh {} +''', "managed" if self.managed else "default", "git" if self.git else "nogit", *required)

    def rebind_staged_relay_ip(self, environment):
        # Stage the change before stopping the current services. The original
        # archive, rollback snapshot and normal managed startup check stay intact.
        address = IPv4Address(environment.get("PUBLIC_IP", ""))
        if not address.is_global or address.is_multicast:
            raise ValueError("Relay IP rebinding requires a globally reachable PUBLIC_IP")
        path = "/stage/" + MANAGED_CONFIGURATION
        contents = self.helper(["-v", f"{self.stage}:/stage:ro"], '''
            test ! -L /stage/spry && test ! -L /stage/spry/managed && test ! -L "$1" || exit 1
            test -f "$1" && test "$(stat -c %s "$1")" -le 65536 || exit 1
            cat "$1"''', path, capture=True)
        saved = json.loads(contents)
        if (not isinstance(saved, dict) or saved.get("v") != 1 or saved.get("hosting") != "rented"
                or "publicIp" in saved or not isinstance(saved.get("relayIp"), str)):
            raise ValueError("Relay IP rebinding requires a standalone managed-room backup")
        if not saved.get("host") or saved["host"] != environment.get("PUBLIC_HOST"):
            raise ValueError("Relay IP rebinding requires the backup's PUBLIC_HOST on the destination")
        if saved["relayIp"] == str(address):
            return
        saved["relayIp"] = str(address)
        self.helper(["-v", f"{self.stage}:/stage"], '''
            tmp=$(mktemp "$1.XXXXXX")
            trap 'rm -f "$tmp"' EXIT
            cat > "$tmp"
            chown --reference="$1" "$tmp"
            chmod --reference="$1" "$tmp"
            mv -T "$tmp" "$1"''', path, data=json.dumps(saved, indent=2) + "\n")

    def require_matching_running_relay(self, environment):
        # Rollback recreates the previous services using the destination Compose
        # configuration. A live node using an earlier IP could not restart.
        running = self.run(*self.compose, "ps", "-q", "--status", "running", "spry", capture=True).split()
        for container in running:
            configured = json.loads(self.run("docker", "inspect", "--format", "{{json .Config.Env}}",
                                             container, capture=True))
            if any(f"{key}={environment[key]}" not in configured for key in ("PUBLIC_HOST", "PUBLIC_IP")):
                raise ValueError("The running managed node uses a different PUBLIC_HOST or PUBLIC_IP. "
                                 "Run the restore on the replacement installation.")

    def services(self, *flags):
        return self.run(*self.compose, "ps", *flags, "--services", capture=True).split()


def main():
    root, manifest, command, source, *compose = sys.argv[1:]
    root = Path(root)
    backup = root / "backup"
    recovery = command == "restore" and source == "--recover"
    rebind_relay_ip = command == "restore-rebind-relay-ip"
    if rebind_relay_ip and not manifest:
        raise ValueError("--rebind-relay-ip requires the managed-room profile")
    with node_operation(root, recovery=recovery, allow_incomplete_tls=command != "backup") as lock:
        backup.mkdir(mode=0o700, exist_ok=True)
        operation = Restore(root, bool(manifest), compose, lock)
        if recovery:
            operation.recover()
        elif command == "backup":
            config, volumes = operation.layout()
            operation.require_idle_certificates(config["name"])
            if (root / "state/tls/.restart-pending").exists():
                raise ValueError("Certificate publication or restart is unfinished. Reconcile the installed "
                                 "certificate and key pairs with your issued lineage, then run the profile’s "
                                 "sync-certs or renew command before taking a backup.")
            missing = set(volumes.values()) - operation.volumes()
            if missing:
                raise ValueError("Missing backup source volume(s): " + ", ".join(sorted(missing)))
            if not (root / "state").is_dir():
                raise ValueError("Missing backup source directory: state")
            os.set_inheritable(lock, True)
            os.execlp("sh", "sh", "-ec", 'ROOT=$1; ROOM_MANIFEST=$2; COMPOSE=$3; GIT_ENABLED=$4; '
                          'shift 4; . "$ROOT/bin/backup.sh"; backup_create_locked "$@"',
                          "sh", str(root), manifest, shlex.join(compose), "1" if operation.git else "0",
                          *volumes.values())
        else:
            operation.restore(source, rebind_relay_ip=rebind_relay_ip)


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise InterruptedError(f"Restore interrupted by signal {signum}")

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        main()
    except (OSError, ValueError, OperationConflict, tarfile.TarError, subprocess.CalledProcessError, EOFError) as error:
        print(f"Backup/restore: {error}", file=sys.stderr)
        sys.exit(1)

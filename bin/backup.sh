#!/bin/sh
set -eu

# Sets PASSWORD. With `confirm`, a passphrase typed at a terminal is asked for
# twice, so a typing mistake cannot produce an archive nobody can open.
backup_password() {
    if [ -n "${FORGESWORN_BACKUP_PASSWORD:-}" ]; then
        PASSWORD=$FORGESWORN_BACKUP_PASSWORD
    elif [ -t 0 ]; then
        backup_secret 'Backup passphrase: '
        PASSWORD=$SECRET
        if [ "${1:-}" = confirm ] && [ -n "$PASSWORD" ]; then
            backup_secret 'Repeat the backup passphrase: '
            if [ "$SECRET" != "$PASSWORD" ]; then
                echo 'The passphrases did not match.' >&2
                exit 1
            fi
        fi
    else
        printf 'Backup passphrase: ' >&2
        IFS= read -r PASSWORD
    fi
    if [ -z "$PASSWORD" ]; then
        echo 'A backup passphrase is required.' >&2
        exit 1
    fi
}

# Read one line from the terminal into SECRET without displaying it.
backup_secret() {
    terminal=$(stty -g)
    trap 'stty "$terminal"; exit 1' HUP INT TERM
    stty -echo
    printf '%s' "$1" >&2
    IFS= read -r SECRET || SECRET=
    stty "$terminal"
    trap - HUP INT TERM
    printf '\n' >&2
}

# printf is a shell builtin, so the passphrase reaches the helper without
# appearing in any process's arguments.
backup_encrypt() {
    printf '%s\n' "$PASSWORD" | python3 "$ROOT/bin/backup-crypto.py" encrypt "$1" "$2"
}

backup_verify() {
    printf '%s\n' "$PASSWORD" | python3 "$ROOT/bin/backup-crypto.py" decrypt "$1" "$2"
}

backup_create_locked() {
    umask 077
    backup_password confirm
    spry_volume=$1
    wildbloom_volume=$2
    # Volumes arrive in the order spry, wildbloom, then wok (default profile
    # only), then git when the git overlay is selected (GIT_ENABLED=1).
    wok_volume=
    git_volume=
    if [ -z "$ROOM_MANIFEST" ]; then
        wok_volume=${3:-}
        if [ "${GIT_ENABLED:-0}" = 1 ]; then git_volume=${4:-}; fi
    elif [ "${GIT_ENABLED:-0}" = 1 ]; then
        git_volume=${3:-}
    fi
    mkdir -p "$ROOT/backup"
    work=$(mktemp -d "$ROOT/backup/work.XXXXXX")
    trap '$COMPOSE start; rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    # Pre-create as the host user. Docker can fill it even when the
    # archive contains private files owned by other UIDs inside the volumes.
    : > "$work/bundle.tar"
    $COMPOSE stop
    set -- \
        -v "$ROOT/state:/state:ro" \
        -v "$spry_volume:/spry:ro" \
        -v "$wildbloom_volume:/wildbloom:ro" \
        -v "$work:/backup"
    entries='state spry wildbloom'
    if [ -z "$ROOM_MANIFEST" ]; then
        set -- "$@" -v "$wok_volume:/wok:ro"
        entries="$entries wok"
    fi
    if [ -n "$git_volume" ]; then
        set -- "$@" -v "$git_volume:/git:ro"
        entries="$entries git"
    fi
    docker run --rm "$@" \
        debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2 \
        tar -C / -cf /backup/bundle.tar $entries
    name=$(date -u +%Y%m%dT%H%M%SZ)
    destination="$ROOT/backup/forgesworn-node-$name.tar.enc"
    if [ -e "$destination" ] || [ -e "$destination.meta" ]; then
        destination="$ROOT/backup/forgesworn-node-$name-${work##*.}.tar.enc"
    fi
    backup_encrypt "$work/bundle.tar" "$work/archive.enc"
    # Publish the authenticated pair only once encryption has completed.
    python3 - "$work/archive.enc" "$destination" <<'END_PUBLISH'
import os
from pathlib import Path
import sys
source, destination = map(Path, sys.argv[1:])
directory = os.open(destination.parent, os.O_RDONLY)
try:
    for suffix in (".meta", ""):
        staged = source.with_name(source.name + suffix)
        with staged.open("rb") as stream:
            os.fsync(stream.fileno())
        staged.rename(destination.with_name(destination.name + suffix))
        os.fsync(directory)
finally:
    os.close(directory)
END_PUBLISH
    $COMPOSE start
    trap - EXIT HUP INT TERM
    rm -rf "$work"
    echo "Created backup/${destination##*/} and .meta. Keep the passphrase separately."
}

backup_create() {
    exec python3 "$ROOT/bin/backup-state.py" "$ROOT" "$ROOM_MANIFEST" backup "" $COMPOSE
}

backup_restore() {
    command=restore
    if [ "${1:-}" = --rebind-relay-ip ]; then
        command=restore-rebind-relay-ip
        shift
    fi
    if [ "$#" -gt 1 ] || { [ "$command" != restore ] && [ "${1:-}" = --recover ]; }; then
        echo 'Usage: restore [--rebind-relay-ip] [archive] or restore --recover' >&2
        exit 2
    fi
    exec python3 "$ROOT/bin/backup-state.py" "$ROOT" "$ROOM_MANIFEST" "$command" "${1:-}" $COMPOSE
}

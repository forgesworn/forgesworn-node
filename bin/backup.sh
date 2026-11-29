#!/bin/sh
set -eu

backup_password() {
    if [ -n "${FORGESWORN_BACKUP_PASSWORD:-}" ]; then
        PASSWORD=$FORGESWORN_BACKUP_PASSWORD
    else
        printf 'Backup passphrase: ' >&2
        IFS= read -r PASSWORD
    fi
    if [ -z "$PASSWORD" ]; then
        echo 'A backup passphrase is required.' >&2
        exit 1
    fi
}

backup_salt() {
    openssl rand -hex 8
}

backup_derive() {
    derive_salt=$1
    material=$(printf '%s\n' "$PASSWORD" | openssl enc -aes-256-ctr -pbkdf2 -iter 600000 -salt -S "$derive_salt" -P -pass stdin)
    DERIVED_KEY=$(printf '%s\n' "$material" | sed -n 's/^key=//p')
    DERIVED_IV=$(printf '%s\n' "$material" | sed -n 's/^iv =//p')
    test -n "$DERIVED_KEY" && test -n "$DERIVED_IV"
}

backup_encrypt() {
    input=$1
    output=$2
    salt=$(backup_salt)
    backup_derive "$salt"
    openssl enc -aes-256-ctr -K "$DERIVED_KEY" -iv "$DERIVED_IV" -in "$input" -out "$output"
    mac_salt=$(backup_salt)
    backup_derive "$mac_salt"
    mac=$(openssl dgst -sha256 -hmac "$DERIVED_KEY" -hex "$output")
    mac=${mac##* }
    printf 'version=1\nsalt=%s\nmac_salt=%s\nhmac=%s\n' "$salt" "$mac_salt" "$mac" > "$output.meta"
}

backup_verify() {
    input=$1
    test -f "$input" && test -f "$input.meta"
    salt=$(sed -n 's/^salt=//p' "$input.meta")
    mac_salt=$(sed -n 's/^mac_salt=//p' "$input.meta")
    expected=$(sed -n 's/^hmac=//p' "$input.meta")
    test -n "$salt" && test -n "$mac_salt" && test -n "$expected"
    backup_derive "$mac_salt"
    actual=$(openssl dgst -sha256 -hmac "$DERIVED_KEY" -hex "$input")
    actual=${actual##* }
    if [ "$actual" != "$expected" ]; then
        echo 'Backup authentication failed. No state was changed.' >&2
        exit 1
    fi
    backup_derive "$salt"
    openssl enc -d -aes-256-ctr -K "$DERIVED_KEY" -iv "$DERIVED_IV" -in "$input" -out "$2"
}

backup_create_locked() {
    umask 077
    backup_password
    spry_volume=$1
    wildbloom_volume=$2
    wok_volume=${3:-}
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
    exec python3 "$ROOT/bin/backup-state.py" "$ROOT" "$ROOM_MANIFEST" restore "${1:-}" $COMPOSE
}

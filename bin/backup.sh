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

backup_check() {
    if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "${1#-}" != "$1" ]; }; then
        echo 'Usage: backup-check [archive]' >&2
        exit 2
    fi
    exec python3 "$ROOT/bin/backup-state.py" "$ROOT" "$ROOM_MANIFEST" backup-check "${1:-}" $COMPOSE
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

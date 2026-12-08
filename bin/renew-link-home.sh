#!/bin/sh
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$#" -ne 2 ]; then
    echo "Usage: $0 FULLCHAIN KEY" >&2
    exit 2
fi

status=0
"$ROOT/bin/forgesworn-node" install-tls --if-idle "$@" || status=$?
certificate="$ROOT/state/tls/fullchain.pem"
if [ -s "$certificate" ] && ! openssl x509 -in "$certificate" -noout -checkend 604800 >/dev/null 2>&1; then
    echo "Link home TLS warning: the installed certificate expires within seven days or could not be checked." >&2
fi
exit "$status"

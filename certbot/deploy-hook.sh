#!/bin/sh
set -eu

TLS=${1:-/tls}
test -s "$RENEWED_LINEAGE/fullchain.pem"
test -s "$RENEWED_LINEAGE/privkey.pem"

for name in fullchain.pem privkey.pem turn-fullchain.pem turn-privkey.pem; do
    source="$RENEWED_LINEAGE/${name#turn-}"
    destination="$TLS/$name"
    if ! cmp -s "$source" "$destination"; then
        # Leave the restart pending even if copying this pair is interrupted.
        : > "$TLS/.restart-pending"
        install -m 0644 "$source" "$destination.tmp"
        mv -f "$destination.tmp" "$destination"
    fi
done

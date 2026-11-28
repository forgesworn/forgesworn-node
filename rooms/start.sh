#!/bin/sh
set -eu

release=/opt/kithmoot-node
"$release/runtime/bin/node" /opt/forgesworn-rooms/prepare.mjs
exec "$release/kithmoot-node" run --state /data/managed

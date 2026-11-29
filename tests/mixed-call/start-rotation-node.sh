#!/bin/sh
# Isolate the real Link Home operator command and its two readers. The extra
# Compose overlay is used only at creation; restart targets the running project.
set -eu
lab=${CALL_LAB:?}
id=${CALL_LAB_ID:?}
here=$(CDPATH='' cd -- "$(dirname "$0")" && pwd)
candidate=$(CDPATH='' cd -- "$here/../.." && pwd)
COMPOSE_PROJECT_NAME="$id"
export COMPOSE_PROJECT_NAME
install="$lab/operator"
mkdir -m 700 "$install"
cp -R "$candidate/bin" "$candidate/gateway" "$install/"
cp "$candidate/compose.yaml" "$candidate/compose.rooms.yaml" "$candidate/compose.link-home.yaml" "$install/"
cd "$install"
mkdir -m 700 state state/tls
SSL_CERT_FILE="$lab/cert/ca.crt" ./bin/forgesworn-node install-tls --public-host "$PUBLIC_HOST" "$lab/cert/fullchain.pem" "$lab/cert/room.key"
cat > .env <<ENV
COMPOSE_PROJECT_NAME=$id
ROOM_LINK_HOME=true
ROOM_BUNDLE_SHA256=${ROOM_IMAGE#*:}
PUBLIC_HOST=$PUBLIC_HOST
PUBLIC_IP=$PUBLIC_IP
ADMIN_HOST=admin.call.test
OWNER_KEYS=
CONTROL_RELAYS=
ALLOWED_ORIGINS=https://app.call.test,https://kithmoot.forgesworn.dev
SPRY_RELAY_PORTS=49160:49287
ROOM_MAX_ROOMS=4
ROOM_STORAGE_BYTES=67108864
ROOM_MIN_FREE_BYTES=1048576
ENV
# Preserve room data and the Link client's loopback endpoint while the two
# independent certificate readers restart. All fixture volumes carry its label.
docker run -d --name fsn-call-home-net --label "fsn-call=$id" \
  --net fsn-call-backbone --ip 172.28.52.11 --cap-add NET_ADMIN \
  "fsn-test/mixed-call:$id" sh -ec 'ip addr add "$1/32" dev lo; exec sleep infinity' sh "$PUBLIC_IP"
cat > compose.lab.yaml <<YAML
services:
  spry:
    container_name: fsn-call-home
    labels: {fsn-call: "$id"}
    network_mode: container:fsn-call-home-net
  gateway:
    container_name: fsn-call-gateway
    labels: {fsn-call: "$id"}
    network_mode: container:fsn-call-home-net
volumes:
  spry-state:
    labels: {fsn-call: "$id"}
  wok-state:
    labels: {fsn-call: "$id"}
  wildbloom-state:
    labels: {fsn-call: "$id"}
  certbot-webroot:
    labels: {fsn-call: "$id"}
YAML
docker compose --env-file .env -f compose.yaml -f compose.rooms.yaml -f compose.link-home.yaml -f compose.lab.yaml up -d --no-deps spry gateway
# The front, Android and Chromium retain the disposable issuing root. Electron
# trusts this fixture SPKI, so renew the original key with a distinct serial.
openssl x509 -req -in "$lab/cert/room.csr" -CA "$lab/cert/ca.crt" \
  -CAkey "$lab/cert/ca.key" -CAserial "$lab/cert/ca.srl" -days 2 \
  -extfile "$lab/leaf-extensions.conf" -out "$lab/cert/renewed.crt"
cat "$lab/cert/renewed.crt" "$lab/cert/ca.crt" > "$lab/cert/renewed-chain.pem"

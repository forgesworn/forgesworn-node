#!/bin/sh
set -eu
lab=${CALL_LAB:?}
candidate=$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)
kith=${KITHMOOT_CHECKOUT:?}
artifacts="$lab/artifacts"
lab_image="fsn-test/mixed-call:$CALL_LAB_ID"
nginx=nginx:1.29.3-trixie@sha256:2f4e10193b0c4f61472245e9d26cea78e7df7af266c7e7cf5e67353ee2731b51
rooms=forgesworn-managed-rooms:2a5b6d8eeb193261d4b20067de4e68db418be62c0955da73f9e8ba7cf5f884fd
edge_ip=172.28.51.5
relay_address=192.0.1.250
home_ip=172.28.52.11
relay_ip=172.28.52.12
label=fsn-call=$CALL_LAB_ID
if [ "${CALL_BROWSER_ONLY:-0}" = 1 ]; then
    # Web clients run entirely on the disposable client network.
    https_port=0
    browser_shm=2g
else
    https_port=19443
    browser_shm=384m
fi

mkdir "$lab/cert"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -config "$candidate/tests/mixed-call/ca.conf" -subj '/CN=ForgeSworn test CA' \
  -keyout "$lab/cert/ca.key" -out "$lab/cert/ca.crt"
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=room.call.test' \
  -keyout "$lab/cert/room.key" -out "$lab/cert/room.csr"
openssl x509 -req -in "$lab/cert/room.csr" -CA "$lab/cert/ca.crt" \
  -CAkey "$lab/cert/ca.key" -CAserial "$lab/cert/ca.srl" -CAcreateserial -days 1 \
  -extfile "$lab/leaf-extensions.conf" -out "$lab/cert/room.crt"
cat "$lab/cert/room.crt" "$lab/cert/ca.crt" > "$lab/cert/fullchain.pem"
# The room service runs without root. The containing host lab is mode 0700.
chmod 644 "$lab/cert/room.key"

export PUBLIC_HOST=room.call.test PUBLIC_IP="$relay_address" SPRY_TLS_PORT=5349
python3 - "$candidate" "$lab" <<'PY'
import os
import pathlib
import string
import sys

gateway = pathlib.Path(sys.argv[1]) / "gateway"
lab = pathlib.Path(sys.argv[2])
env = {key: os.environ[key] for key in ("PUBLIC_HOST", "PUBLIC_IP", "SPRY_TLS_PORT")}
for kind in ("stream", "http"):
    raw = (gateway / f"{kind}.link-home.conf.template").read_text()
    (lab / f"{kind}.conf").write_text(string.Template(raw).safe_substitute(env))
PY

docker network create --label "$label" --subnet 172.28.51.0/24 fsn-call-client
docker network create --label "$label" --subnet 172.28.52.0/24 --internal fsn-call-backbone

if [ "${CALL_ROTATION_ONLY:-0}" = 1 ] || [ "${CALL_BROWSER_SMOKE:-0}" = 1 ]; then
  ROOM_IMAGE="$rooms" sh "$candidate/tests/mixed-call/start-rotation-node.sh"
  home_network=fsn-call-home-net
else
  home_network=fsn-call-home
docker run -d --name fsn-call-home --label "$label" \
  --net fsn-call-backbone --ip "$home_ip" --cap-add NET_ADMIN \
  --tmpfs /data:uid=10001,gid=10001,mode=0700,size=256m \
  -v "$lab/cert/fullchain.pem:/run/secrets/turn_fullchain:ro" \
  -v "$lab/cert/room.key:/run/secrets/turn_privkey:ro" \
  -e PUBLIC_HOST -e PUBLIC_IP -e 'ALLOWED_ORIGINS=https://app.call.test,https://kithmoot.forgesworn.dev' \
  -e SPRY_TURN_PORT=3478 -e SPRY_TLS_PORT -e SPRY_RELAY_PORTS=49160:49287 \
  -e ROOM_MAX_ROOMS=4 -e ROOM_STORAGE_BYTES=67108864 -e ROOM_MIN_FREE_BYTES=1048576 \
  -e AGGREGATE_BYTES_PER_SECOND=8000000 \
  --entrypoint /bin/sh "$rooms" -c 'exec sleep infinity'
docker run --rm --label "$label" --net container:fsn-call-home --cap-add NET_ADMIN \
  "$lab_image" ip addr add "$relay_address/32" dev lo
docker exec -d fsn-call-home sh -c 'exec /bin/sh /opt/forgesworn-rooms/start.sh > /tmp/rooms.log 2>&1'
docker run -d --name fsn-call-gateway --label "$label" \
  --net container:fsn-call-home --entrypoint nginx \
  -v "$candidate/gateway/nginx.conf:/etc/nginx/nginx.conf:ro" \
  -v "$lab/stream.conf:/etc/nginx/conf.d/stream.conf:ro" \
  -v "$lab/http.conf:/etc/nginx/conf.d/http.conf:ro" \
  -v "$candidate/gateway/link_rooms.conf.template:/etc/nginx/conf.d/public_routes.conf:ro" \
  -v "$candidate/gateway/room_routes.conf:/etc/nginx/room_routes.conf:ro" \
  -v "$candidate/gateway/room_proxy_params:/etc/nginx/room_proxy_params:ro" \
  -v "$candidate/gateway/load-http-js.conf:/etc/nginx/modules-enabled/http-js.conf:ro" \
  -v "$candidate/gateway/link-credentials.conf:/etc/nginx/optional/credentials/link-home.conf:ro" \
  -v "$candidate/gateway/link-credentials.js:/etc/nginx/link-credentials.js:ro" \
  -v "$lab/cert/fullchain.pem:/etc/nginx/tls/fullchain.pem:ro" \
  -v "$lab/cert/room.key:/etc/nginx/tls/privkey.pem:ro" \
  "$nginx" -g 'daemon off;'
fi

docker run -d --name fsn-call-front --label "$label" \
  --net fsn-call-client --ip "$edge_ip" -p "127.0.0.1:$https_port:443" \
  --entrypoint nginx -v "$lab/front.conf:/etc/nginx/nginx.conf:ro" \
  -v "$lab/cert/fullchain.pem:/lab/fullchain.pem:ro" -v "$lab/cert/room.key:/lab/room.key:ro" \
  -v "$lab/app-site:/www/j:ro" "$nginx" -g 'daemon off;'
docker network connect --ip 172.28.52.5 fsn-call-backbone fsn-call-front

docker run -d --name fsn-call-account --label "$label" --net container:fsn-call-front \
  -v "$lab/kithmoot/test/ws-relay.mjs:/account/test/ws-relay.mjs:ro" \
  -v "$kith/node_modules:/account/node_modules:ro" -e RELAY_PORT=17777 \
  "$lab_image" node /account/test/ws-relay.mjs
docker run -d --name fsn-call-relay --label "$label" \
  --net fsn-call-backbone --ip "$relay_ip" \
  -v "$artifacts/link-relay:/usr/bin/link-relay:ro" "$lab_image" \
  link-relay --ws-bind 0.0.0.0:443 --host "$relay_ip"

for _ in $(seq 1 40); do
  relay_pin=$(docker logs fsn-call-relay 2>&1 | awk '/^tls_sha256 / {print $2}')
  if [ -n "$relay_pin" ]; then break; fi
  sleep 0.25
done
if [ "${#relay_pin}" -ne 64 ]; then
  echo 'The Link fixture relay did not publish a TLS pin.' >&2
  docker logs --tail 8 fsn-call-relay >&2
  exit 1
fi
relay_url=$(docker logs fsn-call-relay 2>&1 | awk '/^relay_url / {print $2}')
docker run --rm --label "$label" --net none \
  -v "$artifacts/forgesworn-room-link:/usr/bin/room-link:ro" -v "$lab/provision:/lab" \
  "$lab_image" room-link provision --output /lab/pair \
  --relay "$relay_url" --relay-cert-sha256 "$relay_pin"
docker run -d --name fsn-call-edge --label "$label" --net container:fsn-call-front \
  -v "$artifacts/forgesworn-room-link:/usr/bin/room-link:ro" -v "$lab/provision/pair/edge.json:/edge.json:ro" \
  "$lab_image" room-link edge --pair /edge.json --listen 127.0.0.1:9490
docker run -d --name fsn-call-home-link --label "$label" --net "container:$home_network" \
  -v "$artifacts/forgesworn-room-link:/usr/bin/room-link:ro" -v "$lab/provision/pair/home.json:/home.json:ro" \
  "$lab_image" room-link home --pair /home.json

front_port=$(docker port fsn-call-front 443/tcp | cut -d: -f2)
for _ in $(seq 1 40); do
  if curl -fsS --max-time 2 --cacert "$lab/cert/ca.crt" \
    --connect-to "room.call.test:443:127.0.0.1:$front_port" https://room.call.test/node/v1/info \
    > "$lab/info.json"; then break; fi
  sleep 0.5
done
test -s "$lab/info.json"
docker exec -t fsn-call-home /opt/kithmoot-node/kithmoot-node pair --state /data/managed > "$lab/pairing.txt"
grep -q 'kithmoot-node=' "$lab/pairing.txt"

docker run -d --name fsn-call-browser --label "$label" \
  --net fsn-call-client --ip 172.28.51.21 --cap-add NET_ADMIN --shm-size "$browser_shm" \
  -p 127.0.0.1::19533 \
  -v "$kith/node_modules:/pw/node_modules:ro" -v "$lab/browser.mjs:/pw/browser.mjs:ro" \
  -v "$lab/cert/ca.crt:/test-ca.crt:ro" "$lab_image" sh -ec '
    mkdir -p /root/.pki/nssdb
    certutil -N --empty-password -d sql:/root/.pki/nssdb
    certutil -A -n "ForgeSworn lab CA" -t "C,," -i /test-ca.crt -d sql:/root/.pki/nssdb
    iptables -A OUTPUT -o lo -j ACCEPT
    iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    iptables -A OUTPUT -d 172.28.51.5/32 -p tcp --dport 443 -j ACCEPT
    iptables -P OUTPUT DROP
    ip6tables -P OUTPUT DROP
    chromium --version
    exec node /pw/browser.mjs'

# Wait for Playwright to finish loading the disposable CA and browser.
for _ in $(seq 1 60); do
    if docker logs fsn-call-browser 2>/dev/null | grep -q '^ws://'; then break; fi
    sleep 1
done
browser_port=$(docker port fsn-call-browser 19533/tcp | cut -d: -f2)
browser_endpoint=$(docker logs fsn-call-browser 2>/dev/null | sed -n '/^ws:\/\//p' | head -1)
test -n "$browser_port" && test -n "$browser_endpoint" || exit 1
printf '%s\n' "$browser_endpoint" | sed "s|^ws://[^/]*|ws://127.0.0.1:$browser_port|" > "$lab/browser-endpoint"
if [ "${CALL_BROWSER_ONLY:-0}" = 1 ]; then exit 0; fi

cat > "$lab/desktop-front.conf" <<'EOF'
worker_processes 1;
events { worker_connections 512; }
stream { server { listen 443; proxy_pass 172.28.51.5:443; proxy_timeout 3600s; } }
EOF
docker run -d --name fsn-call-desktop-ipv6 --label "$label" --network fsn-call-client -p '[::1]:443:443' --entrypoint nginx -v "$lab/desktop-front.conf:/etc/nginx/nginx.conf:ro" nginx:1.29.3-trixie@sha256:2f4e10193b0c4f61472245e9d26cea78e7df7af266c7e7cf5e67353ee2731b51 -g 'daemon off;'

#!/bin/sh
# The operator CLI uses --check before replacing a running gateway.
set -eu
out=/etc/nginx/conf.d
mode=${1:-render}
if [ "$mode" != --check ]; then
    rm -f "$out/fray-next.conf" "$out/fray-backends.conf"
fi
[ -n "${FRAY_RELAY_FALLBACKS:-}" ] || exit 0

invalid() {
    echo 'Set FRAY_RELAY_FALLBACKS to one to four distinct external wss://host[:port]/path URLs, separated by commas.' >&2
    exit 1
}
case "$FRAY_RELAY_FALLBACKS" in
    ,*|*,|*,,*|*[!a-zA-Z0-9/:.,_-]*) invalid ;;
esac

# Use the image entrypoint's local resolver list. Resolve only on demand so a
# failed external provider cannot prevent local rooms or discovery starting.
IFS=,
set -- $FRAY_RELAY_FALLBACKS
unset IFS
[ "$#" -le 4 ] || invalid
if [ "$mode" != --check ]; then
    [ -n "${NGINX_LOCAL_RESOLVERS:-}" ] || { echo 'Fray fallbacks need a DNS resolver.' >&2; exit 1; }
    cat > "$out/fray-next.conf" <<'NGINX'
proxy_connect_timeout 3s;
recursive_error_pages on;
proxy_intercept_errors on;
error_page 502 503 504 = @fray_1;
NGINX
fi

seen=,
index=0
for url do
    printf '%s\n' "$url" | grep -Eq '^wss://([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?(:[1-9][0-9]{0,4})?/[a-zA-Z0-9/_.-]*$' || invalid
    endpoint=${url#wss://}
    authority=${endpoint%%/*}
    host=${authority%:*}
    if [ "$authority" != "$host" ]; then
        [ "${authority##*:}" -le 65535 ] || invalid
    fi
    [ "$host" != "$PUBLIC_HOST" ] || invalid
    case "$seen" in *,"$url",*) invalid ;; esac
    seen="$seen$url,"
    [ "$mode" != --check ] || continue
    index=$((index + 1))

    # Forward only the upgrade handshake. Drop cookies, query parameters,
    # authorisation, original client address and all other incoming headers.
    cat >> "$out/fray-backends.conf" <<NGINX
location @fray_$index {
    if (\$http_upgrade !~* "^websocket\$") { return 502; }
    if (\$request_method != GET) { return 502; }
    resolver $NGINX_LOCAL_RESOLVERS valid=60s;
    resolver_timeout 3s;
    set \$fray_backend $authority;
    proxy_pass https://\$fray_backend/${endpoint#*/};
    proxy_ssl_server_name on;
    proxy_ssl_name $host;
    proxy_ssl_verify on;
    proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
    proxy_ssl_verify_depth 5;
    proxy_http_version 1.1;
    proxy_pass_request_body off;
    proxy_pass_request_headers off;
    proxy_set_header Host $authority;
    proxy_set_header Upgrade websocket;
    proxy_set_header Connection upgrade;
    proxy_set_header Sec-WebSocket-Key \$http_sec_websocket_key;
    proxy_set_header Sec-WebSocket-Version \$http_sec_websocket_version;
    proxy_buffering off;
    proxy_connect_timeout 3s;
    proxy_read_timeout 90s;
    proxy_send_timeout 90s;
    access_log off;
NGINX
    if [ "$index" -lt "$#" ]; then
        cat >> "$out/fray-backends.conf" <<NGINX
    recursive_error_pages on;
    proxy_intercept_errors on;
    error_page 502 503 504 = @fray_$((index + 1));
NGINX
    fi
    echo '}' >> "$out/fray-backends.conf"
done

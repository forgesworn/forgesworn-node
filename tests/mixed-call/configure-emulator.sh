#!/bin/sh
set -eu
lab=$1
adb="$ANDROID_HOME/platform-tools/adb"
serial=$2
test "$("$adb" -s "$serial" emu avd name | tr -d '\r' | head -1)" = "$3"
ca_name="$(openssl x509 -in "$lab/cert/ca.crt" -subject_hash_old -noout).0"
"$adb" -s "$serial" push "$lab/cert/ca.crt" "/data/local/tmp/$ca_name"
"$adb" -s "$serial" shell sh -s "$ca_name" <<'EOF'
set -eu
test "$(id -u)" -eq 0
z="$(pidof zygote64)"
test -n "$z"
base=/data/local/tmp/fsn-qa
mkdir -p "$base/cacerts"
cat /system/etc/hosts > "$base/hosts"
printf '\n192.0.1.250 room.call.test turn.room.call.test app.call.test\n' >> "$base/hosts"
cp /apex/com.android.conscrypt/cacerts/* "$base/cacerts/"
cp "/data/local/tmp/$1" "$base/cacerts/$1"
chmod 0755 "$base" "$base/cacerts"
chmod 0644 "$base/hosts" "$base/cacerts/"*
chcon u:object_r:system_file:s0 "$base/hosts" "$base/cacerts" "$base/cacerts/"*

nsenter --mount="/proc/$z/ns/mnt" -- mount --bind "$base/hosts" /system/etc/hosts
nsenter --mount="/proc/$z/ns/mnt" -- mount --bind "$base/cacerts" /apex/com.android.conscrypt/cacerts
mount --bind "$base/hosts" /system/etc/hosts 2>/dev/null || true
settings put global private_dns_mode off
iptables -t nat -A OUTPUT -d 192.0.1.250/32 -p tcp --dport 443 -j DNAT --to-destination 10.0.2.2:19443
iptables -N FSN_QA_OUTPUT
iptables -A FSN_QA_OUTPUT -o lo -j RETURN
iptables -A FSN_QA_OUTPUT -d 10.0.2.2/32 -p tcp --dport 19443 -j RETURN
iptables -A FSN_QA_OUTPUT -j DROP
iptables -I OUTPUT 1 -j FSN_QA_OUTPUT
ip6tables -P OUTPUT DROP
EOF
"$adb" -s "$serial" shell am start -W -n dev.forgesworn.kithmoot/.MainActivity

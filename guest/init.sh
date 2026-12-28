#!/bin/sh
set -efu
export PATH=/bin
busybox mount -t devtmpfs devtmpfs /dev
busybox mount -t proc proc /proc
busybox mount -t sysfs sysfs /sys
exec </dev/ttyS0 >/dev/ttyS0 2>&1
busybox stty raw -echo
busybox --install -s /bin
export HOME=/tmp TMPDIR=/data/tmp SANGULUM_OUTPUT_DIR=/data/output
export BLOOD_DB=/data/db BLOOD_CACHE_DIR=/data/cache BLOOD_PKG_CACHE=/data/packages XDG_CACHE_HOME=/data/xdg
sequence=0

reject() {
  printf 'SG1 ERROR %s %s\n' "$nonce" "$1"
  reboot -f
  exit 1
}

run() {
  for field in "$@"; do
    shift
    arg=$(printf '%s' "${field#x}" | base64 -d && printf .) || exit 126
    set -- "$@" "${arg%.}"
  done
  cd /data/workspace || exit 126
  if [ "$#" -gt 0 ]; then
    exec "$@"
  fi
}

printf 'SG1 READY\n'
while IFS= read -r line; do
  if [ "$line" = STOP ]; then
    sync
    reboot -f
  fi
  payload=${line% *}
  checksum=$(printf '%s' "$payload" | sha256sum)
  [ "${checksum%% *}" = "${line##* }" ] || exit 1
  set -- $payload
  [ "$1" = SG1 ] || exit 1
  nonce=$2
  export SANGULUM_INSTANCE_ID=$3
  shift 3
  sequence=$((sequence + 1))
  export SANGULUM_SEQUENCE=$sequence
  hostname "$SANGULUM_INSTANCE_ID"
  mount -t ext4 /dev/vda /data
  [ -d /data/workspace ] && [ ! -L /data/workspace ] || reject workspace
  code=0
  (run "$@") </dev/null >/tmp/.out 2>/tmp/.err || code=$?
  [ -r /proc/1/task/1/children ] || reject process-list
  if IFS= read -r children </proc/1/task/1/children || [ -n "$children" ]; then
    reject background
  fi
  sync
  umount /data || reject busy
  [ "$(wc -c </tmp/.out)" -le 8192 ] && [ "$(wc -c </tmp/.err)" -le 8192 ] || reject output
  reply="SG1 $nonce $SANGULUM_INSTANCE_ID $sequence $code x$(base64 -w 0 </tmp/.out) x$(base64 -w 0 </tmp/.err)"
  rm /tmp/.out /tmp/.err
  checksum=$(printf '%s' "$reply" | sha256sum)
  printf '%s %s\n' "$reply" "${checksum%% *}"
done

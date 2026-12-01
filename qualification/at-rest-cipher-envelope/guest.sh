#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_CIPHER %s\n' "$*" >&3; }
phase=preflight
stage(){ phase="$1"; say "BEGIN $phase"; }
w="$(mktemp -d /var/tmp/fdy-cipher.XXXXXX)"
mkdir "$w/seed"
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if ls /dev/mapper/fdy-cipher-* >/dev/null 2>&1; then cr=1; fi
  if losetup -l -n -O BACK-FILE | grep -Fq "$w/"; then cr=1; fi
  if [[ "$cr" = 0 ]]; then rm -rf "$w"; say "PASS all-profiles-retired"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
cp "$w/seed/probe.py" "$w/"; mode="$(cat "$w/seed/mode")"
umount "$w/seed"
say "KERNEL $(uname -r)"
stage packages
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 300s apt-get install -y --no-install-recommends cryptsetup-bin dmsetup fio time python3
for p in cryptsetup-bin dmsetup fio; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
modprobe loop
modprobe dm_crypt
test -c /dev/mapper/control
say "PASS scratch-only"
stage profile-comparison
python3 "$w/probe.py" "$w" "$mode" >&3

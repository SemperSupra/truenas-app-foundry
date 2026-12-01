#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_RESOURCE %s\n' "$*" >&3; }
phase=preflight
stage(){ phase="$1"; say "BEGIN $phase"; }
w="$(mktemp -d /var/tmp/fdy-resource.XXXXXX)"
mkdir "$w/seed" "$w/data"
mapper=fdy-resource; dev="/dev/mapper/$mapper"; loop=""
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  systemctl stop fdy-resource-oom.service >/dev/null 2>&1 || true
  for m in fdy-resource-delay fdy-resource-error; do
    if [[ -b "/dev/mapper/$m" ]]; then dmsetup remove "$m" || cr=1; fi
  done
  if mountpoint -q "$w/data"; then umount "$w/data" || cr=1; fi
  if [[ -b "$dev" ]]; then cryptsetup close "$mapper" || cr=1; fi
  if [[ ! -e "$dev" ]]; then say "PASS mapping-closed"; else cr=1; fi
  if [[ -n "$loop" ]]; then losetup -d "$loop" || cr=1; fi
  if ! losetup -l -n -O BACK-FILE | grep -Fq "$w/"; then say "PASS loop-retired"; else cr=1; fi
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$cr" = 0 ]]; then rm -rf "$w"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
cp "$w/seed/probe.py" "$w/"
umount "$w/seed"
say "KERNEL $(uname -r)"
stage packages
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 300s apt-get install -y --no-install-recommends cryptsetup-bin dmsetup e2fsprogs python3
for p in cryptsetup-bin dmsetup e2fsprogs; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
stage synthetic-backing
modprobe loop; modprobe dm_crypt; modprobe dm_delay; modprobe dm_flakey
truncate -s 128M "$w/encrypted.img"
head -c 32 /dev/urandom > "$w/key"
loop="$(losetup --find --show "$w/encrypted.img")"
test "$(losetup -l -n -O BACK-FILE "$loop")" = "$w/encrypted.img"
cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
cryptsetup open --key-file "$w/key" "$loop" "$mapper"
stage kernel-block-resource-probe
python3 "$w/probe.py" "$dev" "$w" >&3

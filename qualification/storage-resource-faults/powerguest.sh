#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
# Early markers are finite and contain no guest data. Keep console fallback
# independent of the dedicated evidence UART.
phase=early-start
early_fail(){ rc=$?; printf 'FDY_POWER_EARLY FAIL phase=%s rc=%s\n' "$phase" "$rc" >/dev/console || true; exit "$rc"; }
trap early_fail ERR
printf 'FDY_POWER_EARLY START\n' >/dev/console
phase=early-cloud-init
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
phase=early-uart
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_POWER %s\n' "$*" >&3; }
say "BEGIN script-start"
trap - ERR
w="$(mktemp -d /var/tmp/fdy-power.XXXXXX)"
mkdir "$w/seed" "$w/data"
phase=preflight
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  if mountpoint -q "$w/data"; then umount "$w/data" || cr=1; fi
  if [[ -b /dev/mapper/fdy-power ]]; then cryptsetup close fdy-power || cr=1; fi
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$rc" = 0 && "$cr" = 0 && ! -e /dev/mapper/fdy-power ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup=$cr"; fi
  rm -rf "$w"
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
mode="$(cat "$w/seed/mode")"; cp "$w/seed/key" "$w/key"; cp "$w/seed/power.py" "$w/"
umount "$w/seed"
phase=exact-device
say "BEGIN $phase"
dev=/dev/disk/by-id/virtio-fdy-fault-data
test -b "$dev"
test "$(blockdev --getsize64 "$dev")" = 268435456
test "$(lsblk -dn -o TYPE "$dev")" = disk
test -z "$(lsblk -nr -o MOUNTPOINT "$dev" | tr -d '[:space:]')"
if [[ "$mode" = prepare ]]; then
  phase=packages
  say "BEGIN $phase"
  timeout 120s apt-get update -qq
  timeout 300s apt-get install -y --no-install-recommends cryptsetup-bin e2fsprogs python3
  phase=construct
  say "BEGIN $phase"
  test ! -e /dev/mapper/fdy-power
  cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$dev"
  cryptsetup open --key-file "$w/key" "$dev" fdy-power
  mkfs.ext4 -q -F /dev/mapper/fdy-power
  mount -t ext4 /dev/mapper/fdy-power "$w/data"
  phase=live-write
  say "BEGIN $phase"
  python3 "$w/power.py" prepare "$w/data" >&3
  # The host must interrupt this live guest. Normal completion is a failed test.
  exit 91
elif [[ "$mode" = recover ]]; then
  phase=locked-before-recovery
  say "BEGIN $phase"
  test ! -e /dev/mapper/fdy-power
  test -z "$(lsblk -nr -o MOUNTPOINT "$dev" | tr -d '[:space:]')"
  say "PASS no-automatic-unlock"
  phase=explicit-recovery
  say "BEGIN $phase"
  cryptsetup open --key-file "$w/key" "$dev" fdy-power
  # Mount the disposable filesystem for ordinary journal replay; never do this to original media.
  mount -t ext4 /dev/mapper/fdy-power "$w/data"
  python3 "$w/power.py" recover "$w/data" >&3
  umount "$w/data"
  phase=filesystem-check
  say "BEGIN $phase"
  e2fsck -fn /dev/mapper/fdy-power >/dev/null
  say "PASS filesystem-check-clean"
  cryptsetup close fdy-power
  test ! -e /dev/mapper/fdy-power
  say "PASS mapping-closed"
else exit 2
fi

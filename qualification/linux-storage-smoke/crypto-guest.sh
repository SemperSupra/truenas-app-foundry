#!/bin/bash
# Standalone upstream compatibility tests in a disposable Debian guest.
# No real devices, private inputs, or appliance claims.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
phase=preflight
work=""
loop=""
mapper=fdy-stock-crypto
mounted=""
# Dedicated second UART: no cloud-init, kernel console, or journald multiplexing.
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say() { printf 'FDY_CRYPTO %s\n' "$*" >&3; printf 'FDY_CRYPTO %s\n' "$*"; }
cleanup_mapping() {
  if [[ -n "$mounted" ]]; then
    timeout -k 5s 20s umount "$mounted" || return 1
    mounted=""
  fi
  if [[ -b "/dev/mapper/$mapper" ]]; then
    timeout -k 5s 30s cryptsetup close "$mapper" || return 1
  fi
  timeout -k 5s 20s udevadm settle --timeout=15 || return 1
  [[ ! -e "/dev/mapper/$mapper" ]] || return 1
  if [[ -n "$loop" ]]; then
    timeout -k 5s 20s losetup -d "$loop" || return 1
    loop=""
  fi
}
finish() {
  rc=$?
  trap - EXIT
  set +e
  cleanup_mapping
  cr=$?
  if [[ $cr -eq 0 && -n "$work" ]]; then rm -rf -- "$work"; fi
  if [[ $rc -eq 0 && $cr -eq 0 ]]; then
    say "PASS cleanup"
    say "RESULT PASS"
  else
    say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"
  fi
  sync
  systemctl poweroff --no-wall
}
trap finish EXIT
stage() { phase="$1"; say "BEGIN $phase"; }
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test ! -e /.dockerenv
test "$(systemd-detect-virt)" = kvm || test "$(systemd-detect-virt)" = qemu
say "KERNEL $(uname -r)"
stage packages
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 240s apt-get install -y --no-install-recommends cryptsetup-bin dmsetup ntfs-3g exfatprogs fuse3 xz-utils
for p in cryptsetup-bin dmsetup ntfs-3g exfatprogs; do
  say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"
done
if command -v veracrypt >/dev/null; then exit 1; fi
say "PASS no-veracrypt-installed"
stage native-devices
modprobe loop
modprobe dm_crypt
udevadm settle --timeout=15
test -c /dev/mapper/control
test ! -e "/dev/mapper/$mapper"
work="$(mktemp -d /run/fdy-crypto.XXXXXX)"
mkdir "$work/seed" "$work/mnt"
mount -o ro /dev/disk/by-label/cidata "$work/seed" || mount -o ro /dev/disk/by-label/CIDATA "$work/seed"
cp "$work/seed/tcrypt-images.tar.xz" "$work/"
umount "$work/seed"
echo "1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f  $work/tcrypt-images.tar.xz" | sha256sum -c -
tar -xJf "$work/tcrypt-images.tar.xz" -C "$work" --no-same-owner
say "PASS native-device-preflight"
# Fixture credentials are the published upstream test-vector values, not user secrets.
for kind in tc vc; do
  stage "$kind-vector"
  img=""
  for hash in sha512 sha256 ripemd160; do
    img="$(find "$work/tcrypt-images" -maxdepth 1 -type f -name "$kind"'_*-'"$hash"'-xts-aes-hidden' | sort | head -n 1)"
    [[ -z "$img" ]] || break
  done
  test -n "$img"
  say "VECTOR $kind $(basename "$img")"
  before="$(sha256sum "$img" | cut -d' ' -f1)"
  opts=()
  [[ "$kind" != tc ]] || opts+=(--disable-veracrypt)
  stage "$kind-header"
  printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptDump -h "$hash" -c aes "${opts[@]}" "$img" >/dev/null
  say "PASS $kind-header"
  # Negative is required to be a credential/header rejection, not timeout or transport failure.
  stage "$kind-wrong-password"
  set +e
  printf '%s\n' wrong-public-fixture-password | timeout -k 5s 90s cryptsetup tcryptDump -h "$hash" -c aes "${opts[@]}" "$img" >"$work/negative.log" 2>&1
  denied=$?
  set -e
  test "$denied" -eq 2
  grep -Eqi 'No device header detected|No key available|No header detected' "$work/negative.log"
  say "PASS $kind-wrong-password"
  if [[ "$kind" = vc ]]; then
    stage vc-truecrypt-only-rejection
    set +e
    printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptDump --disable-veracrypt -h "$hash" -c aes "$img" >"$work/negative.log" 2>&1
    denied=$?
    set -e
    test "$denied" -eq 2
    grep -Eqi 'No device header detected|No key available|No header detected' "$work/negative.log"
    say "PASS vc-truecrypt-only-rejection"
  fi
  for variant in outer hidden; do
    stage "$kind-$variant-loop"
    loop="$(timeout -k 5s 20s losetup --find --show --read-only "$img")"
    test "$(blockdev --getro "$loop")" = 1
    hidden=()
    pw=aaaaaaaaaaaa
    expected=DEAD-BABE
    if [[ "$variant" = hidden ]]; then hidden+=(--tcrypt-hidden); pw=bbbbbbbbbbbb; expected=CAFE-BABE; fi
    stage "$kind-$variant-open"
    printf '%s\n' "$pw" | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h "$hash" -c aes "${opts[@]}" "${hidden[@]}" "$loop" "$mapper" >/dev/null
    unset pw
    udevadm settle --timeout=15
    dev="/dev/mapper/$mapper"
    test -b "$dev"
    test "$(blockdev --getro "$dev")" = 1
    test "$(blkid -p -o value -s UUID "$dev")" = "$expected"
    stage "$kind-$variant-write-denial"
    if timeout -k 5s 10s dd if=/dev/zero of="$dev" bs=512 count=1 conv=notrunc status=none 2>"$work/write.log"; then exit 1; fi
    grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$work/write.log"
    stage "$kind-$variant-close"
    cleanup_mapping
    say "PASS $kind-$variant-mapping-uuid-readonly-close"
  done
  test "$(sha256sum "$img" | cut -d' ' -f1)" = "$before"
  say "PASS $kind-full-byte-preservation"
done
# Separate, freshly created LUKS fixtures isolate filesystem support from TCRYPT
# format compatibility. They do NOT establish VeraCrypt+NTFS/exFAT parity.
for fs in ntfs exfat; do
  stage "$fs-construction"
  img="$work/$fs.img"
  key="$work/key"
  head -c 32 /dev/urandom >"$key"
  truncate -s 64M "$img"
  loop="$(timeout -k 5s 20s losetup --find --show "$img")"
  timeout -k 5s 90s cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$key" "$loop"
  timeout -k 5s 60s cryptsetup open --key-file "$key" "$loop" "$mapper"
  udevadm settle --timeout=15
  dev="/dev/mapper/$mapper"
  test -b "$dev"
  if [[ "$fs" = ntfs ]]; then
    timeout -k 5s 60s mkfs.ntfs -F -Q "$dev" >/dev/null 2>&1
    driver=ntfs-3g
  else
    timeout -k 5s 60s mkfs.exfat "$dev" >/dev/null
    driver=exfat
  fi
  stage "$fs-write-fixture"
  timeout -k 5s 30s mount -t "$driver" "$dev" "$work/mnt"
  mounted="$work/mnt"
  printf '%s\n' synthetic-file-content > "$mounted/marker.txt"
  sync
  cleanup_mapping
  before="$(sha256sum "$img" | cut -d' ' -f1)"
  stage "$fs-readonly-reopen"
  loop="$(timeout -k 5s 20s losetup --find --show --read-only "$img")"
  test "$(blockdev --getro "$loop")" = 1
  timeout -k 5s 60s cryptsetup open --readonly --key-file "$key" "$loop" "$mapper"
  udevadm settle --timeout=15
  test "$(blockdev --getro "$dev")" = 1
  timeout -k 5s 30s mount -t "$driver" -o ro,nodev,nosuid,noexec "$dev" "$work/mnt"
  mounted="$work/mnt"
  test "$(cat "$mounted/marker.txt")" = synthetic-file-content
  findmnt -n -o OPTIONS --mountpoint "$mounted" | grep -Eq '(^|,)ro(,|$)'
  if touch "$mounted/not-allowed" 2>/dev/null; then exit 1; fi
  if timeout -k 5s 10s dd if=/dev/zero of="$dev" bs=512 count=1 conv=notrunc status=none 2>"$work/write.log"; then exit 1; fi
  grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$work/write.log"
  cleanup_mapping
  rm -f "$key"
  test "$(sha256sum "$img" | cut -d' ' -f1)" = "$before"
  say "PASS luks-$fs-readonly-mount-close-full-byte-preservation"
done
stage complete

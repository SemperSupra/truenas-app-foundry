#!/bin/bash
# Native ARM64 Linux hosted-runner compatibility only. Synthetic files and
# unique owned device mappings; no site devices, guest VM, or production data.
set -Eeuo pipefail
umask 077
export LC_ALL=C
test "$GITHUB_ACTIONS" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$(id -u)" = 0
test "$(uname -m)" = aarch64
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]]
test "$(readlink /proc/self/ns/mnt)" != "$ORIGINAL_MOUNT_NAMESPACE"
test "$(findmnt -n -o PROPAGATION /)" = private
out="$1"; archive="$2"
test "$(realpath "$out")" = "$RUNNER_TEMP/arm64-crypto-receipt"
test -d "$out" && test ! -L "$out"
test -f "$archive" && test ! -L "$archive"
test "$(realpath "$archive")" = "$RUNNER_TEMP/arm64-tcrypt-vectors.tar.xz"
printf '%s  %s\n' 1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f "$archive" | sha256sum -c -
work="$(mktemp -d "$RUNNER_TEMP/fdy-arm64-crypto.XXXXXX")"
mapper="fdy-arm64-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
dev="/dev/mapper/$mapper"
loop=""; image=""; mounted=0; mapper_owned=0
phase=preflight
say(){ printf 'FDY_ARM64 %s\n' "$*"; }
stage(){ phase="$1"; say "PHASE $phase"; }
mark(){ say "PASS $1"; }
test ! -e "$dev"
mkdir "$work/mnt"
close_owned(){
  local remaining observed=0
  if [[ "$mounted" = 1 ]]; then
    mountpoint -q "$work/mnt" || return 1
    timeout -k 5s 30s umount "$work/mnt" || return 1
    mountpoint -q "$work/mnt" && return 1
    mounted=0
  fi
  if [[ -e "$dev" ]]; then
    [[ "$mapper_owned" = 1 && -n "$loop" && -b "$dev" ]] || return 1
    timeout -k 5s 30s cryptsetup close "$mapper" || return 1
  fi
  timeout -k 5s 20s udevadm settle --timeout=15 || return 1
  [[ ! -e "$dev" ]] || return 1
  mapper_owned=0
  if [[ -n "$loop" ]]; then
    [[ "$loop" =~ ^/dev/loop[0-9]+$ && "$image" = "$work/"* && -f "$image" ]] || return 1
    remaining="$(losetup -j "$image")" || return 1
    [[ "$remaining" = "$loop:"* && "$remaining" != *$'\n'* ]] || return 1
    timeout -k 5s 20s losetup -d "$loop" || return 1
    timeout -k 5s 20s udevadm settle --timeout=15 || return 1
    for _ in {1..40}; do
      remaining="$(losetup -j "$image")" || return 1
      if [[ -z "$remaining" ]]; then observed=1; break; fi
      sleep .25
    done
    [[ "$observed" = 1 ]] || return 1
    remaining="$(losetup -j "$image")" || return 1
    [[ -z "$remaining" ]] || return 1
    loop=""
  fi
}
finish(){
  local rc=$? cr=0
  trap - EXIT
  set +e
  close_owned || cr=1
  if [[ "$cr" = 0 ]]; then
    if [[ -e "$dev" ]] || mountpoint -q "$work/mnt"; then cr=1; fi
  fi
  if [[ "$cr" = 0 ]]; then rm -rf -- "$work" || cr=1; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then
    mark owned-cleanup
    say "RESULT PASS"
  else
    say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"
  fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then exit 0; fi
  exit 1
}
trap finish EXIT
attach_loop(){
  local mode="$1" assoc
  [[ "$image" = "$work/"* && -f "$image" && ! -L "$image" && -z "$loop" && ! -e "$dev" ]]
  assoc="$(losetup -j "$image")"; [[ -z "$assoc" ]]
  if [[ "$mode" = ro ]]; then
    loop="$(timeout -k 5s 20s losetup --find --show --read-only "$image")"
  else
    [[ "$mode" = rw ]]; loop="$(timeout -k 5s 20s losetup --find --show "$image")"
  fi
  [[ "$loop" =~ ^/dev/loop[0-9]+$ && -b "$loop" ]]
  assoc="$(losetup -j "$image")"
  [[ "$assoc" = "$loop:"* && "$assoc" != *$'\n'* ]]
  if [[ "$mode" = ro ]]; then [[ "$(blockdev --getro "$loop")" = 1 ]]; fi
}
verify_mapper(){
  udevadm settle --timeout=15
  test -b "$dev"
  # The expected run-owned device must resolve to the exact admitted loop.
  local dependency
  dependency="$(cryptsetup status "$mapper" | awk '$1=="device:"{print $2}')"
  test "$dependency" = "$loop"
  if [[ "$1" = ro ]]; then test "$(blockdev --getro "$dev")" = 1; fi
}
write_denial(){
  local code=0
  timeout -k 5s 10s dd if=/dev/zero of="$dev" bs=512 count=1 conv=notrunc status=none 2>"$work/denial.log" || code=$?
  test "$code" = 1
  grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$work/denial.log"
}
say "KERNEL $(uname -r)"
say "ARCH $(uname -m)"
for p in cryptsetup-bin dmsetup ntfs-3g exfatprogs; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
if command -v veracrypt >/dev/null; then exit 1; fi
mark no-veracrypt-installed
stage native-devices
modprobe loop
modprobe dm_crypt
udevadm settle --timeout=15
test -c /dev/mapper/control
test ! -e "$dev"
tar -xJf "$archive" -C "$work" --no-same-owner --no-same-permissions
mark native-device-preflight
for kind in tc vc; do
  stage "$kind-vector"
  image=""
  for hash in sha512 sha256 ripemd160; do
    image="$(find "$work/tcrypt-images" -maxdepth 1 -type f -name "$kind"'_*-'"$hash"'-xts-aes-hidden' | sort | head -n 1)"
    [[ -z "$image" ]] || break
  done
  test -n "$image"
  say "VECTOR $kind $(basename "$image")"
  before="$(sha256sum "$image" | cut -d' ' -f1)"
  opts=()
  [[ "$kind" != tc ]] || opts+=(--disable-veracrypt)
  printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptDump -h "$hash" -c aes "${opts[@]}" "$image" >/dev/null
  mark "$kind-header"
  stage "$kind-wrong-password"
  denied=0
  printf '%s\n' wrong-public-fixture-password | timeout -k 5s 90s cryptsetup tcryptDump -h "$hash" -c aes "${opts[@]}" "$image" >"$work/negative.log" 2>&1 || denied=$?
  test "$denied" = 2
  grep -Eqi 'No device header detected|No key available|No header detected' "$work/negative.log"
  mark "$kind-wrong-password"
  if [[ "$kind" = vc ]]; then
    denied=0
    printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptDump --disable-veracrypt -h "$hash" -c aes "$image" >"$work/negative.log" 2>&1 || denied=$?
    test "$denied" = 2
    grep -Eqi 'No device header detected|No key available|No header detected' "$work/negative.log"
    mark vc-truecrypt-only-rejection
  fi
  for variant in outer hidden; do
    stage "$kind-$variant-loop"
    attach_loop ro
    hidden=(); pw=aaaaaaaaaaaa; expected=DEAD-BABE
    if [[ "$variant" = hidden ]]; then hidden+=(--tcrypt-hidden); pw=bbbbbbbbbbbb; expected=CAFE-BABE; fi
    stage "$kind-$variant-open"
    printf '%s\n' "$pw" | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h "$hash" -c aes "${opts[@]}" "${hidden[@]}" "$loop" "$mapper" >/dev/null
    mapper_owned=1
    unset pw
    verify_mapper ro
    test "$(blkid -p -o value -s UUID "$dev")" = "$expected"
    stage "$kind-$variant-write-denial"
    write_denial
    stage "$kind-$variant-close"
    close_owned
    mark "$kind-$variant-mapping-uuid-readonly-close"
  done
  test "$(sha256sum "$image" | cut -d' ' -f1)" = "$before"
  mark "$kind-full-byte-preservation"
done
# Separate generated LUKS2 filesystem vectors, not TC/VC filesystem parity.
for fs in ntfs exfat; do
  stage "$fs-construction"
  image="$work/$fs.img"
  key="$work/key"
  head -c 32 /dev/urandom >"$key"
  truncate -s 64M "$image"
  attach_loop rw
  timeout -k 5s 90s cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$key" "$loop"
  timeout -k 5s 60s cryptsetup open --key-file "$key" "$loop" "$mapper"
  mapper_owned=1
  verify_mapper rw
  if [[ "$fs" = ntfs ]]; then
    timeout -k 5s 60s mkfs.ntfs -F -Q "$dev" >/dev/null 2>&1
    driver=ntfs-3g
  else
    timeout -k 5s 60s mkfs.exfat "$dev" >/dev/null
    driver=exfat
  fi
  timeout -k 5s 30s mount -t "$driver" "$dev" "$work/mnt"
  mounted=1
  printf '%s\n' synthetic-file-content > "$work/mnt/marker.txt"
  sync
  close_owned
  before="$(sha256sum "$image" | cut -d' ' -f1)"
  stage "$fs-readonly-reopen"
  attach_loop ro
  timeout -k 5s 60s cryptsetup open --readonly --key-file "$key" "$loop" "$mapper"
  mapper_owned=1
  verify_mapper ro
  timeout -k 5s 30s mount -t "$driver" -o ro,nodev,nosuid,noexec "$dev" "$work/mnt"
  mounted=1
  test "$(cat "$work/mnt/marker.txt")" = synthetic-file-content
  findmnt -n -o OPTIONS --mountpoint "$work/mnt" | grep -Eq '(^|,)ro(,|$)'
  if touch "$work/mnt/not-allowed" 2>/dev/null; then exit 1; fi
  write_denial
  close_owned
  rm -f "$key"
  test "$(sha256sum "$image" | cut -d' ' -f1)" = "$before"
  mark "luks-$fs-readonly-mount-close-full-byte-preservation"
done
stage complete

#!/bin/bash
# Generic disposable observer: only a public, deterministically generated test vector.
set -Eeuo pipefail
export LC_ALL=C
umask 077
nonce=$(cat /etc/fdy-fixture-nonce)
boot=$(cat /proc/sys/kernel/random/boot_id)
version=$(cat /etc/fdy-fixture-version)
[[ "$version" = "0.0.1-rdte.46445267839.1" || "$version" = "0.0.2-rdte.46445267839.1" ]]
[[ "$nonce" =~ ^fdy[0-9]+$ ]]
mapper=fdy-native-luks
mp=/run/fdy-native-mount
key=/run/fdy-native-key
wrong=/run/fdy-native-wrong
owned=0
mounted=0
cleanup() {
  set +e
  if [[ "$mounted" = 1 ]] && mountpoint -q "$mp"; then umount "$mp"; fi
  if [[ "$owned" = 1 && -e /dev/mapper/$mapper ]]; then cryptsetup close "$mapper"; fi
  rm -f "$key" "$wrong"
}
trap 'rc=$?; if [[ "$rc" != 0 ]]; then cleanup; printf "FOUNDRY_FIXTURE %s FAIL\n" "$nonce"; exit 0; fi' EXIT
[[ -z "$(swapon --show --noheadings)" ]]
[[ ! -e /dev/mapper/$mapper ]]
if systemctl is-active --quiet smbd.service; then exit 1; fi
if mountpoint -q "$mp"; then exit 1; fi
mkdir -p "$mp"
find_and_hash() {
  local name bytes sha path sum count=0
  while read -r name bytes sha; do
    mapfile -t matches < <(lsblk -b -d -n -r -o PATH,SIZE,TYPE | awk -v sz="$bytes" '$2==sz && $3=="disk"{print $1}')
    [[ "${#matches[@]}" = 1 ]]
    path="${matches[0]}"
    [[ -b "$path" ]]
    sum=$(sha256sum "$path" | cut -d' ' -f1)
    [[ "$sum" = "$sha" ]]
    if [[ "$name" = dataa ]]; then data="$path"; fi
    count=$((count+1))
  done </etc/fdy-fixture-retained.tsv
  [[ "$count" = 3 && -n "$data" ]]
}
data=""
find_and_hash
# Guest-side read-only guard, not a host/physical-media write barrier.
blockdev --setro "$data"
[[ "$(blockdev --getro "$data")" = 1 ]]
[[ "$(cryptsetup luksUUID "$data")" = "$(cat /etc/fdy-fixture-luks-uuid)" ]]
# Public test-vector key derived from the run ID; never a production secret.
printf '%s' "$(printf '%s' "public-fixture-key:$nonce" | sha256sum | cut -d' ' -f1)" >"$key"
printf '%s' 'wrong-public-fixture-vector' >"$wrong"
if cryptsetup open --type luks2 --readonly --key-file "$wrong" "$data" "$mapper" >/dev/null 2>&1; then
  owned=1
  exit 1
fi
[[ ! -e /dev/mapper/$mapper ]]
cryptsetup open --type luks2 --readonly --key-file "$key" "$data" "$mapper" >/dev/null 2>&1
owned=1
[[ "$(blockdev --getro "/dev/mapper/$mapper")" = 1 ]]
mount -t ext4 -o ro,noload "/dev/mapper/$mapper" "$mp"
mounted=1
[[ "$(sha256sum "$mp/payload.txt" | cut -d' ' -f1)" = "$(printf 'public synthetic native retained storage\n' | sha256sum | cut -d' ' -f1)" ]]
if touch "$mp/forbidden" 2>/dev/null; then exit 1; fi
if dd if=/dev/zero of="/dev/mapper/$mapper" bs=512 count=1 conv=notrunc status=none 2>/dev/null; then exit 1; fi
umount "$mp"
mounted=0
cryptsetup close "$mapper"
owned=0
rm -f "$key" "$wrong"
[[ ! -e /dev/mapper/$mapper ]]
if mountpoint -q "$mp"; then exit 1; fi
find_and_hash
# A repeated marker is emitted only after all checks, closure and full-byte parity.
while :; do
  [[ ! -e /dev/mapper/$mapper ]]
  if mountpoint -q "$mp"; then exit 1; fi
  printf 'FDY_OCI %s %s %s RETAINED LOCKED\n' "$nonce" "$version" "$boot"
  sleep 5
done

#!/bin/bash
# Public synthetic encrypted zvol only. Native forced interruption is intentionally destructive to the scratch guest.
set -Eeuo pipefail
export LC_ALL=C
umask 077
nonce=$(cat /etc/fdy-fixture-nonce)
boot=$(cat /proc/sys/kernel/random/boot_id)
[[ "$nonce" =~ ^fdy[0-9]+$ ]]
mapper=fdy-native-luks
mp=/run/fdy-native-mount
key=/run/fdy-native-key
state=/var/lib/fdy-native-active-stage
progress=/run/fdy-native-write-progress
owned=0
mounted=0
writer=""
cleanup() {
  set +e
  if [[ -n "$writer" ]]; then kill "$writer" 2>/dev/null; wait "$writer" 2>/dev/null; fi
  if [[ "$mounted" = 1 ]] && mountpoint -q "$mp"; then umount "$mp"; fi
  if [[ "$owned" = 1 && -e /dev/mapper/$mapper ]]; then cryptsetup close "$mapper"; fi
  rm -f "$key"
}
trap 'rc=$?; if [[ "$rc" != 0 ]]; then cleanup; printf "FOUNDRY_FIXTURE %s FAIL\n" "$nonce"; exit 0; fi' EXIT
[[ -z "$(swapon --show --noheadings)" ]]
[[ ! -e /dev/mapper/$mapper ]]
if systemctl is-active --quiet smbd.service || mountpoint -q "$mp"; then exit 1; fi
mkdir -p "$mp"
first=1
if [[ -e "$state" ]]; then
  [[ "$(cat "$state")" = WRITER_STARTED ]]
  first=0
fi
data=""
initial=""
sentinels() {
  local name bytes sha path sum count=0
  while read -r name bytes sha; do
    mapfile -t matches < <(lsblk -b -d -n -r -o PATH,SIZE,TYPE | awk -v sz="$bytes" '$2==sz && $3=="disk"{print $1}')
    [[ "${#matches[@]}" = 1 ]]
    path="${matches[0]}"
    [[ -b "$path" ]]
    if [[ "$name" = dataa ]]; then
      data="$path"; initial="$sha"
      if [[ "$first" = 1 ]]; then
        [[ "$(sha256sum "$data" | cut -d' ' -f1)" = "$initial" ]]
      fi
    else
      [[ "$(sha256sum "$path" | cut -d' ' -f1)" = "$sha" ]]
    fi
    count=$((count+1))
  done </etc/fdy-fixture-retained.tsv
  [[ "$count" = 3 && -n "$data" && -n "$initial" ]]
}
sentinels
[[ "$(cryptsetup luksUUID "$data")" = "$(cat /etc/fdy-fixture-luks-uuid)" ]]
[[ "$(blockdev --getro "$data")" = 0 ]]
# The test vector is deliberately public, not a retained production passphrase.
printf '%s' "$(printf '%s' "public-fixture-key:$nonce" | sha256sum | cut -d' ' -f1)" >"$key"
cryptsetup open --type luks2 --key-file "$key" "$data" "$mapper"
owned=1
rm -f "$key"
mount -t ext4 -o rw "/dev/mapper/$mapper" "$mp"
mounted=1
[[ "$(sha256sum "$mp/payload.txt" | cut -d' ' -f1)" = "$(printf 'public synthetic native retained storage\n' | sha256sum | cut -d' ' -f1)" ]]
commit='public acknowledged durable marker'
if [[ "$first" = 1 ]]; then
  [[ ! -e "$mp/committed" && ! -e "$mp/pending" ]]
  printf '%s\n' "$commit" > "$mp/committed"
  # Explicit acknowledged file and directory flush, before any pending work.
  sync "$mp/committed" "$mp"
  sync -f "$mp"
  printf '%s\n' WRITER_STARTED >"$state"
  sync "$state" /var/lib
  sync -f /var/lib
  # The writer continuously issues direct writes; no application completion or fsync
  # acknowledgment is issued for the pending file. The observer records active
  # workload, not an assertion that a particular write syscall is interrupted.
  (
    while :; do
      dd if=/dev/zero of="$mp/pending" bs=1M count=8 oflag=direct conv=notrunc status=none
      printf '%s\n' progressed >"$progress"
    done
  ) &
  writer=$!
  for ((i=0;i<100;i++)); do
    kill -0 "$writer"
    [[ -s "$progress" ]] && break
    sleep .1
  done
  [[ "$(cat "$progress")" = progressed ]]
  while :; do
    kill -0 "$writer"
    [[ -b /dev/mapper/$mapper ]]
    mountpoint -q "$mp"
    printf 'FOUNDRY_FIXTURE %s %s WRITER_ACTIVE\n' "$nonce" "$boot"
    sleep 2
  done
else
  # Normal ext4 journal replay happened only on the synthetic copy.
  [[ "$(cat "$mp/committed")" = "$commit" ]]
  [[ "$(sha256sum "$mp/committed" | cut -d' ' -f1)" = "$(printf '%s\n' "$commit" | sha256sum | cut -d' ' -f1)" ]]
  pending=ABSENT
  if [[ -e "$mp/pending" ]]; then
    [[ -f "$mp/pending" && ! -L "$mp/pending" ]]
    size=$(stat -c %s "$mp/pending")
    [[ "$size" -le 8388608 ]]
    pending=PARTIAL
    if [[ "$size" = 8388608 && "$(sha256sum "$mp/pending" | cut -d' ' -f1)" = "$(dd if=/dev/zero bs=1M count=8 status=none | sha256sum | cut -d' ' -f1)" ]]; then pending=COMPLETE; fi
  fi
  umount "$mp"
  mounted=0
  e2fsck -fn "/dev/mapper/$mapper" >/dev/null
  cryptsetup close "$mapper"
  owned=0
  [[ ! -e /dev/mapper/$mapper ]]
  if mountpoint -q "$mp"; then exit 1; fi
  sentinels
  [[ "$(sha256sum "$data" | cut -d' ' -f1)" != "$initial" ]]
  while :; do
    [[ ! -e /dev/mapper/$mapper ]]
    if mountpoint -q "$mp"; then exit 1; fi
    printf 'FOUNDRY_FIXTURE %s %s RECOVERED_%s\n' "$nonce" "$boot" "$pending"
    sleep 2
  done
fi

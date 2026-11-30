#!/bin/bash
# Generic disposable QEMU block-device protection contrast. No real disks.
set -Eeuo pipefail
umask 077
export LC_ALL=C
printf 'FDY_RO_BOOT GUEST_ENTRY\n' >/dev/ttyS0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
printf 'FDY_RO_BOOT UART_READY\n' >/dev/ttyS0
say() { printf 'FDY_RO %s\n' "$*" >&3; }
phase=preflight
scratch=""
mounted=""
finish() {
  rc=$?
  trap - EXIT
  set +e
  cr=0
  if [[ -n "$mounted" ]]; then umount "$mounted" || cr=1; fi
  if [[ -n "$scratch" && "$cr" = 0 ]]; then rm -rf -- "$scratch"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "PASS cleanup"; say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup=$cr"; fi
  sync
  systemctl poweroff --no-wall
}
trap finish EXIT
stage(){ phase="$1"; say "BEGIN $phase"; }
stage preflight-root
test "$(id -u)" = 0
stage preflight-efi
test -d /sys/firmware/efi
stage preflight-nonce
test "$(cat /etc/fdy-fixture-nonce)" = fdy46445267839.1
# A container-derived filesystem and nested host CPUID can confuse guest
# virtualization heuristics. Record a bounded category; require independent
# actual KVM evidence via host QMP in the runner oracle instead.
stage preflight-virtualization
virt="$(systemd-detect-virt --vm 2>/dev/null || true)"
case "$virt" in kvm|qemu) say "VIRT $virt";; "") say "VIRT unavailable";; *) say "VIRT other";; esac
say "KERNEL $(uname -r)"
stage attachment
ro=/dev/disk/by-id/virtio-FDY_READONLY
rw=/dev/disk/by-id/virtio-FDY_CONTROL
for i in $(seq 1 30); do
  [[ -b "$ro" && -b "$rw" ]] && break
  sleep 1
done
test -b "$ro"; test -b "$rw"
test "$(readlink -f "$ro")" != "$(readlink -f "$rw")"
test "$(blockdev --getsize64 "$ro")" = 16777216
test "$(blockdev --getsize64 "$rw")" = 16777216
test "$(blockdev --getro "$ro")" = 1
test "$(blockdev --getro "$rw")" = 0
say "PASS exact-two-disk-contrast"
scratch="$(mktemp -d /run/fdy-ro.XXXXXX)"
mkdir "$scratch/mnt"
before="$(sha256sum "$ro" | cut -d' ' -f1)"
say "HASH_BEFORE $before"
stage filesystem
mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$ro" "$scratch/mnt"
mounted="$scratch/mnt"
test "$(cat "$mounted/marker.txt")" = synthetic-readonly-marker
findmnt -n -o OPTIONS --mountpoint "$mounted" | grep -Eq '(^|,)ro(,|$)'
if touch "$mounted/not-allowed" 2>"$scratch/mount-write.log"; then exit 1; fi
grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$scratch/mount-write.log"
umount "$mounted"
mounted=""
say "PASS filesystem-read-and-write-denial"
head -c 512 /dev/zero | tr '\000' P > "$scratch/attempt"
head -c 512 /dev/zero | tr '\000' C > "$scratch/control"
deny_block_write() {
  set +e
  timeout -k 5s 15s dd if="$scratch/attempt" of="$ro" bs=512 count=1 oflag=direct conv=notrunc,fsync status=none 2>"$scratch/denial.log"
  rc=$?
  set -e
  test "$rc" = 1
  grep -Eqi 'Read-only file system|Operation not permitted|Permission denied|Input/output error' "$scratch/denial.log"
}
stage direct-write
deny_block_write
say "PASS root-block-write-denial"
stage guest-policy-tamper
set +e
timeout -k 5s 10s blockdev --setrw "$ro" >"$scratch/setrw.log" 2>&1
rc=$?
set -e
test "$rc" = 0 || test "$rc" = 1
say "SETRW_RC $rc"
say "GUEST_RO_AFTER_SETRW $(blockdev --getro "$ro")"
# Even if the guest can alter its local flag, the external device must refuse writes.
deny_block_write
say "PASS root-write-denial-after-setrw"
stage writable-control
timeout -k 5s 15s dd if="$scratch/control" of="$rw" bs=512 count=1 oflag=direct conv=notrunc,fsync status=none
timeout -k 5s 15s dd if="$rw" of="$scratch/readback" bs=512 count=1 iflag=direct status=none
cmp "$scratch/control" "$scratch/readback"
say "PASS writable-control"
stage integrity
after="$(sha256sum "$ro" | cut -d' ' -f1)"
say "HASH_AFTER $after"
test "$before" = "$after"
say "PASS guest-full-byte-preservation"
stage complete

#!/bin/bash
# Generic synthetic fixture creation only, then read-only TC/VC filesystem parity.
# No VeraCrypt binary, hidden-volume writes, real media, or product authority.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
printf 'FDY_COMP_BOOT GUEST_ENTRY\n' >/dev/ttyS0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_COMP %s\n' "$*" >&3; }
stage(){ phase="$1"; say "BEGIN $phase"; }
phase=preflight
w=""
img=""
loop=""
mapper=fdy-tcrypt-parity
dev="/dev/mapper/$mapper"
mnt=""
close_fixture(){
  if [[ -n "$mnt" ]] && mountpoint -q "$mnt"; then timeout -k 5s 20s umount "$mnt" || return 1; fi
  if [[ -b "$dev" ]]; then timeout -k 5s 20s cryptsetup close "$mapper" || return 1; fi
  udevadm settle --timeout=15 || return 1
  test ! -e "$dev" || return 1
  if [[ -n "$loop" ]]; then
    [[ -n "$img" && "$(losetup -j "$img" | cut -d: -f1)" == "$loop" ]] || return 1
    timeout -k 5s 20s losetup -d "$loop" || return 1
    udevadm settle --timeout=15 || return 1
    test -z "$(losetup -j "$img")" || return 1
    loop=""
  fi
}
finish(){
  local rc=$? cr=0
  trap - EXIT
  set +e
  if [[ -n "$w" ]]; then
    close_fixture || cr=1
    if [[ "$cr" == 0 ]]; then rm -rf -- "$w" || cr=1; test ! -e "$w" || cr=1; fi
  fi
  if [[ "$rc" == 0 && "$cr" == 0 ]]; then say "PASS owned-cleanup"; say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup=$cr"; fi
  sync
  systemctl poweroff --no-wall
}
trap finish EXIT
stage preflight-root-efi
test "$(id -u)" = 0
test -d /sys/firmware/efi
test "$(cat /etc/fdy-fixture-nonce)" = fdy46445267839.1
for cmd in tcplay cryptsetup losetup mkfs.ntfs mkfs.exfat mount umount mountpoint findmnt blockdev python3 timeout modprobe; do
  stage "preflight-$cmd"
  command -v "$cmd" >/dev/null
done
stage preflight-no-veracrypt
if command -v veracrypt >/dev/null; then exit 1; fi
test -z "$(swapon --show --noheadings)"
test ! -e "$dev"
python3 -c 'import pexpect'
modprobe loop
modprobe dm_crypt
udevadm settle --timeout=15
say "PASS locked-preflight"
say "KERNEL $(uname -r)"
for p in tcplay cryptsetup-bin ntfs-3g exfatprogs python3-pexpect; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
w="$(mktemp -d /run/fdy-tcrypt-parity.XXXXXX)"
mnt="$w/mnt"
mkdir "$mnt"
# This is a fixed public synthetic passphrase, not a credential supplied by a user.
pw=public-format-fixture-2026
cat > "$w/create.py" <<'PY'
import sys, pexpect
loop, prf = sys.argv[1:]
assert loop.startswith("/dev/loop") and loop.removeprefix("/dev/loop").isdigit()
assert prf in ("SHA512", "SHA512-VC")
c = pexpect.spawn("tcplay", ["--create", "--device="+loop,
                    "--cipher=AES-256-XTS", "--pbkdf-prf="+prf,
                    "--insecure-erase"], encoding="utf-8", timeout=150, echo=False)
try:
    c.expect_exact("Passphrase: ")
    c.sendline("public-format-fixture-2026")
    c.expect_exact("Repeat passphrase: ")
    c.sendline("public-format-fixture-2026")
    c.expect_exact("(y/n) ")
    c.sendline("y")
    c.expect(pexpect.EOF)
    c.close()
    assert c.exitstatus == 0 and c.signalstatus is None
except Exception:
    c.close(force=True)
    raise SystemExit(1) from None
PY
for kind in tc vc; do
  opts=()
  prf=SHA512
  if [[ "$kind" == tc ]]; then opts+=(--disable-veracrypt); else prf=SHA512-VC; fi
  for fs in ntfs exfat; do
    s="$kind-$fs"
    stage "$s-construct"
    test ! -e "$dev"
    img="$w/$s.img"
    test ! -e "$img"
    truncate -s 64M "$img"
    loop="$(losetup --find --show "$img")"
    [[ "$loop" =~ ^/dev/loop[0-9]+$ ]]
    test "$(losetup -j "$img" | cut -d: -f1)" = "$loop"
    test "$(blockdev --getsize64 "$loop")" = 67108864
    test "$(blockdev --getro "$loop")" = 0
    timeout -k 5s 180s python3 "$w/create.py" "$loop" "$prf"
    stage "$s-format-fresh-fixture"
    printf '%s\n' "$pw" | timeout -k 5s 90s cryptsetup tcryptOpen -h sha512 -c aes "${opts[@]}" "$loop" "$mapper"
    udevadm settle --timeout=15
    test -b "$dev"
    test "$(blockdev --getro "$dev")" = 0
    if [[ "$fs" == ntfs ]]; then mkfs.ntfs -F -Q "$dev" >/dev/null 2>&1; driver=ntfs-3g; else mkfs.exfat "$dev" >/dev/null; driver=exfat; fi
    mount -t "$driver" "$dev" "$mnt"
    printf '%s-marker\n' "$s" > "$mnt/marker.txt"
    sync
    close_fixture
    before="$(sha256sum "$img" | cut -d' ' -f1)"
    say "DIGEST $s before $before"
    say "PASS $s-construct"
    stage "$s-credential-denial"
    loop="$(losetup --find --show --read-only "$img")"
    test "$(losetup -j "$img" | cut -d: -f1)" = "$loop"
    test "$(blockdev --getro "$loop")" = 1
    set +e
    printf '%s\n' wrong-public-fixture-password | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h sha512 -c aes "${opts[@]}" "$loop" "$mapper" >"$w/deny" 2>&1
    denied=$?
    set -e
    test "$denied" -eq 2
    grep -Eqi 'No device header detected|No key available|No header detected' "$w/deny"
    test ! -e "$dev"
    say "PASS $s-wrong-password"
    if [[ "$kind" == vc ]]; then
      stage "$s-truecrypt-only-denial"
      set +e
      printf '%s\n' "$pw" | timeout -k 5s 90s cryptsetup tcryptOpen --readonly --disable-veracrypt -h sha512 -c aes "$loop" "$mapper" >"$w/deny" 2>&1
      denied=$?
      set -e
      test "$denied" -eq 2
      grep -Eqi 'No device header detected|No key available|No header detected' "$w/deny"
      test ! -e "$dev"
      say "PASS $s-truecrypt-only-denied"
    fi
    stage "$s-readonly-open"
    printf '%s\n' "$pw" | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h sha512 -c aes "${opts[@]}" "$loop" "$mapper"
    udevadm settle --timeout=15
    test "$(blockdev --getro "$dev")" = 1
    test "$(blkid -p -o value -s TYPE "$dev")" = "$fs"
    mount -t "$driver" -o ro,nodev,nosuid,noexec "$dev" "$mnt"
    test "$(cat "$mnt/marker.txt")" = "$s-marker"
    findmnt -n -o OPTIONS --mountpoint "$mnt" | grep -Eq '(^|,)ro(,|$)'
    if touch "$mnt/forbidden" 2>/dev/null; then exit 1; fi
    if timeout -k 5s 10s dd if=/dev/zero of="$dev" bs=512 count=1 conv=notrunc status=none 2>"$w/deny"; then exit 1; fi
    grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$w/deny"
    close_fixture
    after="$(sha256sum "$img" | cut -d' ' -f1)"
    say "DIGEST $s after $after"
    test "$before" = "$after"
    say "PASS $s-readonly-mount-close"
    rm -- "$img"
    img=""
  done
done
unset pw
stage complete

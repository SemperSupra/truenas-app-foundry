#!/usr/bin/env bash
# Public upstream compatibility smoke. No host inventory, private inputs or product assertions.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
test -f /.dockerenv
test "$(id -u)" = 0
test -d /evidence
mode="$1"
w="$(mktemp -d /run/storage-smoke.XXXXXX)"
mapper="smoke-tcrypt-$$"
loop=""
vol=""
mnt="$w/mnt"
smb_pid=""
mkdir "$mnt"
cleanup() {
  rc=$?
  trap - EXIT
  set +e
  if [ -n "$smb_pid" ]; then
    # smbd is in its own session; its shutdown cannot signal the harness.
    kill "$smb_pid" 2>/dev/null
    for i in $(seq 1 30); do kill -0 "$smb_pid" 2>/dev/null || break; sleep .1; done
    if kill -0 "$smb_pid" 2>/dev/null; then kill -KILL "$smb_pid" 2>/dev/null; rc=1; fi
    wait "$smb_pid" 2>/dev/null
  fi
  if mountpoint -q "$mnt"; then umount "$mnt" || rc=1; fi
  if [ -n "$vol" ] && command -v veracrypt >/dev/null && [ -b /dev/mapper/veracrypt7 ]; then
    veracrypt --text --non-interactive --dismount "$vol" >/dev/null 2>&1 || rc=1
  fi
  if [ -b "/dev/mapper/$mapper" ]; then cryptsetup close "$mapper" >/dev/null 2>&1 || rc=1; fi
  if [ -n "$loop" ]; then losetup -d "$loop" || rc=1; fi
  if mountpoint -q "$mnt" || [ -b /dev/mapper/veracrypt7 ] || [ -b "/dev/mapper/$mapper" ]; then rc=1; fi
  if ! mountpoint -q "$mnt"; then rm -rf -- "$w"; fi
  if [ "$rc" = 0 ]; then echo CLEANUP_PASS >> /evidence/checks.txt; else echo FAILED_OR_INCOMPLETE >> /evidence/checks.txt; fi
  # Only named, deliberately nonsecret evidence files leave the fixture.
  for receipt in checks.txt kernel.txt os.txt packages.txt mode.txt upstream-archive.sha256 veracrypt-version.txt samba-version.txt; do
    if [ -f "/evidence/$receipt" ]; then chmod 0644 "/evidence/$receipt" || rc=1; fi
  done
  exit "$rc"
}
trap cleanup EXIT
record() { printf 'PASS %s\n' "$1" | tee -a /evidence/checks.txt; }
for receipt in checks.txt kernel.txt os.txt packages.txt mode.txt upstream-archive.sha256 veracrypt-version.txt samba-version.txt; do
  # Only public metadata; make readable before execution even on abrupt termination.
  (umask 022; : > "/evidence/$receipt")
  chmod 0644 "/evidence/$receipt"
done
uname -r > /evidence/kernel.txt
cat /etc/os-release > /evidence/os.txt
dpkg-query -W > /evidence/packages.txt
printf '%s\n' "$mode" > /evidence/mode.txt
if [ "$mode" = legacy ]; then
  test -c /dev/mapper/control
  sha256sum /opt/tcrypt-images.tar.xz > /evidence/upstream-archive.sha256
  tar -xJf /opt/tcrypt-images.tar.xz -C "$w" --no-same-owner
  # Use the upstream published fixture passwords; these are public test vectors only.
  for kind in tc vc; do
    img="$(find "$w/tcrypt-images" -maxdepth 1 -name "$kind"'_*-*-xts-aes-hidden' -type f | sort | head -n 1)"
    test -n "$img"
    hash="$(basename "$img" | cut -d- -f2)"
    before="$(sha256sum "$img" | cut -d' ' -f1)"
    loop="$(losetup --find --show --read-only "$img")"
    test "$(blockdev --getro "$loop")" = 1
    opts=()
    if [ "$kind" = tc ]; then opts+=(--disable-veracrypt); fi
    for variant in outer hidden; do
      hidden=()
      pw=aaaaaaaaaaaa
      expected=DEAD-BABE
      if [ "$variant" = hidden ]; then hidden+=(--tcrypt-hidden); pw=bbbbbbbbbbbb; expected=CAFE-BABE; fi
      printf '%s\n' "$pw" | cryptsetup tcryptOpen --readonly -h "$hash" -c aes "$loop" "$mapper" "${opts[@]}" "${hidden[@]}" >/dev/null
      test "$(blockdev --getro "/dev/mapper/$mapper")" = 1
      test "$(blkid -p -s UUID -o value "/dev/mapper/$mapper")" = "$expected"
      if dd if=/dev/zero of="/dev/mapper/$mapper" bs=512 count=1 conv=notrunc status=none 2>/dev/null; then exit 1; fi
      cryptsetup close "$mapper"
      test ! -e "/dev/mapper/$mapper"
      record "$kind-$variant-mapping-uuid-readonly-close"
    done
    losetup -d "$loop"; loop=""
    test "$(sha256sum "$img" | cut -d' ' -f1)" = "$before"
    record "$kind-full-byte-preservation"
  done
elif [[ "$mode" == vc-* ]]; then
  test -c /dev/mapper/control
  test ! -e /dev/mapper/veracrypt7
  veracrypt --version > /evidence/veracrypt-version.txt
  vol="$w/generated.hc"
  pw="$(openssl rand -hex 24)"
  # Only this newly generated fixture is writable during construction.
  printf '%s\n' "$pw" | veracrypt --text --non-interactive --stdin --create "$vol" --size=67108864 --volume-type=normal --encryption=AES --hash=sha512 --filesystem=none --pim=0 --keyfiles="" --random-source=/dev/urandom >/dev/null
  printf '%s\n' "$pw" | veracrypt --text --non-interactive --stdin --mount --slot=7 --filesystem=none --pim=0 --keyfiles="" "$vol" >/dev/null
  dev=/dev/mapper/veracrypt7
  test -b "$dev"
  if [ "$mode" = vc-ntfs ]; then mkfs.ntfs -F -Q "$dev" >/dev/null 2>&1; driver=ntfs-3g; else mkfs.exfat "$dev" >/dev/null; driver=exfat; fi
  mount -t "$driver" "$dev" "$mnt"
  printf '%s\n' synthetic-file-content > "$mnt/marker.txt"
  sync
  umount "$mnt"
  veracrypt --text --non-interactive --dismount "$vol" >/dev/null
  before="$(sha256sum "$vol" | cut -d' ' -f1)"
  loop="$(losetup --find --show --read-only "$vol")"
  test "$(blockdev --getro "$loop")" = 1
  # Map the same ciphertext through an independently read-only loop device.
  vol="$loop"
  printf '%s\n' "$pw" | veracrypt --text --non-interactive --stdin --mount --slot=7 --filesystem=none --mount-options=ro --pim=0 --keyfiles="" "$vol" >/dev/null
  unset pw
  test "$(blockdev --getro "$dev")" = 1
  mount -t "$driver" -o ro,nodev,nosuid,noexec "$dev" "$mnt"
  test "$(cat "$mnt/marker.txt")" = synthetic-file-content
  findmnt -n -o OPTIONS --mountpoint "$mnt" | grep -Eq '(^|,)ro(,|$)'
  if touch "$mnt/not-allowed" 2>/dev/null; then exit 1; fi
  if dd if=/dev/zero of="$dev" bs=512 count=1 conv=notrunc status=none 2>/dev/null; then exit 1; fi
  record "$mode-readonly-mount-and-write-denial"
  umount "$mnt"
  veracrypt --text --non-interactive --dismount "$vol" >/dev/null
  test ! -e "$dev"
  losetup -d "$loop"; loop=""; vol=""
  test "$(sha256sum "$w/generated.hc" | cut -d' ' -f1)" = "$before"
  record "$mode-closed-full-byte-preservation"
elif [ "$mode" = samba ]; then
  smbd --version > /evidence/samba-version.txt
  chmod 755 "$w"
  mkdir "$w/alpha" "$w/beta" "$w/private" "$w/state" "$w/cache" "$w/lock" "$w/pid" "$w/rpc"
  chmod 755 "$w/alpha" "$w/beta"
  printf '%s\n' alpha-marker > "$w/alpha/marker.txt"
  printf '%s\n' beta-marker > "$w/beta/marker.txt"
  chmod 644 "$w/alpha/marker.txt" "$w/beta/marker.txt"
  useradd -M -s /usr/sbin/nologin smoke_reader
  useradd -M -s /usr/sbin/nologin smoke_other
  cfg="$w/smb.conf"
  cat > "$cfg" <<EOF
[global]
  server role = standalone server
  security = user
  passdb backend = tdbsam:$w/private/passdb.tdb
  private dir = $w/private
  state directory = $w/state
  cache directory = $w/cache
  lock directory = $w/lock
  pid directory = $w/pid
  ncalrpc dir = $w/rpc
  log file = $w/smb.log
  interfaces = 127.0.0.1
  bind interfaces only = yes
  smb ports = 1445
  server min protocol = SMB3_00
  server smb encrypt = required
  map to guest = Never
  load printers = no
  disable spoolss = yes
  usershare max shares = 0
[alpha]
  path = $w/alpha
  valid users = smoke_reader
  read only = yes
  durable handles = no
[beta]
  path = $w/beta
  valid users = smoke_reader
  read only = yes
  durable handles = no
EOF
  testparm -s "$cfg" >/dev/null 2>&1
  for who in reader other; do
    pw="$(openssl rand -hex 24)"
    printf '%s\n%s\n' "$pw" "$pw" | smbpasswd -s -c "$cfg" -a "smoke_$who" >/dev/null
    printf 'username = smoke_%s\npassword = %s\n' "$who" "$pw" > "$w/$who.auth"
    unset pw
  done
  setsid smbd -F --no-process-group -s "$cfg" >/dev/null 2>&1 &
  smb_pid=$!
  for i in $(seq 1 30); do
    if smbclient //127.0.0.1/alpha -p 1445 -A "$w/reader.auth" --client-protection=encrypt -m SMB3 -c "get marker.txt $w/readback" >/dev/null 2>&1; then break; fi
    sleep 1
  done
  test "$(cat "$w/readback")" = alpha-marker
  record "smb-encrypted-positive-read"
  if smbclient //127.0.0.1/alpha -p 1445 -A "$w/other.auth" --client-protection=encrypt -m SMB3 -c ls > "$w/deny" 2>&1; then exit 1; fi
  grep -q NT_STATUS_ACCESS_DENIED "$w/deny"
  record "smb-wrong-user-denied"
  printf '%s\n' not-allowed > "$w/upload"
  smbclient //127.0.0.1/alpha -p 1445 -A "$w/reader.auth" --client-protection=encrypt -m SMB3 -c "put $w/upload forbidden.txt" > "$w/deny" 2>&1 || true
  grep -Eq 'NT_STATUS_(ACCESS_DENIED|MEDIA_WRITE_PROTECTED)' "$w/deny"
  test ! -e "$w/alpha/forbidden.txt"
  record "smb-write-denied"
  python3 /fixture/smb-session.py "$w" "$cfg"
  record "smb-existing-tree-revoked-and-other-share-available"
else
  exit 2
fi

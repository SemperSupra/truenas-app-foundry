#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_DESKTOP %s\n' "$*" >&3; }
phase=preflight
stage(){ phase="$1"; say "PHASE $phase"; }
w="$(mktemp -d /var/tmp/fdy-desktop.XXXXXX)"
mkdir "$w/data"
mapper=fdy-desktop; dev="/dev/mapper/$mapper"; loop=""; unit=""; cgroup=""; unit_owned=0
# Let systemd own the exact fixture's process lifetime, not a possibly
# zombie-only process group. Never force kill or stop a foreign service.
retire_smb(){
  [[ -n "$unit" ]] || return 0
  [[ "$unit_owned" = 1 && "$cgroup" = "/system.slice/$unit" ]] || { say "DIAG unit-identity-unproven"; return 1; }
  local state main listeners
  if ! timeout -k 5s 45s systemctl stop "$unit"; then say "DIAG unit-stop-failed"; return 1; fi
  state="$(systemctl show -p ActiveState --value "$unit")" || return 1
  main="$(systemctl show -p MainPID --value "$unit")" || return 1
  [[ "$state" = inactive && "$main" = 0 ]] || { say "DIAG unit-state-not-retired"; return 1; }
  if [[ -d "/sys/fs/cgroup$cgroup" ]]; then
    grep -Fxq 'populated 0' "/sys/fs/cgroup$cgroup/cgroup.events" || { say "DIAG unit-cgroup-populated"; return 1; }
  fi
  listeners="$(ss -H -ltn 'sport = :1445')" || { say "DIAG listener-observation-failed"; return 1; }
  [[ -z "$listeners" ]] || { say "DIAG listener-remains"; return 1; }
  say "PASS smbd-retired-listener-absent"
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  say "PHASE retire-smb"
  retire_smb || { say "DIAG smbd-retirement-not-proven"; cr=1; }
  # Never close a still-in-use mapping on an unproven retirement.
  if [[ "$cr" = 0 ]]; then
    say "PHASE unmount"
    if mountpoint -q "$w/data"; then timeout -k 5s 30s umount "$w/data" || cr=1; fi
    if mountpoint -q "$w/data"; then cr=1; fi
    if [[ "$cr" = 0 ]]; then say "PASS filesystem-unmounted"; fi
  fi
  if [[ "$cr" = 0 ]]; then
    say "PHASE close-mapper"
    if [[ -b "$dev" ]]; then timeout -k 5s 30s cryptsetup close "$mapper" || cr=1; fi
    if [[ -e "$dev" ]]; then cr=1; fi
    if [[ "$cr" = 0 ]]; then say "PASS mapper-closed"; fi
  fi
  if [[ "$cr" = 0 && -n "$loop" ]]; then
    say "PHASE retire-loop"
    # A successful query returning an empty string is affirmative absence.
    # Do not use ${remaining:-unknown}: that substitutes for the empty string.
    if ! losetup -d "$loop"; then
      say "DIAG loop-detach-failed"; cr=1
    else
      if ! timeout -k 2s 15s udevadm settle --timeout=12; then
        say "DIAG loop-udev-settle-failed"; cr=1
      fi
      remaining=unknown
      observed=0
      for attempt in {1..40}; do
        if ! remaining="$(losetup -j "$w/encrypted.img")"; then
          say "DIAG loop-association-query-failed"; cr=1; break
        fi
        if [[ -z "$remaining" ]]; then
          observed=1; break
        fi
        sleep .25
      done
      if [[ "$observed" != 1 ]]; then
        say "DIAG loop-association-remains"; cr=1
      fi
      # Re-observe with the backing file still present. An unsuccessful
      # command is never accepted as an empty successful result.
      if [[ "$cr" = 0 ]]; then
        if ! remaining="$(losetup -j "$w/encrypted.img")"; then
          say "DIAG loop-recheck-failed"; cr=1
        elif [[ -n "$remaining" ]]; then
          say "DIAG loop-reassociated"; cr=1
        fi
      fi
    fi
    if [[ "$cr" = 0 ]]; then say "PASS loop-retired"; fi
  fi
  if [[ "$cr" = 0 ]]; then rm -rf -- "$w" || cr=1; fi
  say "PHASE sync"
  timeout -k 5s 30s sync || cr=1
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then
    say "PASS owned-cleanup"
    say "RESULT PASS"
  else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  say "PHASE guest-poweroff"
  systemctl poweroff --no-wall
}
trap finish EXIT
stage packages
timeout -k 10s 180s apt-get update -qq
timeout -k 10s 480s apt-get install -y --no-install-recommends cryptsetup-bin e2fsprogs dmsetup samba smbclient python3
say "KERNEL $(uname -r)"
for p in cryptsetup-bin samba; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
stage mapping
modprobe loop; modprobe dm_crypt
truncate -s 256M "$w/encrypted.img"
head -c 32 /dev/urandom > "$w/key"
loop="$(losetup --find --show "$w/encrypted.img")"
cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
cryptsetup open --key-file "$w/key" "$loop" "$mapper"
mkfs.ext4 -q -F "$dev"
mount -t ext4 "$dev" "$w/data"
printf 'public synthetic encrypted share\n' > "$w/data/marker.txt"
chown -R 65534:65534 "$w/data"
chmod 755 "$w/data"; chmod 711 "$w"
stage publish
systemctl stop smbd nmbd || true
mkdir -p "$w/private" "$w/lock" "$w/state" "$w/cache" "$w/pid"
cat > "$w/smb.conf" <<EOF
[global]
server role = standalone server
interfaces = 10.0.2.15/24
bind interfaces only = yes
smb ports = 1445
server min protocol = SMB3_00
smb encrypt = required
map to guest = Never
private dir = $w/private
lock directory = $w/lock
state directory = $w/state
cache directory = $w/cache
pid directory = $w/pid
[fixture]
path = $w/data
valid users = nobody
read only = no
guest ok = no
[fixture_ro]
path = $w/data
valid users = nobody
read only = yes
guest ok = no
EOF
printf '%s\n' fixture-public-pass fixture-public-pass | smbpasswd -c "$w/smb.conf" -s -a nobody >/dev/null
stage smbd-unit-admission
test -f /sys/fs/cgroup/cgroup.controllers
unit="fdy-smb-$(basename "$w").service"
[[ "$unit" =~ ^fdy-smb-fdy-desktop\.[A-Za-z0-9]+\.service$ ]]
test "$(systemctl show -p LoadState --value "$unit")" = not-found
systemd-run --quiet --unit="$unit" --service-type=exec --property=KillMode=control-group \
  --property=TimeoutStopSec=30s --property=SendSIGKILL=no --property=Restart=no \
  /usr/sbin/smbd -F --no-process-group -s "$w/smb.conf"
cgroup="$(systemctl show -p ControlGroup --value "$unit")"
test "$cgroup" = "/system.slice/$unit"
test "$(systemctl show -p ActiveState --value "$unit")" = active
test "$(systemctl show -p KillMode --value "$unit")" = control-group
test "$(systemctl show -p SendSIGKILL --value "$unit")" = no
main="$(systemctl show -p MainPID --value "$unit")"
[[ "$main" =~ ^[1-9][0-9]*$ ]]
grep -Fxq "$main" "/sys/fs/cgroup$cgroup/cgroup.procs"
unit_owned=1
say "PASS smbd-owned-unit-active"
stage serve
python3 - "$w/data" <<'PY' >&3
import hashlib,pathlib,socket,sys,time
root=pathlib.Path(sys.argv[1])
for _ in range(60):
    try:
        with socket.create_connection(("10.0.2.15",1445),timeout=1): pass
        break
    except OSError: time.sleep(1)
else: raise RuntimeError("SMB did not become ready")
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("10.0.2.15",18081));s.listen(2);s.settimeout(360)
    print("FDY_DESKTOP READY encrypted-smb",flush=True)
    while True:
        c,_=s.accept()
        with c:
            c.settimeout(5);msg=c.recv(128).strip()
            if msg==b"PING": c.sendall(b"OK\n");continue
            if msg==b"DONE":
                data=hashlib.shake_256(b"native desktop public synthetic payload").digest(16*1024*1024)
                assert hashlib.sha256((root/"payload.bin").read_bytes()).digest()==hashlib.sha256(data).digest()
                assert not (root/"denied.txt").exists()
                print("FDY_DESKTOP PASS independent-server-payload-and-no-denied-file",flush=True)
                c.sendall(b"OK\n");break
            raise RuntimeError("unexpected control request")
PY

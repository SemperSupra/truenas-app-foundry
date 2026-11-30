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
mapper=fdy-desktop; dev="/dev/mapper/$mapper"; loop=""; pid=""
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; fi
  if mountpoint -q "$w/data"; then umount "$w/data" || cr=1; fi
  if [[ -b "$dev" ]]; then cryptsetup close "$mapper" || cr=1; fi
  if [[ -e "$dev" ]]; then cr=1; fi
  if [[ -n "$loop" ]]; then losetup -d "$loop" || cr=1; fi
  if [[ "$cr" = 0 ]]; then rm -rf "$w"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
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
smbd -F --no-process-group -s "$w/smb.conf" & pid=$!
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

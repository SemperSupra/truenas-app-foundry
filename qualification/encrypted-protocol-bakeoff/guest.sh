#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test "$(systemd-detect-virt)" = kvm || test "$(systemd-detect-virt)" = qemu
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_BAKE %s\n' "$*" >&3; printf 'FDY_BAKE %s\n' "$*"; }
phase=preflight
stage(){ phase="$1"; say "BEGIN $phase"; }
w="$(mktemp -d /var/tmp/fdy-bake.XXXXXX)"
mkdir "$w/seed" "$w/server" "$w/client"
mode=unknown
mapper=fdy-bake
dev="/dev/mapper/$mapper"
loop=""
pid=""
published=0
iqn=iqn.2026-01.example.fixture:storage
portal=127.0.0.1:3260
init=""
cleanup_publish(){
  local ok=0
  if mountpoint -q "$w/client"; then timeout -k 5s 20s umount "$w/client" || ok=1; fi
  if [[ "$published" = 1 ]]; then
    case "$mode" in
      iscsi)
        if iscsiadm -m session 2>/dev/null | grep -Fq "$iqn"; then
          timeout -k 5s 20s iscsiadm -m node -T "$iqn" -p "$portal" --logout >/dev/null || ok=1
        fi
        if iscsiadm -m session 2>/dev/null | grep -Fq "$iqn"; then ok=1; fi
        iscsiadm -m node -T "$iqn" -p "$portal" -o delete >/dev/null 2>&1 || true
        /usr/bin/python3 - "$iqn" <<'PY' || ok=1
import sys
from rtslib_fb import RTSRoot
r=RTSRoot()
for t in list(r.targets):
    if t.wwn==sys.argv[1]: t.delete()
for s in list(r.storage_objects):
    if s.name=="fdy_bake": s.delete()
assert not any(t.wwn==sys.argv[1] for t in r.targets)
assert not any(s.name=="fdy_bake" for s in r.storage_objects)
PY
        ;;
      smb)
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi
        ;;
      nfs)
        exportfs -u "127.0.0.1:$w/server" || ok=1
        rpc.nfsd 0 || ok=1
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi
        ;;
    esac
    published=0
  fi
  if mountpoint -q "$w/server"; then timeout -k 5s 20s umount "$w/server" || ok=1; fi
  return "$ok"
}
cleanup_mapping(){
  cleanup_publish || return 1
  if [[ -b "$dev" ]]; then timeout -k 5s 30s cryptsetup close "$mapper" || return 1; fi
  udevadm settle --timeout=15 || return 1
  [[ ! -e "$dev" ]] || return 1
  if [[ -n "$loop" ]]; then losetup -d "$loop" || return 1; loop=""; fi
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  cleanup_mapping; cr=$?
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$cr" = 0 ]]; then rm -rf -- "$w"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "PASS cleanup"; say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
mode="$(cat "$w/seed/mode")"; cp "$w/seed/workload.py" "$w/workload.py"; cp "$w/seed/tcrypt-images.tar.xz" "$w/"
umount "$w/seed"
say "KERNEL $(uname -r)"
stage packages
case "$mode" in
  iscsi) extra=(targetcli-fb open-iscsi);;
  smb) extra=(samba smbclient cifs-utils);;
  nfs) extra=(nfs-kernel-server nfs-common);;
  *) exit 2;;
esac
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 300s apt-get install -y --no-install-recommends cryptsetup-bin dmsetup e2fsprogs xz-utils python3 "${extra[@]}"
for p in cryptsetup-bin dmsetup "${extra[@]}"; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
modprobe loop
modprobe dm_crypt
case "$mode" in
 iscsi) modprobe target_core_mod; modprobe iscsi_target_mod; modprobe iscsi_tcp; systemctl start iscsid; init="$(sed -n 's/^InitiatorName=//p' /etc/iscsi/initiatorname.iscsi)"; test -n "$init";;
 smb) systemctl stop smbd nmbd || true; modprobe cifs;;
 nfs) systemctl stop nfs-kernel-server || true; modprobe nfsd; modprobe nfs; mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd;;
esac
# QEMU user network has no inbound port forwards. All target data endpoints bind loopback.
wait_port(){
  python3 - "$1" <<'PY'
import socket,sys,time
for _ in range(50):
    try:
        with socket.create_connection(("127.0.0.1",int(sys.argv[1])),timeout=.3): pass
        break
    except OSError: time.sleep(.2)
else: raise SystemExit(1)
PY
}
publish(){
  local ro="$1" fs="$2" opts=rw
  [[ "$ro" = 0 ]] || opts=ro
  published=1
  if [[ "$mode" = iscsi ]]; then
    /usr/bin/python3 - "$dev" "$iqn" "$init" "$ro" <<'PY'
import sys
from rtslib_fb import BlockStorageObject,FabricModule,Target,TPG,NetworkPortal,NodeACL,LUN,MappedLUN
dev,iqn,initiator,ro=sys.argv[1:]
b=BlockStorageObject("fdy_bake",dev,readonly=int(ro))
t=Target(FabricModule("iscsi"),iqn,mode="create")
g=TPG(t,1,mode="create")
g.set_attribute("generate_node_acls",0)
g.set_attribute("authentication",1)
l=LUN(g,0,b)
a=NodeACL(g,initiator,mode="create")
a.chap_userid="fixture"
a.chap_password="fixture-public-pass"
MappedLUN(a,0,l,write_protect=int(ro))
NetworkPortal(g,"127.0.0.1",3260,mode="create")
g.enable=True
PY
    iscsiadm -m node -T "$iqn" -p "$portal" -o new >/dev/null
    for setting in 'node.session.auth.authmethod CHAP' 'node.session.auth.username fixture' 'node.session.auth.password fixture-public-pass' 'node.session.initial_login_retry_max 0' 'node.conn[0].timeo.login_timeout 5'; do
      read -r k v <<<"$setting"
      iscsiadm -m node -T "$iqn" -p "$portal" -o update -n "$k" -v "$v"
    done
    timeout -k 5s 25s iscsiadm -m node -T "$iqn" -p "$portal" --login
    clientdev="/dev/disk/by-path/ip-$portal-iscsi-$iqn-lun-0"
    for n in {1..30}; do udevadm settle --timeout=5; [[ ! -b "$clientdev" ]] || break; sleep 1; done
    test -b "$clientdev"
    test "$(readlink -f "$clientdev")" != "$(readlink -f "$dev")"
    if [[ "$ro" = 1 ]]; then
      test "$(blockdev --getro "$clientdev")" = 1
      test "$(sha256sum "$clientdev" | cut -d' ' -f1)" = "$(sha256sum "$dev" | cut -d' ' -f1)"
    fi
    if [[ "$fs" = ext4 && "$ro" = 1 ]]; then opts=ro,noload; fi
    timeout -k 5s 20s mount -t "$fs" -o "$opts" "$clientdev" "$w/client"
  else
    mountopts="$opts"
    if [[ "$fs" = ext4 && "$ro" = 1 ]]; then mountopts=ro,noload; fi
    if [[ "$fs" = vfat ]]; then mountopts="$mountopts,uid=65534,gid=65534,umask=022"; fi
    timeout -k 5s 20s mount -t "$fs" -o "$mountopts" "$dev" "$w/server"
    if [[ "$ro" = 0 ]]; then chown 65534:65534 "$w/server"; chmod 755 "$w/server"; fi
    chmod 711 "$w"
    if [[ "$mode" = smb ]]; then
      mkdir -p "$w/smb-private" "$w/smb-lock" "$w/smb-state" "$w/smb-cache" "$w/smb-pid"
      yesno=no; [[ "$ro" = 0 ]] || yesno=yes
      cat >"$w/smb.conf" <<EOF
[global]
server role = standalone server
interfaces = 127.0.0.1
bind interfaces only = yes
smb ports = 1445
server min protocol = SMB3_00
smb encrypt = required
map to guest = Never
private dir = $w/smb-private
lock directory = $w/smb-lock
state directory = $w/smb-state
cache directory = $w/smb-cache
pid directory = $w/smb-pid
[fixture]
path = $w/server
valid users = nobody
read only = $yesno
guest ok = no
EOF
      printf '%s\n' fixture-public-pass fixture-public-pass | smbpasswd -c "$w/smb.conf" -s -a nobody >/dev/null
      smbd -F --no-process-group -s "$w/smb.conf" & pid=$!
      wait_port 1445
      printf 'username=nobody\npassword=fixture-public-pass\n' >"$w/credentials"
      timeout -k 5s 25s mount -t cifs //127.0.0.1/fixture "$w/client" -o "credentials=$w/credentials,port=1445,vers=3.1.1,seal,cache=none"
    else
      rpc.mountd -F -N 2 -N 3 & pid=$!
      exportfs -i -o "$opts,sync,fsid=0,no_subtree_check,all_squash,anonuid=65534,anongid=65534" "127.0.0.1:$w/server"
      rpc.nfsd -H 127.0.0.1 -N 2 -N 3 2
      wait_port 2049
      timeout -k 5s 25s mount -t nfs -o vers=4.2,proto=tcp,port=2049,actimeo=0,soft,timeo=20,retrans=2 127.0.0.1:/ "$w/client"
    fi
  fi
  mountpoint -q "$w/client"
}
deny_write(){
  set +e
  timeout -k 5s 15s bash -c 'printf denied > "$1/denied.txt"' _ "$w/client" 2>"$w/denial"
  ret=$?
  set -e
  test "$ret" -ne 0 && test "$ret" -ne 124 && test "$ret" -ne 137
  grep -Eqi 'read-only file system|permission denied|operation not permitted' "$w/denial"
  test ! -e "$w/client/denied.txt"
}
stage luks-rw
img="$w/luks.img"
truncate -s 128M "$img"
head -c 32 /dev/urandom >"$w/key"
loop="$(losetup --find --show "$img")"
cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
cryptsetup open --key-file "$w/key" "$loop" "$mapper"
mkfs.ext4 -q -F "$dev"
publish 0 ext4
elapsed="$(python3 "$w/workload.py" write "$w/client")"
say "METRIC luks_16MiB_write_fsync_verify_ns=$elapsed"
elapsed="$(python3 "$w/workload.py" read "$w/client")"
say "METRIC luks_16MiB_read_verify_ns=$elapsed"
say "PASS luks-rw-roundtrip"
cleanup_mapping
stage luks-ro
before="$(sha256sum "$img" | cut -d' ' -f1)"
loop="$(losetup --find --show --read-only "$img")"
cryptsetup open --readonly --key-file "$w/key" "$loop" "$mapper"
test "$(blockdev --getro "$dev")" = 1
publish 1 ext4
python3 "$w/workload.py" read "$w/client" >/dev/null
say "PASS luks-rw-persisted"
say "PASS luks-ro-read"
deny_write
say "PASS luks-ro-write-denied"
cleanup_mapping
test "$(sha256sum "$img" | cut -d' ' -f1)" = "$before"
say "PASS luks-ro-ciphertext-unchanged"
stage tcrypt-ro
echo "1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f  $w/tcrypt-images.tar.xz" | sha256sum -c -
tar -xJf "$w/tcrypt-images.tar.xz" -C "$w" --no-same-owner
img=""
for hash in sha512 sha256 ripemd160; do
  img="$(find "$w/tcrypt-images" -maxdepth 1 -type f -name "vc_*-$hash-xts-aes-hidden" | sort | head -n 1)"
  [[ -z "$img" ]] || break
done
test -n "$img"
say "VECTOR $(basename "$img")"
before="$(sha256sum "$img" | cut -d' ' -f1)"
loop="$(losetup --find --show --read-only "$img")"
printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h "$hash" -c aes "$loop" "$mapper" >/dev/null
test "$(blockdev --getro "$dev")" = 1
test "$(blkid -p -o value -s UUID "$dev")" = DEAD-BABE
fs="$(blkid -p -o value -s TYPE "$dev")"
case "$fs" in vfat|ext4) ;; *) exit 3;; esac
mountopts=ro; [[ "$fs" != ext4 ]] || mountopts=ro,noload
mount -t "$fs" -o "$mountopts" "$dev" "$w/server"
python3 "$w/workload.py" manifest "$w/server" > "$w/expected.json"
umount "$w/server"
publish 1 "$fs"
python3 "$w/workload.py" manifest "$w/client" > "$w/observed.json"
cmp "$w/expected.json" "$w/observed.json"
count="$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$w/observed.json")"
say "METRIC tcrypt_regular_files=$count"
say "PASS tcrypt-ro-access"
deny_write
say "PASS tcrypt-ro-write-denied"
cleanup_mapping
test "$(sha256sum "$img" | cut -d' ' -f1)" = "$before"
say "PASS tcrypt-ro-ciphertext-unchanged"

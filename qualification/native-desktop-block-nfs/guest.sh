#!/bin/bash
# Public synthetic disposable guest. No real media or external inbound link.
set -Eeuo pipefail
umask 077
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_NATIVE %s\n' "$*" >&3; }
stage(){ phase="$1"; say "PHASE $phase"; }
phase=preflight
w="$(mktemp -d /var/tmp/fdy-native.XXXXXX)"
mkdir "$w/data" "$w/seed"
mapper=fdy-native; dev="/dev/mapper/$mapper"; loop=""; mode=unknown; unit=""; nfs_owned=0; target_owned=0
addr=10.0.2.15; peer=10.0.2.2
retire_nfs(){
  [[ "$nfs_owned" = 1 ]] || return 1
  timeout 30s exportfs -u "$peer:$w/data" || return 1
  local exports
  exports="$(exportfs -v)" || return 1
  if grep -Fq "$w/data" <<<"$exports"; then return 1; fi
  timeout 30s rpc.nfsd 0 || return 1
  test "$(cat /proc/fs/nfsd/threads)" = 0 || return 1
  timeout 30s systemctl stop "$unit" || return 1
  test "$(systemctl show -p ActiveState --value "$unit")" = inactive || return 1
  if [[ -d "/sys/fs/cgroup/system.slice/$unit" ]]; then
    grep -Fxq 'populated 0' "/sys/fs/cgroup/system.slice/$unit/cgroup.events" || return 1
  fi
  local listeners
  listeners="$(ss -H -ltn 'sport = :2049')" || return 1
  test -z "$listeners" || return 1
  say "PASS nfs-export-and-workers-retired"
}
retire_target(){
  [[ "$target_owned" = 1 ]] || return 1
  /usr/bin/python3 - "$iqn" <<'PY' || return 1
import sys
from rtslib_fb import RTSRoot
r=RTSRoot()
targets=[t for t in r.targets if t.wwn==sys.argv[1]]
stores=[s for s in r.storage_objects if s.name=="fdy_native"]
assert len(targets)==len(stores)==1
# No force-removal of an active session.
assert not list(r.sessions)
targets[0].delete()
stores[0].delete()
assert not list(r.targets) and not list(r.storage_objects) and not list(r.sessions)
PY
  say "PASS iscsi-target-and-session-retired"
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  cr=0
  if [[ "$mode" = nfs && "$nfs_owned" = 1 ]]; then retire_nfs || cr=1
  elif [[ "$mode" = iscsi && "$target_owned" = 1 ]]; then retire_target || cr=1
  elif [[ "$mode" != unknown ]]; then cr=1
  fi
  if [[ "$cr" = 0 ]]; then
    if mountpoint -q "$w/data"; then timeout -k 5s 30s umount "$w/data" || cr=1; fi
    if mountpoint -q "$w/data"; then cr=1; fi
    if [[ "$cr" = 0 ]]; then say "PASS filesystem-unmounted-or-not-mounted"; fi
  fi
  if [[ "$cr" = 0 ]]; then
    if [[ -b "$dev" ]]; then timeout -k 5s 30s cryptsetup close "$mapper" || cr=1; fi
    if [[ -e "$dev" ]]; then cr=1; fi
    if [[ "$cr" = 0 ]]; then say "PASS mapper-closed"; fi
  fi
  if [[ "$cr" = 0 && -n "$loop" ]]; then
    losetup -d "$loop" || cr=1
    timeout -k 2s 15s udevadm settle --timeout=12 || cr=1
    observed=0
    for _ in {1..40}; do
      if ! remaining="$(losetup -j "$w/encrypted.img")"; then cr=1; break; fi
      if [[ -z "$remaining" ]]; then observed=1; break; fi
      sleep .25
    done
    [[ "$observed" = 1 ]] || cr=1
    if [[ "$cr" = 0 ]]; then
      if ! remaining="$(losetup -j "$w/encrypted.img")"; then cr=1
      elif [[ -n "$remaining" ]]; then cr=1; fi
    fi
    if [[ "$cr" = 0 ]]; then say "PASS loop-retired"; fi
  fi
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$cr" = 0 ]]; then rm -rf -- "$w" || cr=1; fi
  timeout -k 5s 30s sync || cr=1
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "PASS owned-cleanup"; say "RESULT PASS"
  else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  say "PHASE guest-poweroff"
  systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
mode="$(cat "$w/seed/mode")"
case "$mode" in
  nfs) extra=(nfs-kernel-server nfs-common);;
  iscsi) extra=(targetcli-fb); iqn="$(cat "$w/seed/target")"; initiator="$(cat "$w/seed/initiator")"; [[ "$iqn" =~ ^iqn\.2026-12\.example\.invalid:fdy[0-9]+$ && "$initiator" =~ ^iqn\.[a-zA-Z0-9.:-]+$ ]];;
  *) exit 2;;
esac
umount "$w/seed"
stage packages
timeout -k 10s 180s apt-get update -qq
timeout -k 10s 480s apt-get install -y --no-install-recommends cryptsetup-bin e2fsprogs dmsetup python3 iproute2 "${extra[@]}"
say "KERNEL $(uname -r)"
test "$(ip -4 -o addr show | awk '$4=="10.0.2.15/24"{n++}END{print n+0}')" = 1
stage synthetic-encrypted-backing
modprobe loop; modprobe dm_crypt
truncate -s 48M "$w/encrypted.img"
head -c 32 /dev/urandom > "$w/key"
loop="$(losetup --find --show "$w/encrypted.img")"
cryptsetup luksFormat --type luks2 --offset 32768 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
cryptsetup open --key-file "$w/key" "$loop" "$mapper"
test "$(blockdev --getsize64 "$dev")" = 33554432
if [[ "$mode" = nfs ]]; then
  stage nfs-publish
  mkfs.ext4 -q -F "$dev"
  mount -t ext4 "$dev" "$w/data"
  printf 'native synthetic NFS marker\n' > "$w/data/marker.txt"
  chown -R 65534:65534 "$w/data"; chmod 755 "$w/data"; chmod 711 "$w"
  systemctl stop nfs-kernel-server || true
  modprobe nfsd
  mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd
  test "$(cat /proc/fs/nfsd/threads)" = 0
  test -z "$(exportfs -v)"
  unit="fdy-nfs-$(basename "$w").service"
  test "$(systemctl show -p LoadState --value "$unit")" = not-found
  systemd-run --quiet --unit="$unit" --service-type=exec --property=KillMode=control-group --property=SendSIGKILL=no --property=TimeoutStopSec=20s /usr/sbin/rpc.mountd -F -N 3
  test "$(systemctl show -p ActiveState --value "$unit")" = active
  exportfs -i -o rw,sync,fsid=0,no_subtree_check,all_squash,anonuid=65534,anongid=65534,insecure,sec=sys "$peer:$w/data"
  rpc.nfsd -H "$addr" -N 3 2
  test "$(cat /proc/fs/nfsd/threads)" = 2
  nfs_owned=1
  say "PASS nfs-rw-export-active"
else
  stage iscsi-seal
  # Generated raw payload has no disk partition or filesystem signatures.
  /usr/bin/python3 - "$dev" <<'PY'
import hashlib,os,sys
data=b"\0"*4096+hashlib.shake_256(b"public native readonly LUN").digest(33554432-8192)+b"\0"*4096
with open(sys.argv[1],"wb",buffering=0) as f:
    assert f.write(data)==len(data)
    os.fsync(f.fileno())
PY
  sync; cryptsetup close "$mapper"
  sha256sum "$w/encrypted.img" | cut -d' ' -f1 > "$w/cipher.sha"
  cryptsetup open --readonly --key-file "$w/key" "$loop" "$mapper"
  test "$(blockdev --getro "$dev")" = 1
  sha256sum "$dev" | cut -d' ' -f1 > "$w/plain.sha"
  stage iscsi-publish
  modprobe target_core_mod; modprobe iscsi_target_mod
  /usr/bin/python3 - "$dev" "$iqn" "$initiator" "$addr" <<'PY'
import sys
from rtslib_fb import RTSRoot,BlockStorageObject,FabricModule,Target,TPG,NetworkPortal,NodeACL,LUN,MappedLUN
dev,iqn,initiator,addr=sys.argv[1:]
r=RTSRoot()
assert not list(r.targets) and not list(r.storage_objects)
b=BlockStorageObject("fdy_native",dev,readonly=True)
assert b.readonly
t=Target(FabricModule("iscsi"),iqn,mode="create")
g=TPG(t,1,mode="create")
g.set_attribute("generate_node_acls",0);g.set_attribute("authentication",1)
l=LUN(g,0,b);a=NodeACL(g,initiator,mode="create")
a.chap_userid="fixture";a.chap_password="fixture-public-pass"
m=MappedLUN(a,0,l,write_protect=1)
assert m.write_protect
NetworkPortal(g,addr,3260,mode="create");g.enable=True
assert g.enable
PY
  target_owned=1
  say "PASS iscsi-ro-mapper-backstore-lun-active"
fi
stage serve
/usr/bin/python3 - "$mode" "$w" "$dev" <<'PY' >&3
import hashlib,pathlib,socket,subprocess,sys,time
mode,work,dev=sys.argv[1:];w=pathlib.Path(work);root=w/"data"
def marker(x): print("FDY_NATIVE "+x,flush=True)
def nfs_policy(ro):
    text=subprocess.check_output(["exportfs","-v"],text=True)
    import re
    # exportfs -v may place the client/options on a continuation line.
    # Require exactly this owned export, peer and mutually exclusive mode.
    rows=re.findall(r"(?m)^"+re.escape(str(root))+r"\s+10\.0\.2\.2\(([^\r\n()]*)\)",text)
    assert len(rows)==1
    options=set(rows[0].split(","))
    assert ("ro" if ro else "rw") in options and ("rw" if ro else "ro") not in options
    assert {"sync","all_squash","sec=sys"} <= options
def fullhash(path):
    with open(path,"rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
ro=False
if mode=="nfs":nfs_policy(False)
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("10.0.2.15",18081));s.listen(2);s.settimeout(360)
    marker("READY "+mode)
    while True:
        c,_=s.accept()
        with c:
            c.settimeout(5)
            msg=c.makefile("rb").readline(64).strip()
            if msg==b"PING":c.sendall(b"OK\n");continue
            if msg==b"RO" and mode=="nfs" and not ro:
                expected=hashlib.shake_256(b"public native NFS payload").digest(8*1024*1024)
                assert (root/"payload.bin").read_bytes()==expected
                subprocess.run(["exportfs","-u","10.0.2.2:"+str(root)],check=True,timeout=30)
                subprocess.run(["exportfs","-i","-o","ro,sync,fsid=0,no_subtree_check,all_squash,anonuid=65534,anongid=65534,insecure,sec=sys","10.0.2.2:"+str(root)],check=True,timeout=30)
                nfs_policy(True);ro=True;marker("PASS nfs-server-ro-policy-observed");c.sendall(b"OK\n");continue
            if msg==b"DONE":
                if mode=="nfs":
                    assert ro and (root/"payload.bin").read_bytes()==hashlib.shake_256(b"public native NFS payload").digest(8*1024*1024)
                    assert not (root/"denied.txt").exists()
                    nfs_policy(True)
                else:
                    assert fullhash(dev)==(w/"plain.sha").read_text().strip()
                    assert fullhash(w/"encrypted.img")== (w/"cipher.sha").read_text().strip()
                    assert subprocess.check_output(["blockdev","--getro",dev],text=True).strip()=="1"
                marker("PASS independent-server-integrity")
                c.sendall(b"OK\n");break
            raise RuntimeError("unexpected control request")
PY

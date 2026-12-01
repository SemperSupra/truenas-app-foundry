#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_CONF %s\n' "$*" >&3; }
phase=preflight
stage(){ phase="$1"; say "BEGIN $phase"; }
w="$(mktemp -d /var/tmp/fdy-suite.XXXXXX)"
mkdir "$w/seed" "$w/data"
mapper=fdy-suite; dev="/dev/mapper/$mapper"; loop=""; pid=""; mode=unknown; published=0
iqn=iqn.2026-01.example.fixture:suite
cleanup(){
  local ok=0
  if [[ "$published" = 1 ]]; then
    case "$mode" in
      iscsi) /usr/bin/python3 - "$iqn" <<'PY' || ok=1
import sys
from rtslib_fb import RTSRoot
r=RTSRoot()
for t in list(r.targets):
    if t.wwn==sys.argv[1]: t.delete()
for s in list(r.storage_objects):
    if s.name=="fdy_suite":s.delete()
assert not any(t.wwn==sys.argv[1] for t in r.targets)
assert not any(s.name=="fdy_suite" for s in r.storage_objects)
PY
        ;;
      smb) if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi;;
      nfs) exportfs -u "127.0.0.1:$w/data" || ok=1; rpc.nfsd 0 || ok=1; if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi;;
    esac
    published=0
  fi
  if mountpoint -q "$w/data"; then timeout -k 5s 20s umount "$w/data" || ok=1; fi
  if [[ -b "$dev" ]]; then timeout -k 5s 30s cryptsetup close "$mapper" || ok=1; fi
  udevadm settle --timeout=15 || ok=1
  [[ ! -e "$dev" ]] || ok=1
  if [[ -n "$loop" ]]; then losetup -d "$loop" || ok=1; loop=""; fi
  return "$ok"
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  cleanup; cr=$?
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$cr" = 0 ]]; then say "PASS mapping-closed"; rm -rf "$w"; say "PASS suite-cleanup"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
mode="$(cat "$w/seed/mode")"; cp "$w/seed/probe.py" "$w/"
umount "$w/seed"
say "KERNEL $(uname -r)"
stage packages
case "$mode" in
  smb) extra=(samba smbclient samba-testsuite);;
  nfs) extra=(nfs-kernel-server nfs-common git build-essential libkrb5-dev python3-dev swig python3-gssapi python3-ply python3-standard-xdrlib python3-setuptools);;
  iscsi) extra=(targetcli-fb libiscsi-bin);;
  *) exit 2;;
esac
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 360s apt-get install -y --no-install-recommends cryptsetup-bin dmsetup e2fsprogs python3 "${extra[@]}"
for p in cryptsetup-bin dmsetup "${extra[@]}"; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
if [[ "$mode" = nfs ]]; then
  stage pynfs-fetch
  git init "$w/pynfs"
  git -C "$w/pynfs" remote add origin https://github.com/linux-nfs/pynfs.git
  timeout 90s git -C "$w/pynfs" fetch --depth=1 origin e315fb80532a0d304d5abc8b5cd2801c00a4fe4e
  git -C "$w/pynfs" checkout --detach FETCH_HEAD
  test "$(git -C "$w/pynfs" rev-parse HEAD)" = e315fb80532a0d304d5abc8b5cd2801c00a4fe4e
  stage pynfs-build
  # Only bounded classifications are exported, not raw stderr or environment.
  if ! (cd "$w/pynfs"; timeout 120s python3 setup.py build) > "$w/pynfs-build.log" 2>&1; then
    if grep -Fq "No module named" "$w/pynfs-build.log"; then say "DIAG pynfs-build missing-module"; elif grep -Eqi 'error:|failed' "$w/pynfs-build.log"; then say "DIAG pynfs-build compile-error"; else say "DIAG pynfs-build unclassified"; fi
    exit 1
  fi
  say "PASS pynfs-build"
fi
stage mapping
modprobe loop; modprobe dm_crypt
truncate -s 256M "$w/encrypted.img"
head -c 32 /dev/urandom > "$w/key"
loop="$(losetup --find --show "$w/encrypted.img")"
cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
cryptsetup open --key-file "$w/key" "$loop" "$mapper"
test -b "$dev"
say "PASS mapping-open"
if [[ "$mode" != iscsi ]]; then mkfs.ext4 -q -F "$dev"; mount -t ext4 "$dev" "$w/data"; chmod 711 "$w"; fi
stage publish
published=1
case "$mode" in
  smb)
    systemctl stop smbd nmbd || true
    useradd --system --no-create-home --shell /usr/sbin/nologin fixture
    chown fixture:fixture "$w/data"; chmod 755 "$w/data"
    mkdir -p "$w/private" "$w/lock" "$w/state" "$w/cache" "$w/pid"
    cat > "$w/smb.conf" <<EOF
[global]
server role = standalone server
interfaces = 127.0.0.1
bind interfaces only = yes
smb ports = 445
server min protocol = SMB2_02
smb encrypt = required
map to guest = Never
private dir = $w/private
lock directory = $w/lock
state directory = $w/state
cache directory = $w/cache
pid directory = $w/pid
[fixture]
path = $w/data
valid users = fixture
read only = no
guest ok = no
EOF
    printf '%s\n' fixture-public-pass fixture-public-pass | smbpasswd -c "$w/smb.conf" -s -a fixture >/dev/null
    # Keep daemon's kill(0,SIGTERM) away from the guest orchestrator.
    setsid smbd -F --no-process-group -s "$w/smb.conf" & pid=$!
    for n in {1..20}; do [[ "$(ps -o pgid= -p "$pid" | tr -d ' ')" = "$pid" ]] && break; sleep .1; done
    test "$(ps -o pgid= -p "$pid" | tr -d ' ')" = "$pid"
    test "$pid" != "$(ps -o pgid= -p $ | tr -d ' ')"
    for n in {1..20}; do if smbclient //127.0.0.1/fixture -U fixture%fixture-public-pass --client-protection=encrypt -c ls >/dev/null 2>&1; then break; fi; sleep 1; done
    smbclient //127.0.0.1/fixture -U fixture%fixture-public-pass --client-protection=encrypt -c ls >/dev/null
    ;;
  nfs)
    systemctl stop nfs-kernel-server || true
    modprobe nfsd
    mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd
    chmod 777 "$w/data"
    # Isolated AUTH_SYS test-only export; root_squash retained.
    exportfs -i -o rw,sync,fsid=0,no_subtree_check,root_squash,insecure "127.0.0.1:$w/data"
    rpc.mountd -F -N 3 & pid=$!
    rpc.nfsd -H 127.0.0.1 -N 3 2
    ;;
  iscsi)
    modprobe target_core_mod; modprobe iscsi_target_mod
    /usr/bin/python3 - "$dev" "$iqn" <<'PY'
import sys
from rtslib_fb import BlockStorageObject,FabricModule,Target,TPG,NetworkPortal,NodeACL,LUN,MappedLUN
dev,iqn=sys.argv[1:]
b=BlockStorageObject("fdy_suite",dev,readonly=False)
t=Target(FabricModule("iscsi"),iqn,mode="create")
g=TPG(t,1,mode="create");g.set_attribute("generate_node_acls",0);g.set_attribute("authentication",1)
l=LUN(g,0,b)
# Two suite identities only. This scratch raw LUN has no mounted filesystem.
for identity in ("client","client2"):
    a=NodeACL(g,"iqn.2026-01.example.fixture:"+identity,mode="create")
    a.chap_userid="fixture";a.chap_password="fixture-public-pass"
    MappedLUN(a,0,l,write_protect=0)
NetworkPortal(g,"127.0.0.1",3260,mode="create")
g.enable=True
PY
    ;;
esac
stage suites
python3 "$w/probe.py" "$mode" "$dev" "$w" >&3

#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec > /dev/ttyS1
say(){ printf 'FDY_MULTI %s\n' "$*"; }
phase=preflight
stage(){ phase="$1"; say "PHASE $phase"; }
w="$(mktemp -d /var/tmp/fdy-multi.XXXXXX)"
mkdir "$w/seed" "$w/data" "$w/code"
role=unknown; mode=unknown; nic=""; published=0; pid=""
declare -a loops=() maps=()
baseiqn=iqn.2026-01.example.fixture:multi
portal=192.0.2.1:3260
retire(){
  local ok=0
  if [[ "$role" != server ]]; then
    if mountpoint -q "$w/data"; then timeout -k 5s 20s umount "$w/data" || ok=1; fi
    if [[ "$mode" = iscsi ]]; then
      if iscsiadm -m session 2>/dev/null | grep -Fq "$baseiqn"; then timeout -k 5s 25s iscsiadm -m node -T "$baseiqn-$role" -p "$portal" --logout >/dev/null || ok=1; fi
      for n in a b; do iscsiadm -m node -T "$baseiqn-$n" -p "$portal" -o delete >/dev/null 2>&1 || true; done
      if iscsiadm -m session 2>/dev/null | grep -Fq "$baseiqn"; then ok=1; fi
    fi
  elif [[ "$published" = 1 ]]; then
    case "$mode" in
      iscsi) /usr/bin/python3 - "$baseiqn" <<'PY' || ok=1
import sys
from rtslib_fb import RTSRoot
r=RTSRoot()
for t in list(r.targets):
    if t.wwn in (sys.argv[1]+"-a",sys.argv[1]+"-b"):t.delete()
for s in list(r.storage_objects):
    if s.name in ("fdy_multi_a","fdy_multi_b"):s.delete()
assert not any(t.wwn.startswith(sys.argv[1]) for t in r.targets)
assert not any(s.name.startswith("fdy_multi_") for s in r.storage_objects)
PY
        ;;
      smb)
        if [[ -n "$pid" ]]; then kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi
        ;;
      nfs)
        for host in 192.0.2.2 192.0.2.3; do exportfs -u "$host:$w/data" || ok=1; done
        rpc.nfsd 0 || ok=1
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi
        ;;
    esac
    published=0
  fi
  if [[ "$role" = server ]] && mountpoint -q "$w/data"; then timeout -k 5s 20s umount "$w/data" || ok=1; fi
  return "$ok"
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  retire; cr=$?
  for m in "${maps[@]}"; do if [[ -b "/dev/mapper/$m" ]]; then timeout -k 5s 30s cryptsetup close "$m" || cr=1; fi; [[ ! -e "/dev/mapper/$m" ]] || cr=1; done
  for loop in "${loops[@]}"; do losetup -d "$loop" || cr=1; done
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$cr" = 0 && "$role" = server ]]; then say "PASS mapping-closed"; fi
  if [[ "$cr" = 0 ]]; then rm -rf "$w"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
role="$(cat "$w/seed/role")"; mode="$(cat "$w/seed/mode")"; cp "$w/seed"/{coord,telemetry}.py "$w/code/"
export FDY_LOCK_ONLY="$(cat "$w/seed/lock-only")"
case "$FDY_LOCK_ONLY:$mode" in 0:*|1:smb) ;; *) exit 2;; esac
umount "$w/seed"
chmod 711 "$w"; chmod 755 "$w/code"; chmod 644 "$w/code"/{coord,telemetry}.py
say "KERNEL $(uname -r)"
stage private-link
case "$role" in server) addr=192.0.2.1; mac=52:54:00:12:34:01;; a) addr=192.0.2.2; mac=52:54:00:12:34:02;; b) addr=192.0.2.3; mac=52:54:00:12:34:03;; *) exit 2;; esac
for f in /sys/class/net/*/address; do if [[ "$(cat "$f")" = "$mac" ]]; then nic="$(basename "$(dirname "$f")")"; fi; done
test -n "$nic"
ip link set "$nic" up; ip addr add "$addr/24" dev "$nic"
stage packages
case "$role:$mode" in
 server:iscsi) extra=(cryptsetup-bin dmsetup e2fsprogs targetcli-fb);;
 server:smb) extra=(cryptsetup-bin dmsetup e2fsprogs samba smbclient);;
 server:nfs) extra=(cryptsetup-bin dmsetup e2fsprogs nfs-kernel-server nfs-common);;
 a:iscsi|b:iscsi) extra=(open-iscsi e2fsprogs fio);;
 a:smb|b:smb) extra=(cifs-utils smbclient fio);;
 a:nfs|b:nfs) extra=(nfs-common fio);;
 *) exit 2;;
esac
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 360s apt-get install -y --no-install-recommends python3 "${extra[@]}"
for p in "${extra[@]}"; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
groupadd -g 20000 fdygroup
useradd -u 20001 -g 20000 -M -s /usr/sbin/nologin fdy_a
useradd -u 20002 -g 20000 -M -s /usr/sbin/nologin fdy_b
fixture(){
  local m="$1" size="$2" loop
  truncate -s "$size" "$w/$m.img"
  head -c 32 /dev/urandom > "$w/$m.key"
  loop="$(losetup --find --show "$w/$m.img")"; loops+=("$loop")
  cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/$m.key" "$loop"
  cryptsetup open --key-file "$w/$m.key" "$loop" "$m"; maps+=("$m")
  mkfs.ext4 -q -F "/dev/mapper/$m"
}
if [[ "$role" = server ]]; then
  stage construct
  modprobe loop; modprobe dm_crypt
  if [[ "$mode" = iscsi ]]; then
    fixture fdy-multi-a 512M; fixture fdy-multi-b 512M
    dev=/dev/mapper/fdy-multi-a,/dev/mapper/fdy-multi-b
  else
    fixture fdy-multi-shared 1G; dev=/dev/mapper/fdy-multi-shared
    mount -t ext4 "$dev" "$w/data"
    chmod 755 "$w/data"
    mkdir "$w/data"/{private-a,private-b,shared}
    for r in a b; do printf 'synthetic private %s\n' "$r" > "$w/data/private-$r/secret.txt"; chown -R "fdy_$r:fdygroup" "$w/data/private-$r"; chmod 700 "$w/data/private-$r"; chmod 600 "$w/data/private-$r/secret.txt"; done
    printf '0' > "$w/data/shared/lock.bin"; chgrp -R fdygroup "$w/data/shared"; chmod 2770 "$w/data/shared"; chmod 660 "$w/data/shared/lock.bin"
  fi
  stage publish
  published=1
  case "$mode" in
    iscsi)
      modprobe target_core_mod; modprobe iscsi_target_mod
      /usr/bin/python3 - "$baseiqn" <<'PY'
import sys
from rtslib_fb import BlockStorageObject,FabricModule,Target,TPG,NetworkPortal,NodeACL,LUN,MappedLUN
for r in ("a","b"):
    b=BlockStorageObject("fdy_multi_"+r,"/dev/mapper/fdy-multi-"+r)
    t=Target(FabricModule("iscsi"),sys.argv[1]+"-"+r,mode="create")
    g=TPG(t,1,mode="create");g.set_attribute("generate_node_acls",0);g.set_attribute("authentication",1)
    l=LUN(g,0,b);a=NodeACL(g,sys.argv[1]+"-initiator-"+r,mode="create")
    a.chap_userid="fixture-"+r;a.chap_password="public-fixture-"+r
    MappedLUN(a,0,l,write_protect=0)
    NetworkPortal(g,"192.0.2.1",3260,mode="create");g.enable=True
PY
      ;;
    smb)
      systemctl stop smbd nmbd || true
      mkdir -p "$w"/{private,lock,state,cache,pid}
      cat > "$w/smb.conf" <<EOF
[global]
server role = standalone server
interfaces = 192.0.2.1/24
bind interfaces only = yes
smb ports = 445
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
valid users = @fdygroup
read only = no
guest ok = no
EOF
      for r in a b; do printf '%s\n' "public-fixture-$r" "public-fixture-$r" | smbpasswd -c "$w/smb.conf" -s -a "fdy_$r" >/dev/null; done
      # Own session: daemon group shutdown must never terminate the guest orchestrator.
      setsid smbd -F --no-process-group -s "$w/smb.conf" & pid=$!
      for i in {1..30}; do if ss -ltn | grep -Fq '192.0.2.1:445'; then break; fi; sleep 1; done
      ss -ltn | grep -Fq '192.0.2.1:445'
      ;;
    nfs)
      systemctl stop nfs-kernel-server || true
      modprobe nfsd
      mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd
      for host in 192.0.2.2 192.0.2.3; do exportfs -i -o rw,sync,fsid=0,no_subtree_check,root_squash "$host:$w/data"; done
      setsid rpc.mountd -F -N 3 & pid=$!
      rpc.nfsd -H 192.0.2.1 -N 3 2
      ;;
  esac
  stage serve
  python3 "$w/code/coord.py" server "$role" "$mode" "$nic" "$dev" "$w"
  stage withdraw
  retire
  stage independent-verify
  if [[ "$mode" = iscsi ]]; then
    for r in a b; do mount -t ext4 "/dev/mapper/fdy-multi-$r" "$w/data"; python3 "$w/code/coord.py" verify "$r" "$mode" "$nic" - "$w"; umount "$w/data"; say "PASS server-integrity-$r"; done
  else
    mount -t ext4 "$dev" "$w/data"
    for r in a b; do python3 "$w/code/coord.py" verify "$r" "$mode" "$nic" - "$w"; say "PASS server-integrity-$r"; done
  fi
else
  stage wait-server
  python3 "$w/code/coord.py" ping "$role" "$mode" "$nic" - "$w"
  other=a; [[ "$role" != a ]] || other=b
  uid=20001; [[ "$role" != b ]] || uid=20002
  otheruid=20001; [[ "$other" != b ]] || otheruid=20002
  dev=-
  deny(){
    local pattern="$1"; shift; local rc
    set +e
    timeout -k 5s 20s "$@" > "$w/deny.log" 2>&1; rc=$?
    set -e
    test "$rc" -ne 0 && test "$rc" -ne 124 && test "$rc" -ne 137
    grep -Eqi "$pattern" "$w/deny.log"
  }
  stage authentication
  case "$mode" in
    smb)
      deny 'NT_STATUS_LOGON_FAILURE|NT_STATUS_WRONG_PASSWORD' smbclient //192.0.2.1/fixture -U "fdy_$role%bad-public-fixture" --client-protection=encrypt -c ls
      say "PASS wrong-password-denied"
      smbclient //192.0.2.1/fixture -U "fdy_$role%public-fixture-$role" --client-protection=encrypt -c "get private-$role/secret.txt $w/own.txt" >/dev/null
      grep -qx "synthetic private $role" "$w/own.txt"
      say "PASS identity-positive"
      deny 'NT_STATUS_ACCESS_DENIED' smbclient //192.0.2.1/fixture -U "fdy_$role%public-fixture-$role" --client-protection=encrypt -c "get private-$other/secret.txt $w/foreign.txt"
      test ! -s "$w/foreign.txt"
      say "PASS cross-private-denied"
      # Same credential independently works from the other actual VM.
      smbclient //192.0.2.1/fixture -U "fdy_$other%public-fixture-$other" --client-protection=encrypt -c "get private-$other/secret.txt $w/same.txt" >/dev/null
      grep -qx "synthetic private $other" "$w/same.txt"
      say "PASS same-identity-other-machine"
      printf 'username=fdy_%s\npassword=public-fixture-%s\n' "$role" "$role" > "$w/credentials"
      timeout -k 5s 25s mount -t cifs //192.0.2.1/fixture "$w/data" -o "credentials=$w/credentials,vers=3.1.1,seal,cache=none,nolease,forcemandatorylock,uid=$uid,gid=20000,nosharesock"
      ;;
    nfs)
      timeout -k 5s 25s mount -t nfs -o vers=4.2,proto=tcp,actimeo=0,soft,timeo=20,retrans=2 192.0.2.1:/ "$w/data"
      own="$(setpriv --reuid="$uid" --regid=20000 --clear-groups cat "$w/data/private-$role/secret.txt")"; test "$own" = "synthetic private $role"; say "PASS identity-positive"
      deny 'Permission denied' setpriv --reuid="$uid" --regid=20000 --clear-groups cat "$w/data/private-$other/secret.txt"; say "PASS cross-private-denied"
      deny 'Permission denied' cat "$w/data/private-$role/secret.txt"; say "PASS root-squash-denied"
      # A privileged client can assert another UID under AUTH_SYS. Demonstration, not a security pass.
      observed="$(setpriv --reuid="$otheruid" --regid=20000 --clear-groups cat "$w/data/private-$other/secret.txt")"
      test "$observed" = "synthetic private $other"; say "PASS authsys-uid-trust-demonstrated"
      ;;
    iscsi)
      modprobe iscsi_tcp
      systemctl stop iscsid.service iscsid.socket || true
      printf 'InitiatorName=%s-initiator-%s\n' "$baseiqn" "$role" > /etc/iscsi/initiatorname.iscsi
      systemctl start iscsid
      node(){
        local target="$1" secret="$2"
        iscsiadm -m node -T "$target" -p "$portal" -o new >/dev/null 2>&1 || true
        for setting in 'node.session.auth.authmethod CHAP' "node.session.auth.username fixture-$role" "node.session.auth.password $secret" 'node.session.initial_login_retry_max 0' 'node.conn[0].timeo.login_timeout 5'; do
          read -r k v <<< "$setting"; iscsiadm -m node -T "$target" -p "$portal" -o update -n "$k" -v "$v"
        done
      }
      node "$baseiqn-$role" bad-public-fixture
      deny 'authorization|authentication|non-retryable login failure' iscsiadm -m node -T "$baseiqn-$role" -p "$portal" --login
      say "PASS wrong-password-denied"
      node "$baseiqn-$other" "public-fixture-$role"
      deny 'authorization|authentication|non-retryable login failure|target not found' iscsiadm -m node -T "$baseiqn-$other" -p "$portal" --login
      test ! -e "/dev/disk/by-path/ip-$portal-iscsi-$baseiqn-$other-lun-0"
      say "PASS cross-private-denied"; say "PASS foreign-lun-denied"
      node "$baseiqn-$role" "public-fixture-$role"
      timeout -k 5s 25s iscsiadm -m node -T "$baseiqn-$role" -p "$portal" --login
      dev="/dev/disk/by-path/ip-$portal-iscsi-$baseiqn-$role-lun-0"
      for n in {1..30}; do udevadm settle --timeout=5; [[ ! -b "$dev" ]] || break; sleep 1; done
      test -b "$dev"; mount -t ext4 "$dev" "$w/data"; say "PASS identity-positive"
      ;;
  esac
  stage shared-load
  python3 "$w/code/coord.py" client "$role" "$mode" "$nic" "$dev" "$w"
  stage detach
  retire
  say "PASS client-detached"
  python3 "$w/code/coord.py" retired "$role" "$mode" "$nic" - "$w"
fi

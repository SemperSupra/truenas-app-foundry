#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
test -f /run/cloud-init/instance-data.json
test "$(id -u)" = 0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec > /dev/ttyS1
say(){ printf 'FDY_WIRE %s\n' "$*"; }
phase=preflight
stage(){ phase="$1"; say "PHASE $phase"; }
w="$(mktemp -d /var/tmp/fdy-load.XXXXXX)"
mkdir "$w/seed" "$w/data"
role=unknown; mode=unknown; nic=""; loop=""; pid=""
mapper=fdy-load; dev="/dev/mapper/$mapper"
iqn=iqn.2026-01.example.fixture:load
portal=192.0.2.1:3260
profile=unknown; serveraddr=192.0.2.1; clientaddr=192.0.2.2; dataaddr=""
init=iqn.2026-01.example.fixture:client
published=0
retire(){
  local ok=0
  if [[ "$role" = client ]] && mountpoint -q "$w/data"; then timeout -k 5s 20s umount "$w/data" || { say "PHASE client-unmount-failed"; ok=1; }; fi
  if [[ "$role" = client && "$mode" = iscsi ]]; then
    if iscsiadm -m session 2>/dev/null | grep -Fq "$iqn"; then timeout -k 5s 20s iscsiadm -m node -T "$iqn" -p "$portal" --logout >/dev/null || ok=1; fi
    iscsiadm -m node -T "$iqn" -p "$portal" -o delete >/dev/null 2>&1 || true
    if iscsiadm -m session 2>/dev/null | grep -Fq "$iqn"; then ok=1; fi
  fi
  if [[ "$role" = server && "$published" = 1 ]]; then
    case "$mode" in
      iscsi) /usr/bin/python3 - "$iqn" <<'PY' || ok=1
import sys
from rtslib_fb import RTSRoot
r=RTSRoot()
for t in list(r.targets):
    if t.wwn==sys.argv[1]: t.delete()
for s in list(r.storage_objects):
    if s.name=="fdy_load": s.delete()
assert not any(t.wwn==sys.argv[1] for t in r.targets)
assert not any(s.name=="fdy_load" for s in r.storage_objects)
PY
        ;;
      smb) if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi;;
      nfs)
        say "PHASE nfs-withdraw-export"
        exportfs -u "$clientaddr:$w/data" || { say "PHASE nfs-unexport-failed"; ok=1; }
        say "PHASE nfs-stop-server"
        rpc.nfsd 0 || { say "PHASE nfs-stop-failed"; ok=1; }
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; fi
        ;;
    esac
    published=0
  fi
  if [[ "$role" = server ]] && mountpoint -q "$w/data"; then
    say "PHASE server-unmount"
    timeout -k 5s 20s umount "$w/data" || { say "PHASE server-unmount-failed"; ok=1; }
  fi
  return "$ok"
}
finish(){
  rc=$?
  trap - EXIT
  set +e
  retire; cr=$?
  if [[ -b "$dev" ]]; then cryptsetup close "$mapper" || cr=1; fi
  if [[ -e "$dev" ]]; then cr=1; fi
  if [[ -n "$loop" ]]; then losetup -d "$loop" || cr=1; fi
  if mountpoint -q "$w/seed"; then umount "$w/seed" || cr=1; fi
  if [[ "$profile" = wg || "$profile" = wg-seal ]]; then ip link del fdywg 2>/dev/null || cr=1; fi
  if [[ "$profile" = esp ]]; then ip xfrm policy flush; ip xfrm state flush; fi
  if [[ "$cr" = 0 ]]; then rm -rf "$w"; fi
  if [[ "$rc" = 0 && "$cr" = 0 ]]; then say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup_rc=$cr"; fi
  sync; systemctl poweroff --no-wall
}
trap finish EXIT
mount -o ro /dev/disk/by-label/cidata "$w/seed" || mount -o ro /dev/disk/by-label/CIDATA "$w/seed"
role="$(cat "$w/seed/role")"; mode="$(cat "$w/seed/mode")"; profile="$(cat "$w/seed/profile")"; cp "$w/seed/"{measure.py,transport.sh} "$w/"
for f in local.key peer.pub esp-a esp-b; do if [[ -f "$w/seed/$f" ]]; then cp "$w/seed/$f" "$w/$f"; chmod 600 "$w/$f"; fi; done
umount "$w/seed"
say "KERNEL $(uname -r)"
stage private-link
case "$role" in server) addr=192.0.2.1; mac=52:54:00:12:34:01;; client) addr=192.0.2.2; mac=52:54:00:12:34:02;; *) exit 2;; esac
for f in /sys/class/net/*/address; do if [[ "$(cat "$f")" = "$mac" ]]; then nic="$(basename "$(dirname "$f")")"; fi; done
test -n "$nic"
ip link set "$nic" up
ip addr add "$addr/30" dev "$nic"
stage packages
case "$role:$mode" in
  server:iscsi) extra=(cryptsetup-bin dmsetup e2fsprogs targetcli-fb);;
  server:smb) extra=(cryptsetup-bin dmsetup e2fsprogs samba smbclient);;
  server:nfs) extra=(cryptsetup-bin dmsetup e2fsprogs nfs-kernel-server nfs-common);;
  client:iscsi) extra=(open-iscsi e2fsprogs fio);;
  client:smb) extra=(cifs-utils fio);;
  client:nfs) extra=(nfs-common fio);;
  *) exit 2;;
esac
timeout -k 10s 120s apt-get update -qq
timeout -k 10s 300s apt-get install -y --no-install-recommends python3 tcpdump ethtool iproute2 wireguard-tools "${extra[@]}"
for p in "${extra[@]}"; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
stage transport
source "$w/transport.sh"
export FDY_SERVER="$serveraddr" FDY_CLIENT="$clientaddr" FDY_PROFILE="$profile" FDY_MODE="$mode"
portal="$serveraddr:3260"
say "PASS transport-configured"
if [[ "$role" = server ]]; then
  stage construct
  modprobe loop; modprobe dm_crypt
  truncate -s 2G "$w/encrypted.img"
  head -c 32 /dev/urandom > "$w/key"
  loop="$(losetup --find --show "$w/encrypted.img")"
  cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/key" "$loop"
  cryptsetup open --key-file "$w/key" "$loop" "$mapper"
  mkfs.ext4 -q -F "$dev"
  if [[ "$mode" != iscsi ]]; then mount -t ext4 "$dev" "$w/data"; chown 65534:65534 "$w/data"; chmod 755 "$w/data"; chmod 711 "$w"; fi
  stage publish
  published=1
  case "$mode" in
    iscsi)
      modprobe target_core_mod; modprobe iscsi_target_mod
      /usr/bin/python3 - "$dev" "$iqn" "$init" "$serveraddr" <<'PY'
import sys
from rtslib_fb import BlockStorageObject,FabricModule,Target,TPG,NetworkPortal,NodeACL,LUN,MappedLUN
dev,iqn,initiator,address=sys.argv[1:]
b=BlockStorageObject("fdy_load",dev)
t=Target(FabricModule("iscsi"),iqn,mode="create")
g=TPG(t,1,mode="create")
g.set_attribute("generate_node_acls",0);g.set_attribute("authentication",1)
l=LUN(g,0,b);a=NodeACL(g,initiator,mode="create")
a.chap_userid="fixture";a.chap_password="fixture-public-pass"
MappedLUN(a,0,l,write_protect=0)
NetworkPortal(g,address,3260,mode="create")
g.enable=True
PY
      ;;
    smb)
      systemctl stop smbd nmbd || true
      mkdir -p "$w/smb-private" "$w/smb-lock" "$w/smb-state" "$w/smb-cache" "$w/smb-pid"
      enc=off; [[ "$profile" != native-seal && "$profile" != wg-seal ]] || enc=required
      bindaddr="$serveraddr"
      # Samba 4.22.11 source3/lib/interface.c rejects probed non-broadcast
      # interfaces. A specific non-network/non-broadcast IP/prefix instead
      # constructs the explicit descriptor. Never bind to wildcard or underlay.
      if [[ "$profile" = wg || "$profile" = wg-seal ]]; then
        stage smb-wireguard-bind
        test "$serveraddr" = 198.18.0.1
        ip -4 -o addr show dev fdywg | awk '{print $4}' | grep -Fxq "$serveraddr/30"
        bindaddr="$serveraddr/30"
      fi
      cat > "$w/smb.conf" <<EOF
[global]
server role = standalone server
interfaces = $bindaddr
bind interfaces only = yes
smb ports = 445
server min protocol = SMB3_00
server signing = mandatory
smb encrypt = $enc
map to guest = Never
private dir = $w/smb-private
lock directory = $w/smb-lock
state directory = $w/smb-state
cache directory = $w/smb-cache
pid directory = $w/smb-pid
[fixture]
path = $w/data
valid users = nobody
read only = no
guest ok = no
EOF
      printf '%s\n' fixture-public-pass fixture-public-pass | smbpasswd -c "$w/smb.conf" -s -a nobody >/dev/null
      setsid smbd -F --no-process-group -s "$w/smb.conf" & pid=$!
      for attempt in {1..20}; do [[ "$(ps -o pgid= -p "$pid" | tr -d ' ')" != "$pid" ]] || break; sleep .1; done
      test "$(ps -o pgid= -p "$pid" | tr -d ' ')" = "$pid"
      test "$(ps -o pgid= -p "$" | tr -d ' ')" != "$pid"
      say "PASS smbd-process-group-isolated"
      if [[ "$profile" = wg || "$profile" = wg-seal ]]; then
        stage smb-wireguard-listener
        for attempt in {1..30}; do
          listeners="$(ss -H -ltn 'sport = :445' | awk '{print $4}' | sort -u)"
          if [[ -n "$listeners" ]]; then break; fi
          kill -0 "$pid"; sleep .2
        done
        if [[ "$listeners" != "$serveraddr:445" ]]; then
          if [[ -z "$listeners" ]]; then say "DIAG smb-listener-absent"; else say "DIAG smb-listener-scope-mismatch"; fi
          exit 1
        fi
        say "PASS smb-tunnel-only-listener"
      fi
      ;;
    nfs)
      systemctl stop nfs-kernel-server || true
      modprobe nfsd
      mountpoint -q /proc/fs/nfsd || mount -t nfsd nfsd /proc/fs/nfsd
      stage nfs-export
      exportfs -i -o rw,sync,fsid=0,no_subtree_check,all_squash,anonuid=65534,anongid=65534 "$clientaddr:$w/data"
      stage nfs-daemons
      rpc.mountd -F -N 3 & pid=$!
      rpc.nfsd -H "$serveraddr" -N 3 2
      ;;
  esac
  stage serving
  python3 "$w/measure.py" server "$nic" "$dev" "$w/data"
  stage withdraw-server
  retire
  stage verify-server-remount
  mount -t ext4 "$dev" "$w/data"
  stage verify-server-hash
  python3 "$w/measure.py" verify "$nic" "$dev" "$w/data"
  say "PASS server-payload"
else
  stage wait-server
  python3 "$w/measure.py" ping "$nic" - "$w/data"
  stage attach
  clientdev=-
  case "$mode" in
    iscsi)
      modprobe iscsi_tcp
      systemctl stop iscsid.service iscsid.socket || true
      printf 'InitiatorName=%s\n' "$init" > /etc/iscsi/initiatorname.iscsi
      systemctl start iscsid
      iscsiadm -m node -T "$iqn" -p "$portal" -o new >/dev/null
      for setting in 'node.session.auth.authmethod CHAP' 'node.session.auth.username fixture' 'node.session.auth.password fixture-public-pass' 'node.session.initial_login_retry_max 0' 'node.conn[0].timeo.login_timeout 5'; do
        read -r k v <<< "$setting"
        iscsiadm -m node -T "$iqn" -p "$portal" -o update -n "$k" -v "$v"
      done
      timeout -k 5s 25s iscsiadm -m node -T "$iqn" -p "$portal" --login
      clientdev="/dev/disk/by-path/ip-$portal-iscsi-$iqn-lun-0"
      for n in {1..30}; do udevadm settle --timeout=5; [[ ! -b "$clientdev" ]] || break; sleep 1; done
      test -b "$clientdev"
      mount -t ext4 "$clientdev" "$w/data"
      ;;
    smb)
      securityopt=sign; [[ "$profile" != native-seal && "$profile" != wg-seal ]] || securityopt=seal
      printf 'username=nobody\npassword=fixture-public-pass\n' > "$w/credentials"
      set +e
      timeout -k 5s 25s mount -t cifs "//$serveraddr/fixture" "$w/data" -o "credentials=$w/credentials,vers=3.1.1,$securityopt,cache=none" >"$w/cifs-attach.log" 2>&1
      mount_rc=$?
      set -e
      if [[ "$mount_rc" != 0 ]]; then
        reason=unclassified
        if [[ "$mount_rc" = 124 || "$mount_rc" = 137 ]]; then reason=timeout
        elif grep -Eqi 'error\(111\)|connection refused' "$w/cifs-attach.log"; then reason=connection-refused
        elif grep -Eqi 'error\(113\)|no route to host|network is unreachable' "$w/cifs-attach.log"; then reason=route-unavailable
        elif grep -Eqi 'error\(13\)|permission denied|access denied' "$w/cifs-attach.log"; then reason=access-denied
        elif grep -Eqi 'error\(95\)|operation not supported|protocol not supported' "$w/cifs-attach.log"; then reason=protocol-unsupported
        elif grep -Eqi 'error\(22\)|invalid argument' "$w/cifs-attach.log"; then reason=invalid-argument
        fi
        say "DIAG smb-attach-$reason"
        exit "$mount_rc"
      fi
      if [[ "$profile" = wg || "$profile" = wg-seal ]]; then
        test "$(findmnt -n -o SOURCE --mountpoint "$w/data")" = "//$serveraddr/fixture"
        say "PASS smb-tunnel-mount"
      fi
      ;;
    nfs)
      timeout -k 5s 25s mount -t nfs -o vers=4.2,proto=tcp,actimeo=0,soft,timeo=20,retrans=2 "$serveraddr:/" "$w/data"
      ;;
  esac
  mountpoint -q "$w/data"
  stage workload
  python3 "$w/measure.py" client "$nic" "$clientdev" "$w/data"
  stage disconnect
  retire
  python3 "$w/measure.py" done "$nic" - "$w/data"
  say "PASS client-payload"
fi

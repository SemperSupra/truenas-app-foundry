#!/bin/bash
# Generic disposable Debian VM composition of stock crypto, filesystems and SMB.
# LUKS2 synthetic fixtures only; not TCRYPT/VC filesystem parity, product code or host barrier.
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
printf 'FDY_COMP_BOOT GUEST_ENTRY\n' >/dev/ttyS0
test -c /dev/ttyS1
stty -F /dev/ttyS1 raw -echo 115200
exec 3>/dev/ttyS1
say(){ printf 'FDY_COMP %s\n' "$*" >&3; }
phase=preflight
stage(){ phase="$1"; say "BEGIN $phase"; }
w=""
pid=""
declare -A loops=() owned_users=() owned_groups=() before=()
close_slot(){
  local s="$1"
  if mountpoint -q "$w/$s"; then timeout -k 5s 20s umount "$w/$s" || return 1; fi
  if [[ -b "/dev/mapper/fdycomp-$s" ]]; then timeout -k 5s 20s cryptsetup close "fdycomp-$s" || return 1; fi
  udevadm settle --timeout=15 || return 1
  [[ ! -e "/dev/mapper/fdycomp-$s" ]] || return 1
  if [[ -n "${loops[$s]:-}" ]]; then
    timeout -k 5s 20s losetup -d "${loops[$s]}" || return 1
    unset 'loops[$s]'
  fi
}
stop_smb(){
  if [[ -n "$pid" ]]; then
    kill -TERM -- "-$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do kill -0 -- "-$pid" 2>/dev/null || break; sleep .1; done
    if kill -0 -- "-$pid" 2>/dev/null; then kill -KILL -- "-$pid" 2>/dev/null || true; wait "$pid" || true; pid=""; return 1; fi
    wait "$pid" || true
    pid=""
  fi
}
finish(){
  local rc=$? cr=0
  trap - EXIT
  set +e
  stop_smb || cr=1
  if [[ -n "$w" ]]; then
    for s in alpha beta; do close_slot "$s" || cr=1; done
    for s in alpha beta; do
      if [[ -n "${before[$s]:-}" ]]; then
        [[ "$(sha256sum "$w/$s.img" | cut -d' ' -f1)" == "${before[$s]}" ]] || cr=1
      fi
    done
    for u in "${!owned_users[@]}"; do
      if [[ "$(id -u "$u" 2>/dev/null)" == "${owned_users[$u]}" && "$(id -g "$u" 2>/dev/null)" == "${owned_groups[$u]}" ]]; then
        userdel "$u" >/dev/null 2>&1 || cr=1
      else cr=1; fi
      if getent passwd "$u" >/dev/null; then cr=1; fi
      if getent group "$u" >/dev/null; then
        if [[ "$(getent group "$u" | cut -d: -f3)" == "${owned_groups[$u]}" ]]; then groupdel "$u" >/dev/null 2>&1 || cr=1; else cr=1; fi
      fi
      if getent group "$u" >/dev/null; then cr=1; fi
    done
    if [[ "$cr" == 0 ]]; then rm -rf -- "$w" || cr=1; test ! -e "$w" || cr=1; fi
  fi
  if [[ "$rc" == 0 && "$cr" == 0 ]]; then say "PASS owned-cleanup"; say "RESULT PASS"; else say "RESULT FAIL phase=$phase rc=$rc cleanup=$cr"; fi
  sync
  systemctl poweroff --no-wall
}
trap finish EXIT
stage preflight-root
test "$(id -u)" = 0
stage preflight-efi
test -d /sys/firmware/efi
stage preflight-nonce
test "$(cat /etc/fdy-fixture-nonce)" = fdy46445267839.1
for cmd in cryptsetup losetup mkfs.ntfs mkfs.exfat mount umount mountpoint findmnt blockdev smbd smbclient smbpasswd smbcontrol testparm python3 openssl useradd userdel groupdel getent setsid timeout modprobe; do
  stage "preflight-command-$cmd"
  command -v "$cmd" >/dev/null
done
stage preflight-no-veracrypt
if command -v veracrypt >/dev/null; then exit 1; fi
stage preflight-no-swap
test -z "$(swapon --show --noheadings)"
stage preflight-mappers
for s in alpha beta; do test ! -e "/dev/mapper/fdycomp-$s"; done
stage preflight-identities
for u in fdycomp_reader fdycomp_other; do
  if getent passwd "$u" >/dev/null || getent group "$u" >/dev/null; then exit 1; fi
done
stage preflight-smb-inactive
if systemctl is-active --quiet smbd; then exit 1; fi
stage preflight-loop
modprobe loop
stage preflight-dm-crypt
modprobe dm_crypt
say "PASS locked-preflight"
say "KERNEL $(uname -r)"
for p in cryptsetup-bin ntfs-3g exfatprogs samba smbclient; do say "PACKAGE $(dpkg-query -W "$p" | tr '\t' ' ')"; done
w="$(mktemp -d /run/fdy-composition.XXXXXX)"
chmod 755 "$w"
mkdir "$w/alpha" "$w/beta" "$w/private" "$w/state" "$w/cache" "$w/lock" "$w/pid" "$w/rpc"
for s in alpha beta; do
  stage "$s-construct"
  head -c 32 /dev/urandom > "$w/$s.key"
  truncate -s 64M "$w/$s.img"
  loops[$s]="$(losetup --find --show "$w/$s.img")"
  timeout -k 5s 60s cryptsetup luksFormat --type luks2 --pbkdf pbkdf2 --pbkdf-force-iterations 10000 --batch-mode --key-file "$w/$s.key" "${loops[$s]}"
  timeout -k 5s 60s cryptsetup open --key-file "$w/$s.key" "${loops[$s]}" "fdycomp-$s"
  udevadm settle --timeout=15
  d="/dev/mapper/fdycomp-$s"
  if [[ "$s" = alpha ]]; then mkfs.ntfs -F -Q "$d" >/dev/null 2>&1; driver=ntfs-3g; else mkfs.exfat "$d" >/dev/null; driver=exfat; fi
  mount -t "$driver" -o umask=022 "$d" "$w/$s"
  printf '%s-marker\n' "$s" > "$w/$s/marker.txt"
  sync
  close_slot "$s"
  before[$s]="$(sha256sum "$w/$s.img" | cut -d' ' -f1)"
  stage "$s-readonly-open"
  loops[$s]="$(losetup --find --show --read-only "$w/$s.img")"
  test "$(blockdev --getro "${loops[$s]}")" = 1
  timeout -k 5s 60s cryptsetup open --readonly --key-file "$w/$s.key" "${loops[$s]}" "fdycomp-$s"
  udevadm settle --timeout=15
  test "$(blockdev --getro "$d")" = 1
  mount -t "$driver" -o ro,nodev,nosuid,noexec,umask=022 "$d" "$w/$s"
  test "$(cat "$w/$s/marker.txt")" = "$s-marker"
  findmnt -n -o OPTIONS --mountpoint "$w/$s" | grep -Eq '(^|,)ro(,|$)'
  if touch "$w/$s/forbidden" 2>/dev/null; then exit 1; fi
  if timeout -k 5s 10s dd if=/dev/zero of="$d" bs=512 count=1 conv=notrunc status=none 2>"$w/deny"; then exit 1; fi
  grep -Eqi 'Read-only file system|Operation not permitted|Permission denied' "$w/deny"
  say "PASS $s-mapped-filesystem-readonly"
done
stage smb-start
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
  valid users = fdycomp_reader
  read only = yes
  durable handles = no
[beta]
  path = $w/beta
  valid users = fdycomp_reader
  read only = yes
  durable handles = no
EOF
testparm -s "$cfg" >/dev/null 2>&1
for who in reader other; do
  u="fdycomp_$who"
  useradd -U -M -s /usr/sbin/nologin "$u"
  owned_users[$u]="$(id -u "$u")"
  owned_groups[$u]="$(id -g "$u")"
  test "$(getent group "$u" | cut -d: -f3)" = "${owned_groups[$u]}"
  pw="$(openssl rand -hex 24)"
  printf '%s\n%s\n' "$pw" "$pw" | smbpasswd -s -c "$cfg" -a "$u" >/dev/null
  printf 'username = %s\npassword = %s\n' "$u" "$pw" > "$w/$who.auth"
  unset pw
done
setsid smbd -F --no-process-group -s "$cfg" >/dev/null 2>&1 &
pid=$!
client(){ local s="$1" who="$2"; shift 2; timeout -k 5s 15s smbclient "//127.0.0.1/$s" -p 1445 -A "$w/$who.auth" --client-protection=encrypt -m SMB3 -c "$*"; }
for _ in $(seq 1 30); do
  if client alpha reader "get marker.txt $w/alpha-read" >/dev/null 2>&1; then break; fi
  sleep 1
done
test "$(cat "$w/alpha-read")" = alpha-marker
client beta reader "get marker.txt $w/beta-read" >/dev/null 2>&1
test "$(cat "$w/beta-read")" = beta-marker
say "PASS smb-both-encrypted-reads"
if client alpha other ls >"$w/deny" 2>&1; then exit 1; fi
grep -q NT_STATUS_ACCESS_DENIED "$w/deny"
say "PASS smb-wrong-user-denied"
printf 'not-allowed\n' > "$w/upload"
client alpha reader "put $w/upload forbidden.txt" >"$w/deny" 2>&1 || true
grep -Eq 'NT_STATUS_(ACCESS_DENIED|MEDIA_WRITE_PROTECTED)' "$w/deny"
test ! -e "$w/alpha/forbidden.txt"
say "PASS smb-write-denied"
stage selective-revocation
cat > "$w/session.py" <<'PYSESSION'
"""Exercise two real SMB trees using the standard smbclient binary."""
import pathlib, subprocess, sys, time
w, cfg = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
def args(share):
    return ["smbclient", f"//127.0.0.1/{share}", "-p", "1445",
            "-t", "3", "-A", str(w/"reader.auth"), "--client-protection=encrypt", "-m", "SMB3"]
def command(share, cmd):
    return subprocess.run(args(share)+["-c",cmd], capture_output=True, text=True, timeout=15)
def wait_file(path, expected):
    for _ in range(100):
        if path.is_file() and path.read_text()==expected: return
        time.sleep(.1)
    raise AssertionError("positive SMB read did not complete")
def send(p, line):
    p.stdin.write(line+"\n"); p.stdin.flush()
with (w/"session.log").open("w") as log:
    p=subprocess.Popen(args("alpha"), stdin=subprocess.PIPE, stdout=log, stderr=log, text=True)
    try:
        send(p, f"get marker.txt {w/'session-before'}")
        wait_file(w/"session-before", "alpha-marker\n")
        # Deny new tree admission before revoking the existing tree.
        cfg.write_text(cfg.read_text().replace("[alpha]\n","[alpha]\n  available = no\n"))
        subprocess.run(["testparm","-s",str(cfg)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for msg in (["reload-config"],["close-share","alpha"]):
            subprocess.run(["smbcontrol","-s",str(cfg),"smbd"]+msg, check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            denied=command("alpha","ls")
            if denied.returncode and ("NT_STATUS_BAD_NETWORK_NAME" in denied.stdout+denied.stderr or
                                       "NT_STATUS_ACCESS_DENIED" in denied.stdout+denied.stderr): break
            time.sleep(.25)
        else: raise AssertionError("new tree admission not denied")
        if p.poll() is None:
            try:
                send(p, f"get marker.txt {w/'session-after'}")
                send(p, "quit")
            except BrokenPipeError: pass
        if p.stdin and not p.stdin.closed:
            p.stdin.close()
        p.wait(timeout=20)
        log.flush()
        transcript = (w/"session.log").read_text(errors="replace")
        assert not (w/"session-after").exists(), "existing tree read succeeded"
        assert p.returncode != 0 or any(code in transcript for code in (
            "NT_STATUS_NETWORK_NAME_DELETED", "NT_STATUS_BAD_NETWORK_NAME",
            "NT_STATUS_ACCESS_DENIED", "NT_STATUS_CONNECTION_DISCONNECTED",
            "NT_STATUS_USER_SESSION_DELETED", "NT_STATUS_INVALID_HANDLE",
            "NT_STATUS_CONNECTION_RESET", "NT_STATUS_CONNECTION_ABORTED",
        )), "existing session did not provide an explicit disconnect/denial"
        assert command("beta",f"get marker.txt {w/'beta-after'}").returncode==0
        assert (w/"beta-after").read_text()=="beta-marker\n"
    finally:
        if p.poll() is None:
            p.terminate()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill(); p.wait(timeout=5)
PYSESSION
timeout -k 5s 90s python3 "$w/session.py" "$w" "$cfg"
say "PASS smb-existing-tree-revoked-beta-live"
stage alpha-close
close_slot alpha
test "$(sha256sum "$w/alpha.img" | cut -d' ' -f1)" = "${before[alpha]}"
if client alpha reader ls >"$w/deny" 2>&1; then exit 1; fi
grep -Eq 'NT_STATUS_(BAD_NETWORK_NAME|ACCESS_DENIED)' "$w/deny"
client beta reader "get marker.txt $w/beta-post-close" >/dev/null 2>&1
test "$(cat "$w/beta-post-close")" = beta-marker
say "PASS alpha-closed-byte-exact-beta-live"
stage final-close
stop_smb
close_slot beta
test "$(sha256sum "$w/beta.img" | cut -d' ' -f1)" = "${before[beta]}"
say "PASS beta-closed-byte-exact"
stage complete

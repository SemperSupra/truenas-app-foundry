#!/bin/bash
set -Eeuo pipefail
umask 077
test "$GITHUB_ACTIONS" = true
test -c /dev/kvm
mode="$1"; out="$2"; lock_only="${3:-0}"
case "$lock_only:$mode" in 0:*|1:smb) ;; *) exit 2;; esac
case "$mode" in iscsi|smb|nfs) ;; *) exit 2;; esac
mkdir -p "$out"; out="$(realpath "$out")"
here="$(cd "$(dirname "$0")" && pwd)"
w="$(mktemp -d "$RUNNER_TEMP/storage-multihost.XXXXXX")"
suffix="$(printf '%s' "$GITHUB_RUN_ID" | tail -c 6)"
bridge="fdybr$suffix"
phase=preflight
stage(){ phase="$1"; printf "%s\n" "$phase" >> "$out/runner-phases.txt"; }
declare -a children=() created=()
finish(){
  rc=$?
  trap - EXIT
  set +e
  for role in server a b; do
    if [[ -f "$w/$role.pid" ]]; then
      pid="$(cat "$w/$role.pid")"
      if sudo -n test -r "/proc/$pid/cmdline" && sudo -n cat "/proc/$pid/cmdline" | tr '\0' ' ' | grep -Fq "file=$w/$role.qcow2,"; then sudo -n kill -TERM "$pid"; fi
    fi
    if [[ -f "$w/$role.receipt" ]]; then tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_MULTI (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|EVENT) ' > "$out/$role.txt" || true; fi
  done
  for pid in "${children[@]}"; do wait "$pid" 2>/dev/null; done
  cleanup_ok=1
  for ((i=${#created[@]}-1;i>=0;i--)); do link="${created[i]}"; sudo -n ip link delete "$link" || cleanup_ok=0; done
  if [[ -d "/sys/class/net/$bridge" ]]; then cleanup_ok=0; fi
  printf 'runner_cleanup=%s\n' "$cleanup_ok" > "$out/runner-cleanup.txt"
  printf 'runner_exit=%s phase=%s\n' "$rc" "$phase" > "$out/runner-status.txt"
  rm -rf "$w"
  [[ "$rc" = 0 && "$cleanup_ok" = 1 ]] || exit 1
}
trap finish EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
curl -fsSL --retry 3 "$base" -o "$w/base.qcow2"
test "$(openssl dgst -sha512 -binary "$w/base.qcow2" | base64 -w0 | tr -d '=')" = '9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
sha256sum "$w/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
# Run-owned isolated Ethernet switch; no uplink, address, NAT or production network.
stage bridge-create
test ! -e "/sys/class/net/$bridge"
sudo -n ip link add "$bridge" type bridge
created+=("$bridge")
sudo -n ip link set "$bridge" up
for role in server a b; do
  tap="fdy$role$suffix"
  stage "tap-create-$role"
  test "$tap" != "$bridge" && test "${#tap}" -le 15
  test ! -e "/sys/class/net/$tap"
  sudo -n ip tuntap add dev "$tap" mode tap
  created+=("$tap")
  sudo -n ip link set "$tap" master "$bridge"
  sudo -n ip link set "$tap" up
  stage "image-create-$role"
  qemu-img convert -f qcow2 -O qcow2 "$w/base.qcow2" "$w/$role.qcow2"
  qemu-img resize "$w/$role.qcow2" 6G
  mkdir "$w/$role.seed"
  cp "$here/guest.sh" "$w/$role.seed/user-data"
  cp "$here"/{coord,telemetry}.py "$w/$role.seed/"
  printf '%s\n' "$role" > "$w/$role.seed/role"
  printf '%s\n' "$mode" > "$w/$role.seed/mode"
  printf '%s\n' "$lock_only" > "$w/$role.seed/lock-only"
  printf 'instance-id: fdy-multi-%s-%s\nlocal-hostname: fdy-multi-%s\n' "$GITHUB_RUN_ID" "$role" "$role" > "$w/$role.seed/meta-data"
  xorriso -as mkisofs -quiet -V cidata -J -R -o "$w/$role.iso" "$w/$role.seed"
  touch "$w/$role.receipt"
done
stage bridge-admission
test "$(ls "/sys/class/net/$bridge/brif" | wc -l)" = 3
for role in server a b; do test -e "/sys/class/net/$bridge/brif/fdy$role$suffix"; done
stage launch-three-guests
launch(){
  role="$1"; mac="$2"; cpu="$3"; mem="$4"
  timeout -k 15s 1200s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp "$cpu" -m "$mem" \
    -drive "file=$w/$role.qcow2,format=qcow2,if=virtio,cache=none" \
    -drive "file=$w/$role.iso,format=raw,media=cdrom,readonly=on" \
    -nic user,model=virtio-net-pci -netdev "tap,id=bench,ifname=fdy$role$suffix,script=no,downscript=no" \
    -device "virtio-net-pci,netdev=bench,mac=$mac" -display none -monitor none \
    -serial "file:$w/$role.serial" -serial "file:$w/$role.receipt" -pidfile "$w/$role.pid" -no-reboot
}
launch server 52:54:00:12:34:01 2 2048 & children+=("$!")
launch a 52:54:00:12:34:02 1 1536 & children+=("$!")
launch b 52:54:00:12:34:03 1 1536 & children+=("$!")
set +e
r=()
for pid in "${children[@]}"; do wait "$pid"; r+=("$?"); done
set -e
children=()
for role in server a b; do tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_MULTI (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|EVENT) ' > "$out/$role.txt" || true; done
stage adjudicate-receipts
python3 - "$out" "$mode" "$lock_only" "${r[@]}" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);mode=sys.argv[2];lock_only=sys.argv[3]=="1";roles={}
expected_server={"client-overlap-1","client-overlap-2","client-overlap-4","server-integrity-a","server-integrity-b","mapping-closed"}
if lock_only:expected_server-={"client-overlap-1","client-overlap-2","client-overlap-4"}
expected_client={"identity-positive","cross-private-denied","client-integrity","client-detached"}
if mode=="smb":expected_client|={"wrong-password-denied","lock-tested","same-identity-other-machine"}
elif mode=="nfs":expected_client|={"root-squash-denied","lock-tested","authsys-uid-trust-demonstrated"}
else:expected_client|={"wrong-password-denied","foreign-lun-denied"}
for role in ("server","a","b"):
    lines=(d/f"{role}.txt").read_text().splitlines()
    checks={x.removeprefix("FDY_MULTI PASS ") for x in lines if x.startswith("FDY_MULTI PASS ")}
    metrics=[json.loads(x.removeprefix("FDY_MULTI METRIC ")) for x in lines if x.startswith("FDY_MULTI METRIC ")]
    events=[json.loads(x.removeprefix("FDY_MULTI EVENT ")) for x in lines if x.startswith("FDY_MULTI EVENT ")]
    expected=expected_server if role=="server" else expected_client
    scenarios={m["scenario"] for m in metrics if m.get("point")=="after"}
    required={"parallel-1","parallel-2","parallel-4"}|({"single-1"} if role in ("server","a") else set())
    if lock_only:required=set()
    ok="FDY_MULTI RESULT PASS" in lines and expected<=checks and required<=scenarios
    roles[role]={"passed":ok,"checks":sorted(checks),"missing":sorted(expected-checks),"missing_samples":sorted(required-scenarios),"metrics":metrics,"events":events,"last_phase":next((x for x in reversed(lines) if x.startswith("FDY_MULTI PHASE ")),None)}
ok=all(int(x)==0 for x in sys.argv[4:]) and all(x["passed"] for x in roles.values())
if lock_only:
    census=[x for x in roles["server"]["events"] if x.get("kind")=="server-lock-census"]
    wanted=[("a","lock-held",1),("b","lock-conflict",1),("a","lock-released",0),("b","lock-acquired",1),("b","lock-final-released",0)]
    census_ok=len(census)==len(wanted) and all(x.get("role")==role and x.get("stage")==stage and x.get("status_rc")==0 and x.get("count")==n and x.get("matching_range")==n for x,(role,stage,n) in zip(census,wanted))
    roles["server"]["census_passed"]=census_ok
    ok=ok and census_ok
receipt={"protocol":mode,"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED","scope":"three independent Debian VMs, synthetic SMB byte-range server census only; no fio load; not product or HIL" if lock_only else "three independent Debian VMs, synthetic encrypted media; NFS AUTH_SYS trust explicitly not strong auth; distinct iSCSI LUNs; buffered fio load, not product or HIL","roles":roles}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps({k:{a:b for a,b in v.items() if a!="metrics"} for k,v in roles.items()},indent=2))
sys.exit(0 if ok else 1)
PY

#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
mode="$1"; out="$2"
case "$mode" in iscsi|smb|nfs) ;; *) exit 2;; esac
mkdir -p "$out"
out="$(realpath "$out")"
here="$(cd "$(dirname "$0")" && pwd)"
w="$(mktemp -d "$RUNNER_TEMP/dual-storage.XXXXXX")"
sp= cp=
finish(){
  rc=$?
  trap - EXIT
  set +e
  for role in server client; do
    if [[ -f "$w/$role.pid" ]]; then
      pid="$(cat "$w/$role.pid")"
      # Only kill the exact QEMU process owning this run's image.
      if sudo -n test -r "/proc/$pid/cmdline" && sudo -n cat "/proc/$pid/cmdline" | tr '\0' ' ' | grep -Fq "file=$w/$role.qcow2,"; then sudo -n kill -TERM "$pid"; fi
    fi
    if [[ -f "$w/$role.receipt" ]]; then
      tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_DRAIN (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|EVENT) ' > "$out/$role.txt" || true
    fi
  done
  [[ -z "$sp" ]] || wait "$sp" 2>/dev/null
  [[ -z "$cp" ]] || wait "$cp" 2>/dev/null
  rm -rf "$w"
  exit "$rc"
}
trap finish EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
expected='9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
curl -fsSL --retry 3 "$base" -o "$w/base.qcow2"
test "$(openssl dgst -sha512 -binary "$w/base.qcow2" | base64 -w0 | tr -d '=')" = "$expected"
sha256sum "$w/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
for role in server client; do
  qemu-img convert -f qcow2 -O qcow2 "$w/base.qcow2" "$w/$role.qcow2"
  qemu-img resize "$w/$role.qcow2" 7G
  mkdir "$w/$role.seed"
  cp "$here/guest.sh" "$w/$role.seed/user-data"
  cp "$here/measure.py" "$w/$role.seed/"
  printf '%s\n' "$role" > "$w/$role.seed/role"
  printf '%s\n' "$mode" > "$w/$role.seed/mode"
  printf 'instance-id: fdy-load-%s-%s\nlocal-hostname: fdy-load-%s\n' "$GITHUB_RUN_ID" "$role" "$role" > "$w/$role.seed/meta-data"
  xorriso -as mkisofs -quiet -V cidata -J -R -o "$w/$role.iso" "$w/$role.seed"
  touch "$w/$role.receipt"
done
launch(){
  role="$1"; link="$2"; mac="$3"
  timeout -k 15s 1080s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
    -drive "file=$w/$role.qcow2,format=qcow2,if=virtio,cache=none" \
    -drive "file=$w/$role.iso,format=raw,media=cdrom,readonly=on" \
    -nic user,model=virtio-net-pci -netdev "socket,id=bench,$link" \
    -device "virtio-net-pci,netdev=bench,mac=$mac" -display none -monitor none \
    -serial "file:$w/$role.serial" -serial "file:$w/$role.receipt" -pidfile "$w/$role.pid" -no-reboot
}
# Private point-to-point Ethernet via host loopback only; no external storage forwarding.
launch server listen=127.0.0.1:38276 52:54:00:12:34:01 & sp=$!
for n in {1..100}; do [[ ! -s "$w/server.pid" ]] || break; kill -0 "$sp"; sleep .2; done
test -s "$w/server.pid"
launch client connect=127.0.0.1:38276 52:54:00:12:34:02 & cp=$!
set +e
wait "$cp"; c=$?; cp=
wait "$sp"; s=$?; sp=
set -e
printf 'server_exit=%s\nclient_exit=%s\n' "$s" "$c" > "$out/exits.txt"
for role in server client; do tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_DRAIN (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|EVENT) ' > "$out/$role.txt" || true; done
python3 - "$out" "$mode" "$s" "$c" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);r={}
required={"server":{"busy-close-refused","fence-observed","new-access-denied","server-payload","mapping-closed"},"client":{"baseline-committed","outage-observed","new-access-refused","existing-session-drained","client-payload"}}
for role in ("server","client"):
    lines=(d/f"{role}.txt").read_text().splitlines()
    markers={x.removeprefix("FDY_DRAIN PASS ") for x in lines if x.startswith("FDY_DRAIN PASS ")}
    metrics=[json.loads(x.removeprefix("FDY_DRAIN METRIC ")) for x in lines if x.startswith("FDY_DRAIN METRIC ")]
    missing=required[role]-markers
    r[role]={"passed":"FDY_DRAIN RESULT PASS" in lines and not missing,"missing":sorted(missing),"markers":sorted(markers),"metrics":metrics,"last_phase":next((x for x in reversed(lines) if x.startswith("FDY_DRAIN PHASE ")),None)}
    names={x.get("scenario") for x in metrics}
    r[role]["passed"] &= ({"busy-close","fence","pending-write-reconciliation"} if role=="server" else {"active-write-outage","fenced-session-drain"})<=names
ok=all(int(x)==0 for x in sys.argv[3:]) and all(x["passed"] for x in r.values())
receipt={"protocol":sys.argv[2],"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED","scope":"two disposable Linux guests, client egress blackout during write, kernel busy-close refusal, new TCP connection fence and cooperative drain; not HLIB grant revocation or integrated product qualification","roles":r}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2));sys.exit(0 if ok else 1)
PY

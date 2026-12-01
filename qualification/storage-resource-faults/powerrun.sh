#!/bin/bash
set -Eeuo pipefail
umask 077
test "$GITHUB_ACTIONS" = true
test -c /dev/kvm
out="$1"; mkdir -p "$out"; out="$(realpath "$out")"
here="$(cd "$(dirname "$0")" && pwd)"
w="$(mktemp -d "$RUNNER_TEMP/storage-power.XXXXXX")"
child=""
phase=preflight
finish(){
  rc=$?
  trap - EXIT
  set +e
  if [[ -n "$child" ]]; then
    # QMP quit only on the private, run-owned UNIX socket.
    if [[ -S "$w/qmp.sock" ]]; then sudo -n python3 "$here/qmp.py" "$w/qmp.sock" >/dev/null 2>&1 || true; fi
    wait "$child" 2>/dev/null || true
  fi
  for mode in prepare recover; do
    if [[ -f "$w/$mode.receipt" ]]; then tr -d '\r' < "$w/$mode.receipt" | grep -E '^FDY_POWER (BEGIN|PASS|READY|RESULT|METRIC) ' > "$out/$mode.txt" || true; fi
  done
  # Retain only bounded stage counts/classifications, never raw boot logs.
  python3 - "$w" "$out" <<'PY'
import json,pathlib,re,sys
w,out=map(pathlib.Path,sys.argv[1:])
report={}
for m in ("prepare","recover"):
    p=w/(m+".serial")
    s=p.read_bytes()[-2**20:].decode(errors="replace") if p.exists() else ""
    r=w/(m+".receipt")
    u=r.read_bytes()[-2**20:].decode(errors="replace") if r.exists() else ""
    report[m]={
      "console_bytes":p.stat().st_size if p.exists() else 0,
      "uart_bytes":r.stat().st_size if r.exists() else 0,
      "early_start": "FDY_POWER_EARLY START" in s,
      "early_fail":re.findall(r"FDY_POWER_EARLY FAIL phase=(early-[a-z-]+) rc=([0-9]+)",s)[-4:],
      "cloud_init_seen":bool(re.search(r"cloud-init|cloudinit",s,re.I)),
      "cloud_init_final_seen":bool(re.search(r"cloud-init.*finished|Cloud-init.*final",s,re.I)),
      "cloud_init_failure_seen":bool(re.search(r"Failed to run module scripts-user|Failed to start.*Cloud-init|scripts-user.*failed",s,re.I)),
      "kernel_panic_seen":"Kernel panic" in s,
      "login_seen":bool(re.search(r"login:",s)),
      "last_uart_phase":re.findall(r"FDY_POWER BEGIN ([a-z-]+)",u)[-1:]
    }
(out/"boot-diagnostics.json").write_text(json.dumps(report,indent=2)+"\n")
PY
  printf 'exit=%s phase=%s\n' "$rc" "$phase" > "$out/runner-status.txt"
  rm -rf "$w"
  exit "$rc"
}
trap finish EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
phase=acquire
curl -fsSL --retry 3 "$base" -o "$w/base.qcow2"
test "$(openssl dgst -sha512 -binary "$w/base.qcow2" | base64 -w0 | tr -d '=')" = '9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
qemu-img convert -f qcow2 -O qcow2 "$w/base.qcow2" "$w/os.qcow2"
qemu-img resize "$w/os.qcow2" 6G
truncate -s 256M "$w/data.raw"
head -c 32 /dev/urandom > "$w/key"
for mode in prepare recover; do
  mkdir "$w/$mode.seed"
  cp "$here/powerguest.sh" "$w/$mode.seed/user-data"
  cp "$here/power.py" "$w/key" "$w/$mode.seed/"
  printf '%s\n' "$mode" > "$w/$mode.seed/mode"
  printf 'instance-id: fdy-power-%s-%s\nlocal-hostname: fdy-power\n' "$GITHUB_RUN_ID" "$mode" > "$w/$mode.seed/meta-data"
  xorriso -as mkisofs -quiet -V cidata -J -R -o "$w/$mode.iso" "$w/$mode.seed"
  touch "$w/$mode.receipt" "$w/$mode.serial"
done
launch(){
  mode="$1"
  rm -f "$w/qmp.sock"
  timeout -k 10s 700s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 3072 \
    -drive "file=$w/os.qcow2,format=qcow2,if=virtio" \
    -drive "file=$w/data.raw,format=raw,if=none,id=data,cache=none" -device virtio-blk-pci,drive=data,serial=fdy-fault-data \
    -drive "file=$w/$mode.iso,format=raw,media=cdrom,readonly=on" \
    -nic user,model=virtio-net-pci -display none -monitor none -qmp "unix:$w/qmp.sock,server=on,wait=off" \
    -serial "file:$w/$mode.serial" -serial "file:$w/$mode.receipt" -no-reboot
}
phase=first-boot
launch prepare & child=$!
for n in {1..600}; do
  if tr -d '\r' < "$w/prepare.receipt" | grep -qx 'FDY_POWER READY pending-unflushed-write'; then break; fi
  if tr -d '\r' < "$w/prepare.receipt" | grep -q "^FDY_POWER RESULT FAIL "; then phase=first-guest-reported-failure; exit 1; fi
  if ! kill -0 "$child" 2>/dev/null; then phase=first-guest-exited; wait "$child" || true; child=""; exit 1; fi
  sleep 1
done
tr -d '\r' < "$w/prepare.receipt" | grep -qx 'FDY_POWER PASS committed-fsync'
tr -d '\r' < "$w/prepare.receipt" | grep -qx 'FDY_POWER READY pending-unflushed-write'
phase=abrupt-guest-stop
# QMP quit ends execution without guest ACPI shutdown; host caches may still flush.
sudo -n python3 "$here/qmp.py" "$w/qmp.sock" > "$out/injection.json"
wait "$child"; child=""
if tr -d '\r' < "$w/prepare.receipt" | grep -q '^FDY_POWER RESULT '; then exit 1; fi
phase=second-boot-same-disk
launch recover & child=$!
wait "$child"; child=""
for mode in prepare recover; do tr -d '\r' < "$w/$mode.receipt" | grep -E '^FDY_POWER (BEGIN|PASS|READY|RESULT|METRIC) ' > "$out/$mode.txt"; done
python3 - "$out" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);a=(d/"prepare.txt").read_text().splitlines();b=(d/"recover.txt").read_text().splitlines()
inj=json.loads((d/"injection.json").read_text())
expected={"FDY_POWER PASS no-automatic-unlock","FDY_POWER PASS committed-integrity","FDY_POWER PASS filesystem-check-clean","FDY_POWER PASS mapping-closed","FDY_POWER RESULT PASS"}
metrics=[json.loads(x.removeprefix("FDY_POWER METRIC ")) for x in b if x.startswith("FDY_POWER METRIC ")]
ok=expected<=set(b) and "FDY_POWER PASS committed-fsync" in a and "FDY_POWER READY pending-unflushed-write" in a and not any(x.startswith("FDY_POWER RESULT ") for x in a) and inj["running_before"] and inj["quit_acknowledged"] and len(metrics)==1
r={"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED","scope":"abrupt guest termination via QMP quit and same synthetic encrypted disk reboot; not host power cut or volatile hardware cache qualification","checks":sorted(set(b)&expected),"missing":sorted(expected-set(b)),"metrics":metrics,"injection":inj}
(d/"receipt.json").write_text(json.dumps(r,indent=2)+"\n");print(json.dumps(r,indent=2));sys.exit(0 if ok else 1)
PY

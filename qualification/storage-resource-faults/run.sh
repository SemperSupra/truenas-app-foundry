#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"
mode=resource
cpu=host
mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/resource-guest.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
expected='9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
echo 'PHASE acquire'
curl -fsSL --retry 3 "$base" -o "$work/base.qcow2"
test "$(openssl dgst -sha512 -binary "$work/base.qcow2" | base64 -w0 | tr -d '=')" = "$expected"
sha256sum "$work/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
qemu-img convert -f qcow2 -O qcow2 "$work/base.qcow2" "$work/guest.qcow2"
qemu-img resize "$work/guest.qcow2" 7G
mkdir "$work/seed"
cp "$here/guest.sh" "$work/seed/user-data"
cp "$here/probe.py" "$work/seed/probe.py"
printf "%s\n" "$mode" > "$work/seed/mode"
printf 'instance-id: fdy-stock-crypto-%s\nlocal-hostname: fdy-stock-crypto\n' "$GITHUB_RUN_ID" > "$work/seed/meta-data"
xorriso -as mkisofs -quiet -V cidata -J -R -o "$work/seed.iso" "$work/seed"
touch "$work/serial.log" "$work/receipt-uart.log"
echo 'PHASE boot isolated native Debian guest'
set +e
timeout -k 15s 1500s sudo -n qemu-system-x86_64 -enable-kvm -cpu "$cpu" -smp 2 -m 3072 \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/seed.iso,format=raw,media=cdrom,readonly=on" \
 -nic user,model=virtio-net-pci -display none -monitor none \
 -serial "file:$work/serial.log" -serial "file:$work/receipt-uart.log" -no-reboot
qrc=$?
set -e
printf '%s\n' "$qrc" > "$out/qemu-exit.txt"
# Only bounded, explicitly tagged public fixture receipts, not raw serial/logs.
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_RESOURCE (BEGIN|PASS|RESULT|KERNEL|PACKAGE|EVENT|METRIC) ' > "$out/checks.txt" || true
cat "$out/checks.txt"
python3 - "$out" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);lines=(d/"checks.txt").read_text().splitlines()
metrics=[json.loads(x.removeprefix("FDY_RESOURCE METRIC ")) for x in lines if x.startswith("FDY_RESOURCE METRIC ")]
expected={"disk-delay","disk-error","disk-full","cgroup-oom"}
by={x["scenario"]:x for x in metrics}
checks={x.removeprefix("FDY_RESOURCE PASS ") for x in lines if x.startswith("FDY_RESOURCE PASS ")}
ok=int((d/"qemu-exit.txt").read_text())==0 and set(by)==expected and all(x.get("verified") is True for x in metrics) and {"mapping-closed","loop-retired","committed-hash"}<=checks and lines.count("FDY_RESOURCE RESULT PASS")==1
receipt={"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED","scope":"single disposable Debian guest, real kernel resource faults on synthetic encrypted scratch media; not gateway policy or physical device failure proof","metrics":metrics,"checks":sorted(checks),"missing":sorted(expected-set(by)),"last_phase":next((x for x in reversed(lines) if x.startswith("FDY_RESOURCE BEGIN ")),None)}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2));sys.exit(0 if ok else 1)
PY

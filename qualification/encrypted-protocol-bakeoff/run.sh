#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"
mode="$2"
case "$mode" in iscsi|smb|nfs) ;; *) exit 2;; esac
mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/stock-crypto-guest.XXXXXX")"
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
cp "$here/workload.py" "$work/seed/workload.py"
printf "%s\n" "$mode" > "$work/seed/mode"
printf 'instance-id: fdy-stock-crypto-%s\nlocal-hostname: fdy-stock-crypto\n' "$GITHUB_RUN_ID" > "$work/seed/meta-data"
curl -fsSL --retry 3 https://raw.githubusercontent.com/mbroz/cryptsetup/3c3a8210e4927b5ce06481f91468c6ad9779b3aa/tests/tcrypt-images.tar.xz -o "$work/seed/tcrypt-images.tar.xz"
echo "1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f  $work/seed/tcrypt-images.tar.xz" | sha256sum -c -
sha256sum "$work/seed/tcrypt-images.tar.xz" | cut -d' ' -f1 > "$out/tcrypt-vectors.sha256"
xorriso -as mkisofs -quiet -V cidata -J -R -o "$work/seed.iso" "$work/seed"
touch "$work/serial.log" "$work/receipt-uart.log"
echo 'PHASE boot isolated native Debian guest'
set +e
timeout -k 15s 1200s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 3072 \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/seed.iso,format=raw,media=cdrom,readonly=on" \
 -nic user,model=virtio-net-pci -display none -monitor none \
 -serial "file:$work/serial.log" -serial "file:$work/receipt-uart.log" -no-reboot
qrc=$?
set -e
printf '%s\n' "$qrc" > "$out/qemu-exit.txt"
# Only bounded, explicitly tagged public fixture receipts, not raw serial/logs.
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_BAKE (BEGIN|PASS|RESULT|KERNEL|PACKAGE|VECTOR|METRIC) [A-Za-z0-9_.:+ =-]+$' > "$out/checks.txt" || true
cat "$out/checks.txt"
python3 - "$out" "$mode" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]); mode=sys.argv[2]
lines=(d/"checks.txt").read_text().splitlines()
checks={x.removeprefix("FDY_BAKE PASS ") for x in lines if x.startswith("FDY_BAKE PASS ")}
expected={"luks-rw-roundtrip","luks-rw-persisted","luks-ro-read","luks-ro-write-denied","luks-ro-ciphertext-unchanged","tcrypt-ro-access","tcrypt-ro-write-denied","tcrypt-ro-ciphertext-unchanged","cleanup"}
results=[x for x in lines if x.startswith("FDY_BAKE RESULT ")]
rc=int((d/"qemu-exit.txt").read_text())
ok=rc==0 and expected<=checks and results==["FDY_BAKE RESULT PASS"]
receipt={"protocol":mode,"classification":"EXECUTED_PASSED" if ok else ("EXECUTED_FAILED" if lines else "NOT_EXECUTED_UNCLASSIFIED"),"scope":"isolated Debian guest, loopback client, stock upstream primitives; not integrated product, HIL, independent physical client or network-performance qualification","checks":sorted(checks),"missing":sorted(expected-checks),"metrics":[x.removeprefix("FDY_BAKE METRIC ") for x in lines if x.startswith("FDY_BAKE METRIC ")],"guest_results":results,"qemu_exit":rc,"last_phase":next((x for x in reversed(lines) if x.startswith("FDY_BAKE BEGIN ")),None)}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2));sys.exit(0 if ok else 1)
PY

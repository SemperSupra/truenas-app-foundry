#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"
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
qemu-img resize "$work/guest.qcow2" 5G
mkdir "$work/seed"
cp "$here/crypto-guest.sh" "$work/seed/user-data"
printf 'instance-id: fdy-stock-crypto-%s\nlocal-hostname: fdy-stock-crypto\n' "$GITHUB_RUN_ID" > "$work/seed/meta-data"
curl -fsSL --retry 3 https://raw.githubusercontent.com/mbroz/cryptsetup/3c3a8210e4927b5ce06481f91468c6ad9779b3aa/tests/tcrypt-images.tar.xz -o "$work/seed/tcrypt-images.tar.xz"
echo "1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f  $work/seed/tcrypt-images.tar.xz" | sha256sum -c -
sha256sum "$work/seed/tcrypt-images.tar.xz" | cut -d' ' -f1 > "$out/tcrypt-vectors.sha256"
xorriso -as mkisofs -quiet -V cidata -J -R -o "$work/seed.iso" "$work/seed"
touch "$work/serial.log" "$work/receipt-uart.log"
echo 'PHASE boot isolated native Debian guest'
set +e
timeout -k 15s 720s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/seed.iso,format=raw,media=cdrom,readonly=on" \
 -nic user,model=virtio-net-pci -display none -monitor none \
 -serial "file:$work/serial.log" -serial "file:$work/receipt-uart.log" -no-reboot
qrc=$?
set -e
printf '%s\n' "$qrc" > "$out/qemu-exit.txt"
# Only bounded, explicitly tagged public fixture receipts, not raw serial/logs.
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_CRYPTO (BEGIN|PASS|RESULT|KERNEL|PACKAGE|VECTOR) [A-Za-z0-9_.:+ =-]+
cat "$out/checks.txt"
python3 - "$out" <<'PY'
import json, pathlib, sys
d=pathlib.Path(sys.argv[1])
lines=(d/"checks.txt").read_text().splitlines()
expected={"no-veracrypt-installed","native-device-preflight","vc-truecrypt-only-rejection","cleanup"}
for k in ("tc","vc"):
    expected|={f"{k}-header", f"{k}-wrong-password", f"{k}-full-byte-preservation"}
    expected|={f"{k}-{v}-mapping-uuid-readonly-close" for v in ("outer","hidden")}
expected|={f"luks-{fs}-readonly-mount-close-full-byte-preservation" for fs in ("ntfs","exfat")}
actual={x.removeprefix("FDY_CRYPTO PASS ") for x in lines if x.startswith("FDY_CRYPTO PASS ")}
result=[x for x in lines if x.startswith("FDY_CRYPTO RESULT ")]
rc=int((d/"qemu-exit.txt").read_text())
passes=rc==0 and expected<=actual and result and set(result)=={"FDY_CRYPTO RESULT PASS"}
receipt={"scope":"stock Debian guest compatibility; not product or TrueNAS qualification",
         "classification":"EXECUTED_PASSED" if passes else ("EXECUTED_FAILED" if lines else "NOT_EXECUTED_UNCLASSIFIED"),
         "qemu_exit":rc,"passed_checks":sorted(actual),"missing_checks":sorted(expected-actual),
         "last_phase":next((x for x in reversed(lines) if x.startswith("FDY_CRYPTO BEGIN ")),None),
         "guest_result":result}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2))
sys.exit(0 if passes else 1)
PY
 > "$out/checks.txt" || true
cat "$out/checks.txt"
python3 - "$out" <<'PY'
import json, pathlib, sys
d=pathlib.Path(sys.argv[1])
lines=(d/"checks.txt").read_text().splitlines()
expected={"no-veracrypt-installed","native-device-preflight","vc-truecrypt-only-rejection","cleanup"}
for k in ("tc","vc"):
    expected|={f"{k}-header", f"{k}-wrong-password", f"{k}-full-byte-preservation"}
    expected|={f"{k}-{v}-mapping-uuid-readonly-close" for v in ("outer","hidden")}
expected|={f"luks-{fs}-readonly-mount-close-full-byte-preservation" for fs in ("ntfs","exfat")}
actual={x.removeprefix("FDY_CRYPTO PASS ") for x in lines if x.startswith("FDY_CRYPTO PASS ")}
result=[x for x in lines if x.startswith("FDY_CRYPTO RESULT ")]
rc=int((d/"qemu-exit.txt").read_text())
passes=rc==0 and expected<=actual and result and set(result)=={"FDY_CRYPTO RESULT PASS"}
receipt={"scope":"stock Debian guest compatibility; not product or TrueNAS qualification",
         "classification":"EXECUTED_PASSED" if passes else ("EXECUTED_FAILED" if lines else "NOT_EXECUTED_UNCLASSIFIED"),
         "qemu_exit":rc,"passed_checks":sorted(actual),"missing_checks":sorted(expected-actual),
         "last_phase":next((x for x in reversed(lines) if x.startswith("FDY_CRYPTO BEGIN ")),None),
         "guest_result":result}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2))
sys.exit(0 if passes else 1)
PY

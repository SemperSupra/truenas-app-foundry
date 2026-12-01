#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"
mode="$2"
case "$mode" in host|no-aes) ;; *) exit 2;; esac
cpu=host; [[ "$mode" != no-aes ]] || cpu=host,-aes,-vaes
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
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_CIPHER (BEGIN|PASS|RESULT|KERNEL|PACKAGE|EVENT|METRIC) ' > "$out/checks.txt" || true
cat "$out/checks.txt"
python3 - "$out" "$mode" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);mode=sys.argv[2];lines=(d/"checks.txt").read_text().splitlines()
metrics=[json.loads(x.removeprefix("FDY_CIPHER METRIC ")) for x in lines if x.startswith("FDY_CIPHER METRIC ")]
events=[json.loads(x.removeprefix("FDY_CIPHER EVENT ")) for x in lines if x.startswith("FDY_CIPHER EVENT ")]
expected={"raw","aes128-xts","aes256-xts","serpent256-xts","twofish256-xts","camellia256-xts","aes-twofish-cascade"}
expected_kdf={"pbkdf2-300k","argon2id-64m","argon2id-256m"}
actual={m["profile"] for m in metrics if m.get("kind")=="cipher"}
actual_kdf={m["profile"] for m in metrics if m.get("kind")=="kdf"}
checks={x.removeprefix("FDY_CIPHER PASS ") for x in lines if x.startswith("FDY_CIPHER PASS ")}
results=[x for x in lines if x.startswith("FDY_CIPHER RESULT ")]
rc=int((d/"qemu-exit.txt").read_text())
cpu=[x for x in events if x.get("kind")=="cpu"]
ok=rc==0 and actual==expected and actual_kdf==expected_kdf and {"all-profiles-retired","scratch-only"}<=checks and results==["FDY_CIPHER RESULT PASS"] and len(cpu)==1 and (mode!="no-aes" or not cpu[0]["aes"])
receipt={"cpu_profile":mode,"classification":"EXECUTED_PASSED" if ok else ("EXECUTED_FAILED" if lines else "NOT_EXECUTED_UNCLASSIFIED"),"scope":"synthetic raw dm-crypt profiles, virtual disk, fixed direct-I/O and offline change-count contrasts; not VeraCrypt format or production KDF qualification","metrics":metrics,"events":events,"missing_cipher_profiles":sorted(expected-actual),"missing_kdf_profiles":sorted(expected_kdf-actual_kdf),"checks":sorted(checks),"guest_results":results,"qemu_exit":rc}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2));sys.exit(0 if ok else 1)
PY

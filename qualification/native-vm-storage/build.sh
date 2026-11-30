#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"
test -n "${GITHUB_RUN_ID:-}" && test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/vm-build.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
base_url=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
base_sha512='9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
echo "PHASE acquire exact Debian base"
curl -fsSL --retry 3 "$base_url" -o "$work/base.qcow2"
observed_sha512="$(openssl dgst -sha512 -binary "$work/base.qcow2" | base64 -w0 | tr -d '=')"
if [ "$observed_sha512" != "$base_sha512" ]; then printf 'Debian base SHA512 mismatch: observed %s\n' "$observed_sha512"; exit 1; fi
echo "PASS Debian base SHA512"
sha256sum "$work/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
qemu-img convert -f qcow2 -O qcow2 "$work/base.qcow2" "$work/build.qcow2"
qemu-img resize "$work/build.qcow2" 6G
mkdir "$work/seed"
echo "PHASE acquire immutable public cryptsetup compatibility vectors"
curl -fsSL --retry 3 https://raw.githubusercontent.com/mbroz/cryptsetup/3c3a8210e4927b5ce06481f91468c6ad9779b3aa/tests/tcrypt-images.tar.xz -o "$work/seed/tcrypt-images.tar.xz"
echo "1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f  $work/seed/tcrypt-images.tar.xz" | sha256sum -c -
sha256sum "$work/seed/tcrypt-images.tar.xz" | cut -d' ' -f1 > "$out/tcrypt-vectors.sha256"
cp "$here/guest-build.sh" "$work/seed/user-data"
cp "$here/fixture-probe" "$here/fixture-probe.service" "$work/seed/"
printf 'instance-id: fdy-build-%s\nlocal-hostname: fdy-fixture\n' "$GITHUB_RUN_ID" > "$work/seed/meta-data"
printf 'fdy%s\n' "$GITHUB_RUN_ID" > "$work/seed/fixture-nonce"
cp "$work/seed/fixture-nonce" "$out/fixture-nonce"
python3 - "$out" "$work/seed" <<'PY'
import hashlib,json,pathlib,sys
out,seed=map(pathlib.Path,sys.argv[1:])
spec={}
for name,mb in (("config",16),("dataa",32),("datab",48)):
    size=mb*1024*1024
    # Synthetic public sentinels only. The different lengths discriminate slots.
    data=hashlib.shake_256(("foundry-fixture-"+name).encode()).digest(size)
    (out/(name+".raw")).write_bytes(data)
    spec[name]={"size":size,"sha256":hashlib.sha256(data).hexdigest()}
(seed/"fixture-retained.json").write_text(json.dumps(spec,sort_keys=True)+"\n")
(out/"fixture-retained.json").write_text(json.dumps(spec,sort_keys=True)+"\n")
PY
xorriso -as mkisofs -quiet -V cidata -J -R -o "$work/seed.iso" "$work/seed"
# Real guest boot, no listening host ports and no credentials.
echo "PHASE build guest boot"
touch "$work/build.log"
timeout 900 sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive "file=$work/build.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/seed.iso,format=raw,media=cdrom,readonly=on" \
 -nic user,model=virtio-net-pci -display none -monitor none \
 -serial "file:$work/build.log" -no-reboot || { grep -E 'FOUNDRY_BUILD_|Error|error|Unable|failed' "$work/build.log" | tail -n 30; exit 1; }
tr -d '\r' < "$work/build.log" > "$work/build-normalized.log"
grep -Eq '(^|cloud-init\[[0-9]+\]: )FOUNDRY_BUILD_PASS || { grep -E 'FOUNDRY_BUILD_|Error|error|Unable|failed' "$work/build.log" | tail -n 25; exit 1; }
for pkg in samba smbclient cryptsetup-bin ntfs-3g exfatprogs linux-image-amd64; do
    if ! grep -m1 -E "(^|cloud-init\[[0-9]+\]: )FOUNDRY_PACKAGE $pkg[[:space:]]+[^[:space:]]+$" "$work/build-normalized.log" | sed -E 's/^.*FOUNDRY_PACKAGE //'; then printf 'Missing package receipt: %s\n' "$pkg" >&2; exit 1; fi
done > "$out/package-versions.txt"
qemu-img convert -f qcow2 -O qcow2 -c "$work/build.qcow2" "$out/system.qcow2"
qemu-img check "$out/system.qcow2"
qemu-img info --output=json "$out/system.qcow2" > "$out/image-info.json"
sha256sum "$out/system.qcow2" | cut -d' ' -f1 > "$out/system.sha256"
# Fresh boot of a disposable copy, not the exported SYSTEM bytes.
qemu-img create -q -f qcow2 -F qcow2 -b "$out/system.qcow2" "$work/check.qcow2"
touch "$work/check.log"
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
 -drive "if=pflash,format=raw,file=$work/vars.fd" \
 -drive "file=$work/check.qcow2,format=qcow2,if=virtio" \
 -nic none -display none -monitor none -serial "file:$work/check.log" \
 -daemonize -pidfile "$work/check.pid"
pid="$(sudo -n cat "$work/check.pid")"
trap 'sudo -n kill "$pid" 2>/dev/null || true; rm -rf -- "$work"' EXIT
for i in $(seq 1 90); do
 if grep -Eq "FOUNDRY_FIXTURE fdy$GITHUB_RUN_ID [0-9a-f-]{36} BASE LOCKED" "$work/check.log"; then break; fi
 sleep 2
done
grep -m1 -oE "FOUNDRY_FIXTURE fdy$GITHUB_RUN_ID [0-9a-f-]{36} BASE LOCKED" "$work/check.log" > "$out/direct-boot.txt" || { grep -E 'FOUNDRY_FIXTURE|fdy-fixture-probe|Failed|failed|error' "$work/check.log" | tail -n 30; exit 1; }
sudo -n kill "$pid"
for i in $(seq 1 20); do sudo -n kill -0 "$pid" 2>/dev/null || break; sleep .2; done
test "$(sha256sum "$out/system.qcow2" | cut -d' ' -f1)" = "$(cat "$out/system.sha256")"
 "$work/build-normalized.log" || { grep -E 'FOUNDRY_BUILD_|Error|error|Unable|failed' "$work/build.log" | tail -n 25; exit 1; }
for pkg in samba smbclient cryptsetup-bin ntfs-3g exfatprogs linux-image-amd64; do
    grep -m1 -E "^$pkg[[:space:]]" "$work/build.log" || exit 1
done > "$out/package-versions.txt"
qemu-img convert -f qcow2 -O qcow2 -c "$work/build.qcow2" "$out/system.qcow2"
qemu-img check "$out/system.qcow2"
qemu-img info --output=json "$out/system.qcow2" > "$out/image-info.json"
sha256sum "$out/system.qcow2" | cut -d' ' -f1 > "$out/system.sha256"
# Fresh boot of a disposable copy, not the exported SYSTEM bytes.
qemu-img create -q -f qcow2 -F qcow2 -b "$out/system.qcow2" "$work/check.qcow2"
touch "$work/check.log"
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
 -drive "if=pflash,format=raw,file=$work/vars.fd" \
 -drive "file=$work/check.qcow2,format=qcow2,if=virtio" \
 -nic none -display none -monitor none -serial "file:$work/check.log" \
 -daemonize -pidfile "$work/check.pid"
pid="$(cat "$work/check.pid")"
trap 'sudo -n kill "$pid" 2>/dev/null || true; rm -rf -- "$work"' EXIT
for i in $(seq 1 90); do
 if grep -Eq "FOUNDRY_FIXTURE fdy$GITHUB_RUN_ID [0-9a-f-]{36} BASE LOCKED" "$work/check.log"; then break; fi
 sleep 2
done
grep -m1 -E "FOUNDRY_FIXTURE fdy$GITHUB_RUN_ID [0-9a-f-]{36} BASE LOCKED" "$work/check.log" > "$out/direct-boot.txt"
sudo -n kill "$pid"
for i in $(seq 1 20); do sudo -n kill -0 "$pid" 2>/dev/null || break; sleep .2; done
test "$(sha256sum "$out/system.qcow2" | cut -d' ' -f1)" = "$(cat "$out/system.sha256")"

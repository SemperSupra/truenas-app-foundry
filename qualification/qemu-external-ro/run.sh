#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/external-ro.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
expected='9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
curl -fsSL --retry 3 "$base" -o "$work/base.qcow2"
test "$(openssl dgst -sha512 -binary "$work/base.qcow2" | base64 -w0 | tr -d '=')" = "$expected"
sha256sum "$work/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
qemu-img convert -f qcow2 -O qcow2 "$work/base.qcow2" "$work/guest.qcow2"
qemu-img resize "$work/guest.qcow2" 5G
mkdir "$work/seed" "$work/contents"
cp "$here/guest.sh" "$work/seed/user-data"
printf 'instance-id: fdy-external-ro-%s\nlocal-hostname: fdy-external-ro\n' "$GITHUB_RUN_ID" > "$work/seed/meta-data"
xorriso -as mkisofs -quiet -V cidata -J -R -o "$work/seed.iso" "$work/seed"
printf 'synthetic-readonly-marker\n' > "$work/contents/marker.txt"
truncate -s 16M "$work/protected.raw"
mkfs.ext4 -F -q -d "$work/contents" "$work/protected.raw"
truncate -s 16M "$work/control.raw"
sha256sum "$work/protected.raw" | cut -d' ' -f1 > "$out/protected-before.sha256"
sha256sum "$work/control.raw" | cut -d' ' -f1 > "$out/control-before.sha256"
# Use the initial-build BIOS/virtio boot topology already exercised with
# this exact Debian cloud base. UEFI is qualified in the separate native lane.
# Retain restricted user-mode DHCP: no guest access to host or external network.
touch "$work/serial.log" "$work/receipt-uart.log"
set +e
timeout -k 15s 420s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/seed.iso,format=raw,media=cdrom,readonly=on" \
 -drive "file=$work/protected.raw,format=raw,if=none,id=protected,readonly=on" \
 -device virtio-blk-pci,drive=protected,serial=FDY_READONLY \
 -drive "file=$work/control.raw,format=raw,if=none,id=control" \
 -device virtio-blk-pci,drive=control,serial=FDY_CONTROL \
 -nic user,model=virtio-net-pci,restrict=on -display none -monitor none -serial "file:$work/serial.log" -serial "file:$work/receipt-uart.log" -no-reboot
qrc=$?
set -e
printf '%s\n' "$qrc" > "$out/qemu-exit.txt"
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_RO (BEGIN|PASS|RESULT|KERNEL|HASH_BEFORE|HASH_AFTER|SETRW_RC|GUEST_RO_AFTER_SETRW) [A-Za-z0-9_.:+ =-]+$' > "$out/checks.txt" || true
python3 - "$work" "$out" <<'PY'
import hashlib,json,pathlib,sys
w,d=map(pathlib.Path,sys.argv[1:])
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
lines=(d/'checks.txt').read_text().splitlines()
expected={'exact-two-disk-contrast','filesystem-read-and-write-denial','root-block-write-denial','root-write-denial-after-setrw','writable-control','guest-full-byte-preservation','cleanup'}
actual={x.removeprefix('FDY_RO PASS ') for x in lines if x.startswith('FDY_RO PASS ')}
before=(d/'protected-before.sha256').read_text().strip()
after=digest(w/'protected.raw')
control=(w/'control.raw').read_bytes()
control_exact=control==b'C'*512+b'\0'*(16777216-512)
hash_before=[x.removeprefix('FDY_RO HASH_BEFORE ') for x in lines if x.startswith('FDY_RO HASH_BEFORE ')]
hash_after=[x.removeprefix('FDY_RO HASH_AFTER ') for x in lines if x.startswith('FDY_RO HASH_AFTER ')]
qrc=int((d/'qemu-exit.txt').read_text())
result=[x for x in lines if x.startswith('FDY_RO RESULT ')]
passes=qrc==0 and expected==actual and result==['FDY_RO RESULT PASS'] and before==after and hash_before==[before] and hash_after==[after] and control_exact
# Classify only fixed milestones from the synthetic serial stream, no raw
# serial or generated host keys are published.
serial=(w/'serial.log').read_bytes()[-2*1024*1024:].decode('utf-8','replace')
low=serial.lower()
boot={'serial_nonempty':bool(serial),
      'uefi_observed':any(x in low for x in ('bdsdxe','uefi','edk ii')),
      'firmware_path':'bios-virtio-initial-build',
      'kernel_observed':'linux version' in low,
      'initramfs_observed':any(x in low for x in ('run /init as init process','unpacking initramfs','initramfs')),
      'root_mount_observed':any(x in low for x in ('mounted filesystem','vfs: mounted root','mounted root')),
      'root_mount_failure':any(x in low for x in ('unable to mount root','waiting for root device','gave up waiting for root file system','alert! uuid=','cannot open root device')),
      'kernel_panic':'kernel panic' in low,
      'systemd_observed':any(x in low for x in ('systemd[1]','systemd 257','welcome to debian')),
      'seed_observed':any(x in low for x in ('nocloud','cidata')),
      'cloud_init_observed':'cloud-init' in low,
      'cloud_final_observed':any(x in low for x in ('cloud-final.service','cloud-init: final','cloud-init v.')) and 'finished at' in low,
      'userdata_entered':'FDY_RO_BOOT USERDATA_ENTERED' in serial,
      'uart_ready':'FDY_RO_BOOT UART_READY' in serial}
receipt={'boot_milestones':boot,'scope':'synthetic QEMU external readonly block backend; not a host/product qualification',
 'classification':'EXECUTED_PASSED' if passes else 'EXECUTED_FAILED',
 'qemu_exit':qrc,'passed_checks':sorted(actual),'missing_checks':sorted(expected-actual),
 'protected_before_sha256':before,'protected_after_sha256':after,'host_protected_bytes_unchanged':before==after,
 'host_writable_control_exact':control_exact,'guest_hashes_match_host':hash_before==[before] and hash_after==[after],
 'guest_setrw_result':[x for x in lines if x.startswith(('FDY_RO SETRW_RC ','FDY_RO GUEST_RO_AFTER_SETRW '))],
 'last_phase':next((x for x in reversed(lines) if x.startswith('FDY_RO BEGIN ')),None)}
(d/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print('\n'.join(lines));print(json.dumps(receipt,indent=2))
sys.exit(0 if passes else 1)
PY

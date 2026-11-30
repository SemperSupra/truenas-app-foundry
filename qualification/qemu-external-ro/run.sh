#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/external-ro.XXXXXX")"
cid=""
export DOCKER_CONFIG="$work/registry-auth"
mkdir -m 700 "$DOCKER_CONFIG"
cleanup(){
  if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi
  docker logout ghcr.io >/dev/null 2>&1 || true
  rm -rf -- "$work"
}
trap cleanup EXIT
# Reuse the exact independently UEFI/ACPI-qualified public SYSTEM. Derive a
# disposable guest by replacing only its synthetic observer on an offline copy.
repo=ghcr.io/sempersupra/foundry-native-vm-fixture
manifest=sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4
system_sha=dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
unset GH_TOKEN
docker pull "$repo@$manifest"
cid="$(docker create --network none "$repo@$manifest")"
docker cp "$cid:/bundle/system.qcow2" "$work/base.qcow2"
docker rm "$cid" >/dev/null; cid=""
docker logout ghcr.io >/dev/null
test "$(sha256sum "$work/base.qcow2" | cut -d' ' -f1)" = "$system_sha"
printf '%s\n' "$system_sha" > "$out/base.sha256"
printf '%s\n' "$manifest" > "$out/base-manifest.txt"
qemu-img check "$work/base.qcow2"
qemu-img info --output=json "$work/base.qcow2" > "$work/base-info.json"
python3 - "$work/base-info.json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
assert x["format"]=="qcow2" and x["virtual-size"]==6*1024**3 and not x.get("backing-filename")
PY
qemu-img convert -f qcow2 -O raw "$work/base.qcow2" "$work/guest.raw"
sfdisk --json "$work/guest.raw" > "$work/partitions.json"
python3 - "$work/partitions.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))["partitiontable"]
assert p["label"]=="gpt" and p["sectorsize"]==512 and len(p["partitions"])==2
assert p["partitions"][1]["start"]==133120 and p["partitions"][1]["size"]==3145728
PY
dd if="$work/guest.raw" of="$work/root.ext4" bs=1M skip=65 count=1536 iflag=fullblock conv=sparse status=none
test "$(stat -c %s "$work/root.ext4")" = 1610612736
cp "$here/guest.sh" "$work/guest-test.sh"
debugfs -w -R "rm /usr/local/sbin/fdy-observe" "$work/root.ext4"
debugfs -w -R "write $work/guest-test.sh /usr/local/sbin/fdy-observe" "$work/root.ext4"
debugfs -w -R "set_inode_field /usr/local/sbin/fdy-observe mode 0100755" "$work/root.ext4"
debugfs -R "cat /usr/local/sbin/fdy-observe" "$work/root.ext4" > "$work/observer-readback.sh"
cmp "$work/guest-test.sh" "$work/observer-readback.sh"
debugfs -R "stat /usr/local/sbin/fdy-observe" "$work/root.ext4" | grep -Eq 'Mode:[[:space:]]+0755'
e2fsck -fn "$work/root.ext4"
dd if="$work/root.ext4" of="$work/guest.raw" bs=1M seek=65 iflag=fullblock conv=notrunc status=none
sha256sum "$work/guest-test.sh" | cut -d' ' -f1 > "$out/guest-test.sha256"
sha256sum "$work/guest.raw" | cut -d' ' -f1 > "$out/derivative-before.sha256"
qemu-img create -q -f qcow2 -F raw -b "$work/guest.raw" "$work/guest.qcow2"
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
mkdir "$work/contents"
printf 'synthetic-readonly-marker\n' > "$work/contents/marker.txt"
truncate -s 16M "$work/protected.raw"
mkfs.ext4 -F -q -d "$work/contents" "$work/protected.raw"
truncate -s 16M "$work/control.raw"
sha256sum "$work/protected.raw" | cut -d' ' -f1 > "$out/protected-before.sha256"
sha256sum "$work/control.raw" | cut -d' ' -f1 > "$out/control-before.sha256"
# Boot the verified UEFI-derived image without cloud-init, a seed or a NIC.
# Original and derivative backing bytes remain independent of the runtime overlay.
touch "$work/serial.log" "$work/receipt-uart.log"
set +e
timeout -k 15s 420s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
 -drive "if=pflash,format=raw,file=$work/vars.fd" \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
 -drive "file=$work/protected.raw,format=raw,if=none,id=protected,readonly=on" \
 -device virtio-blk-pci,drive=protected,serial=FDY_READONLY \
 -drive "file=$work/control.raw,format=raw,if=none,id=control" \
 -device virtio-blk-pci,drive=control,serial=FDY_CONTROL \
 -nic none -display none -monitor none -serial "file:$work/serial.log" -serial "file:$work/receipt-uart.log" \
 -qmp "unix:$work/observe.qmp,server=on,wait=off" -no-reboot &
qpid=$!
# Read-only independent host observation. The launch requires KVM; no fallback.
sudo -n python3 - "$work/observe.qmp" > "$out/host-qmp.json" <<'PY'
import json,socket,sys,time
path=sys.argv[1]
s=None
for _ in range(50):
    try:
        s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        s.settimeout(3);s.connect(path);break
    except OSError:
        if s:s.close()
        s=None;time.sleep(.1)
assert s is not None
with s, s.makefile('rwb') as f:
    def receive():
        b=f.readline(65537)
        assert b and len(b)<=65536
        return json.loads(b)
    assert 'QMP' in receive()
    def call(command):
        f.write((json.dumps({'execute':command,'id':command})+'\n').encode());f.flush()
        for _ in range(20):
            row=receive()
            if row.get('id')==command:
                assert 'return' in row
                return row['return']
        raise RuntimeError('QMP response absent')
    call('qmp_capabilities')
    k=call('query-kvm')
    state=call('query-status')
    assert k.get('enabled') is True and k.get('present') is True and state.get('running') is True
    print(json.dumps({'kvm_enabled':True,'kvm_present':True,'running':True}))
PY
qmp_rc=$?
wait "$qpid"
qrc=$?
set -e
printf '%s\n' "$qmp_rc" > "$out/qmp-exit.txt"
printf '%s\n' "$qrc" > "$out/qemu-exit.txt"
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_RO (BEGIN|PASS|RESULT|KERNEL|VIRT|HASH_BEFORE|HASH_AFTER|SETRW_RC|GUEST_RO_AFTER_SETRW) [A-Za-z0-9_.:+ =-]+$' > "$out/checks.txt" || true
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
base_ok=digest(w/'base.qcow2')==(d/'base.sha256').read_text().strip()
derivative_after=digest(w/'guest.raw')
derivative_ok=derivative_after==(d/'derivative-before.sha256').read_text().strip()
host_kvm_ok=int((d/'qmp-exit.txt').read_text())==0 and json.loads((d/'host-qmp.json').read_text())=={'kvm_enabled':True,'kvm_present':True,'running':True}
passes=qrc==0 and host_kvm_ok and expected==actual and result==['FDY_RO RESULT PASS'] and before==after and hash_before==[before] and hash_after==[after] and control_exact and base_ok and derivative_ok
# Classify only fixed milestones from the synthetic serial stream, no raw
# serial or generated host keys are published.
serial=(w/'serial.log').read_bytes()[-2*1024*1024:].decode('utf-8','replace')
low=serial.lower()
boot={'serial_nonempty':bool(serial),
      'uefi_observed':any(x in low for x in ('bdsdxe','uefi','edk ii')),
      'firmware_path':'uefi-exact-pinned-derived-fixture',
      'kernel_observed':'linux version' in low,
      'initramfs_observed':any(x in low for x in ('run /init as init process','unpacking initramfs','initramfs')),
      'root_mount_observed':any(x in low for x in ('mounted filesystem','vfs: mounted root','mounted root')),
      'root_mount_failure':any(x in low for x in ('unable to mount root','waiting for root device','gave up waiting for root file system','alert! uuid=','cannot open root device')),
      'kernel_panic':'kernel panic' in low,
      'systemd_observed':any(x in low for x in ('systemd[1]','systemd 257','welcome to debian')),
      'seed_observed':any(x in low for x in ('nocloud','cidata')),
      'cloud_init_observed':'cloud-init' in low,
      'cloud_final_observed':any(x in low for x in ('cloud-final.service','cloud-init: final','cloud-init v.')) and 'finished at' in low,
      'guest_entry_observed':'FDY_RO_BOOT GUEST_ENTRY' in serial,
      'uart_ready':'FDY_RO_BOOT UART_READY' in serial}
receipt={'boot_milestones':boot,'scope':'synthetic QEMU external readonly block backend; not a host/product qualification',
 'classification':'EXECUTED_PASSED' if passes else 'EXECUTED_FAILED',
 'qemu_exit':qrc,'host_kvm_observed':host_kvm_ok,'guest_virt_category':[x for x in lines if x.startswith('FDY_RO VIRT ')],'original_system_unchanged':base_ok,'derived_backing_unchanged':derivative_ok,'derived_backing_sha256':derivative_after,'passed_checks':sorted(actual),'missing_checks':sorted(expected-actual),
 'protected_before_sha256':before,'protected_after_sha256':after,'host_protected_bytes_unchanged':before==after,
 'host_writable_control_exact':control_exact,'guest_hashes_match_host':hash_before==[before] and hash_after==[after],
 'guest_setrw_result':[x for x in lines if x.startswith(('FDY_RO SETRW_RC ','FDY_RO GUEST_RO_AFTER_SETRW '))],
 'last_phase':next((x for x in reversed(lines) if x.startswith('FDY_RO BEGIN ')),None)}
(d/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print('\n'.join(lines));print(json.dumps(receipt,indent=2))
sys.exit(0 if passes else 1)
PY

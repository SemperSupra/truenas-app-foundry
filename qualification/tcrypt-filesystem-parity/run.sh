#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/guest-composition.XXXXXX")"
cid=""
root_mounted=0
export DOCKER_CONFIG="$work/registry-auth"
mkdir -m 700 "$DOCKER_CONFIG"
cleanup(){
  if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi
  docker logout ghcr.io >/dev/null 2>&1 || true
  if [[ "$root_mounted" = 1 ]]; then sudo -n umount "$work/root-mount" || return 1; fi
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
# Add fixture-only stock tcplay and pexpect to the disposable derivative.
# Read the actual installed inventory before adding only fixture dependencies
# to the disposable offline derivative. No registry credential or host device
# is passed to the package container; no network interface on the eventual VM.
mkdir "$work/root-mount"
sudo -n mount -o loop "$work/root.ext4" "$work/root-mount"
root_mounted=1
docker run --rm --mount "type=bind,src=$work/root-mount,dst=/target" \
  debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 \
  bash -euc '
    export LC_ALL=C DEBIAN_FRONTEND=noninteractive
    for p in tcplay python3-pexpect; do
      if v=$(chroot /target dpkg-query -W -f="\${Version}" "$p" 2>/dev/null); then echo "BEFORE $p $v"; else echo "BEFORE $p absent"; fi
    done
    test ! -e /target/usr/sbin/policy-rc.d
    test ! -e /target/etc/fdy-resolv.original
    if test -e /target/etc/resolv.conf || test -L /target/etc/resolv.conf; then mv /target/etc/resolv.conf /target/etc/fdy-resolv.original; fi
    cp -L /etc/resolv.conf /target/etc/resolv.conf
    printf "#!/bin/sh\nexit 101\n" > /target/usr/sbin/policy-rc.d
    chmod 755 /target/usr/sbin/policy-rc.d
    restore() {
      rm -f /target/usr/sbin/policy-rc.d /target/etc/resolv.conf
      if test -e /target/etc/fdy-resolv.original || test -L /target/etc/fdy-resolv.original; then mv /target/etc/fdy-resolv.original /target/etc/resolv.conf; fi
    }
    trap restore EXIT
    # Standard device nodes within the disposable guest root only.
    for spec in "null 1 3" "zero 1 5" "random 1 8" "urandom 1 9"; do
      set -- $spec
      test -e "/target/dev/$1" || mknod -m 666 "/target/dev/$1" c "$2" "$3"
    done
    chroot /target apt-get update -qq >&2
    chroot /target apt-get install -y --no-install-recommends tcplay python3-pexpect >&2
    chroot /target apt-get clean
    rm -rf /target/var/lib/apt/lists/*
    chroot /target dpkg-query -W -f="AFTER \${Package} \${Version}\n" tcplay python3-pexpect
  ' > "$out/guest-package-delta.txt"
sudo -n umount "$work/root-mount"
root_mounted=0
cat "$out/guest-package-delta.txt"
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
# Boot the verified UEFI-derived image without cloud-init, a seed or a NIC.
# Original and derivative backing bytes remain independent of the runtime overlay.
touch "$work/serial.log" "$work/receipt-uart.log"
set +e
timeout -k 15s 900s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
 -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
 -drive "if=pflash,format=raw,file=$work/vars.fd" \
 -drive "file=$work/guest.qcow2,format=qcow2,if=virtio" \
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
tr -d '\r' < "$work/receipt-uart.log" | grep -E '^FDY_COMP (BEGIN|PASS|RESULT|KERNEL|PACKAGE|DIGEST) [A-Za-z0-9_.:+ =-]+$' > "$out/checks.txt" || true
python3 - "$work" "$out" <<'PY'
import hashlib,json,pathlib,sys
w,d=map(pathlib.Path,sys.argv[1:])
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
lines=(d/'checks.txt').read_text().splitlines()
expected=["locked-preflight"]
profiles=[f"{k}-{fs}" for k in ("tc","vc") for fs in ("ntfs","exfat")]
for s in profiles:
    expected += [f"{s}-construct", f"{s}-wrong-password"]
    if s.startswith("vc-"): expected += [f"{s}-truecrypt-only-denied"]
    expected += [f"{s}-readonly-mount-close"]
expected += ["owned-cleanup"]
digests={}
for line in lines:
    if line.startswith("FDY_COMP DIGEST "):
        _,_,profile,phase,value=line.split()
        assert profile in profiles and phase in ("before","after")
        assert len(value)==64 and all(c in "0123456789abcdef" for c in value)
        assert phase not in digests.setdefault(profile,{})
        digests[profile][phase]=value
digest_ok=set(digests)==set(profiles) and all(set(x)=={"before","after"} and x["before"]==x["after"] for x in digests.values())
actual=[x.removeprefix('FDY_COMP PASS ') for x in lines if x.startswith('FDY_COMP PASS ')]
qrc=int((d/'qemu-exit.txt').read_text())
result=[x for x in lines if x.startswith('FDY_COMP RESULT ')]
base_ok=digest(w/'base.qcow2')==(d/'base.sha256').read_text().strip()
derivative_after=digest(w/'guest.raw')
derivative_ok=derivative_after==(d/'derivative-before.sha256').read_text().strip()
host_kvm_ok=int((d/'qmp-exit.txt').read_text())==0 and json.loads((d/'host-qmp.json').read_text())=={'kvm_enabled':True,'kvm_present':True,'running':True}
serial=(w/'serial.log').read_bytes()[-2*1024*1024:].decode('utf-8','replace')
entry='FDY_COMP_BOOT GUEST_ENTRY' in serial
passes=qrc==0 and host_kvm_ok and actual==expected and result==['FDY_COMP RESULT PASS'] and base_ok and derivative_ok and entry and digest_ok
receipt={'scope':'synthetic tcplay-created normal TC/VC PBKDF2-SHA512 AES-XTS NTFS/exFAT; cryptsetup read-only access only; no official VeraCrypt runtime, hidden/new KDF, external barrier, native TrueNAS or product',
 'classification':'EXECUTED_PASSED' if passes else 'EXECUTED_FAILED','qemu_exit':qrc,'host_kvm_observed':host_kvm_ok,'guest_entry_observed':entry,
 'original_system_unchanged':base_ok,'derived_backing_unchanged':derivative_ok,'derived_backing_sha256':derivative_after,
 'profile_digests':digests,'all_profile_bytes_preserved':digest_ok,'passed_checks':actual,'missing_checks':sorted(set(expected)-set(actual)),
 'last_phase':next((x for x in reversed(lines) if x.startswith('FDY_COMP BEGIN ')),None),
 'guest_result':result}
(d/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print('\n'.join(lines));print(json.dumps(receipt,indent=2))
sys.exit(0 if passes else 1)
PY

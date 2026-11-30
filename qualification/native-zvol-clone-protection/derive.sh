#!/bin/bash
# Existing digest-verified public fixture, independently derived offline.
set -Eeuo pipefail
umask 077
test "$GITHUB_ACTIONS" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
d="$1"
here="$(cd "$(dirname "$0")" && pwd)"
base="$d/v1/system.qcow2"
expected=dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b
test "$(sha256sum "$base" | cut -d' ' -f1)" = "$expected"
work="$(mktemp -d "$RUNNER_TEMP/native-clone-derive.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
qemu-img convert -f qcow2 -O raw "$base" "$work/system.raw"
sfdisk --json "$work/system.raw" > "$work/partitions.json"
python3 - "$work/partitions.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))["partitiontable"]
assert p["label"]=="gpt" and p["sectorsize"]==512 and len(p["partitions"])==2
assert p["partitions"][1]["start"]==133120 and p["partitions"][1]["size"]==3145728
PY
dd if="$work/system.raw" of="$work/root.ext4" bs=1M skip=65 count=1536 iflag=fullblock conv=sparse status=none
test "$(stat -c %s "$work/root.ext4")" = 1610612736
cp "$here/guest.sh" "$work/guest.sh"
debugfs -w -R "rm /usr/local/sbin/fdy-observe" "$work/root.ext4"
debugfs -w -R "write $work/guest.sh /usr/local/sbin/fdy-observe" "$work/root.ext4"
debugfs -w -R "set_inode_field /usr/local/sbin/fdy-observe mode 0100755" "$work/root.ext4"
debugfs -R "cat /usr/local/sbin/fdy-observe" "$work/root.ext4" > "$work/readback.sh"
cmp "$work/guest.sh" "$work/readback.sh"
e2fsck -fn "$work/root.ext4"
dd if="$work/root.ext4" of="$work/system.raw" bs=1M seek=65 iflag=fullblock conv=notrunc status=none
qemu-img convert -f raw -O qcow2 "$work/system.raw" "$d/system1.qcow2"
qemu-img check "$d/system1.qcow2"
test "$(sha256sum "$base" | cut -d' ' -f1)" = "$expected"
python3 - "$d" "$here/guest.sh" <<'PY'
import hashlib,json,pathlib,sys
d=pathlib.Path(sys.argv[1])
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
r={"scope":"offline derivative synthetic observer only","base_sha256":sha(d/'v1/system.qcow2'),"derivative_sha256":sha(d/'system1.qcow2'),"observer_sha256":sha(pathlib.Path(sys.argv[2]))}
(d/'clone-derivative.json').write_text(json.dumps(r,indent=2)+'\n')
PY

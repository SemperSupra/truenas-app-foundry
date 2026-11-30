#!/bin/bash
# Generic executable-selection mechanics only; no custom emulator or production host.
set -Eeuo pipefail
umask 077
export LC_ALL=C
test "$EUID" = 0
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]]
[[ "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]]
test -c /dev/kvm
here="$(cd "$(dirname "$0")" && pwd)"
out="$1"; mkdir -p "$out"; chmod 755 "$out"
prefix="fdy-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
stock="$(readlink -f "$(command -v qemu-system-x86_64)")"
alt="/usr/bin/qemu-system-x86_64-$prefix"
missing="/usr/bin/qemu-system-x86_64-$prefix-missing"
test -x "$stock"; test ! -e "$alt"; test ! -e "$missing"
work="$(mktemp -d "/var/lib/libvirt/images/$prefix.XXXXXX")"
chmod 755 "$work"
v(){ virsh --connect qemu:///system "$@"; }
names=("$prefix-stock" "$prefix-alternate" "$prefix-negative")
owned=()
alt_owned=false
cleanup(){
  rc=$?
  trap - EXIT
  set +e
  bad=0
  for n in "${owned[@]}"; do
    if v dominfo "$n" >/dev/null 2>&1; then
      if [[ "$(v domstate "$n" 2>/dev/null)" != "shut off" ]]; then v destroy "$n" >/dev/null 2>&1 || bad=1; fi
      v undefine "$n" >/dev/null 2>&1 || bad=1
    fi
    if v dominfo "$n" >/dev/null 2>&1; then bad=1; fi
  done
  if [[ "$alt_owned" = true ]]; then rm -f -- "$alt" || bad=1; fi
  rm -rf -- "$work" || bad=1
  if [[ "$bad" = 0 ]]; then echo "PASS owned_cleanup" >> "$out/checks.txt"; else echo "FAIL owned_cleanup" >> "$out/checks.txt"; fi
  chmod -R a+rX "$out"
  if [[ "$rc" != 0 ]]; then exit "$rc"; fi
  exit "$bad"
}
trap cleanup EXIT
: > "$out/checks.txt"
mark(){ printf 'PASS %s\n' "$1" | tee -a "$out/checks.txt"; }
v version > "$out/libvirt-version.txt"
"$stock" --version > "$out/qemu-version.txt"
for n in "${names[@]}"; do if v dominfo "$n" >/dev/null 2>&1; then echo 'preexisting domain; refuse' >&2; exit 1; fi; done
# Create a distinct executable inode. Do not modify the packaged binary.
install -m 0755 "$stock" "$alt"
alt_owned=true
test "$(stat -Lc '%d:%i' "$stock")" != "$(stat -Lc '%d:%i' "$alt")"
hash="$(sha256sum "$stock" | cut -d' ' -f1)"
test "$(sha256sum "$alt" | cut -d' ' -f1)" = "$hash"
printf '%s\n' "$hash" > "$out/stock-executable.sha256"
mark distinct_same_byte_executables
nasm -f bin "$here/boot.asm" -o "$work/boot.raw"
test "$(stat -c %s "$work/boot.raw")" = 512
truncate -s 1M "$work/boot.raw"
chmod 644 "$work/boot.raw"
sha256sum "$work/boot.raw" | cut -d' ' -f1 > "$out/boot.sha256"
# All disks are generated, immutable and separately copied to avoid shared-disk locks.
for role in stock alternate negative; do cp "$work/boot.raw" "$work/$role.raw"; chmod 644 "$work/$role.raw"; done
xml(){
  local name="$1" exe="$2" disk="$3" serial="$4" file="$5"
  python3 - "$name" "$exe" "$disk" "$serial" "$file" <<'PY'
import sys,xml.etree.ElementTree as E
name,exe,disk,serial,file=sys.argv[1:]
d=E.Element('domain',type='kvm')
def add(p,t,val=None,**a):
    e=E.SubElement(p,t,a);e.text=val;return e
add(d,'name',name);add(d,'memory','128',unit='MiB');add(d,'vcpu','1')
o=add(d,'os');add(o,'type','hvm',arch='x86_64',machine='pc');add(o,'boot',dev='hd')
add(d,'on_poweroff','destroy');add(d,'on_reboot','destroy');add(d,'on_crash','destroy')
dev=add(d,'devices');add(dev,'emulator',exe)
di=add(dev,'disk',type='file',device='disk');add(di,'driver',name='qemu',type='raw')
add(di,'source',file=disk);add(di,'target',dev='vda',bus='virtio');add(di,'readonly')
s=add(dev,'serial',type='file');add(s,'source',path=serial);add(s,'target',type='isa-serial',port='0')
add(dev,'video');add(dev.find('video'),'model',type='none')
E.ElementTree(d).write(file,encoding='unicode')
PY
}
observe(){
  local n="$1" exe="$2" serial="$3" phase="$4" pid
  for _ in $(seq 1 60); do
    if grep -q '^FDY_PROFILE_BOOT' "$serial" 2>/dev/null; then break; fi
    test "$(v domstate "$n")" = running
    sleep 1
  done
  grep -q '^FDY_PROFILE_BOOT' "$serial"
  test "$(v domstate "$n")" = running
  pid="$(cat "/run/libvirt/qemu/$n.pid")"
  [[ "$pid" =~ ^[0-9]+$ ]]
  test "$(readlink "/proc/$pid/exe")" = "$exe"
  test "$(sha256sum "/proc/$pid/exe" | cut -d' ' -f1)" = "$hash"
  v dumpxml "$n" > "$work/$phase.observed.xml"
  python3 - "$work/$phase.observed.xml" "$exe" <<'PY'
import sys,xml.etree.ElementTree as E
d=E.parse(sys.argv[1]).getroot()
assert d.attrib['type']=='kvm' and d.findtext('devices/emulator')==sys.argv[2]
assert not d.findall('devices/interface')
PY
  v qemu-monitor-command "$n" '{"execute":"query-kvm"}' > "$work/$phase.kvm.json"
  v qemu-monitor-command "$n" '{"execute":"query-status"}' > "$work/$phase.status.json"
  python3 - "$work/$phase.kvm.json" "$work/$phase.status.json" <<'PY'
import json,sys
k,s=[json.load(open(p))['return'] for p in sys.argv[1:]]
assert k['enabled'] is True and k['present'] is True and s['running'] is True
PY
  printf '%s\n' "$pid" > "$work/$phase.pid"
  mark "$phase"
}
s="${names[0]}"; a="${names[1]}"; n="${names[2]}"
xml "$s" "$stock" "$work/stock.raw" "$work/stock.serial" "$work/stock.xml"
owned+=("$s")
v define "$work/stock.xml"; v start "$s"
observe "$s" "$stock" "$work/stock.serial" stock_actual_kvm_boot
xml "$a" "$alt" "$work/alternate.raw" "$work/alt.serial" "$work/alt.xml"
owned+=("$a")
v define "$work/alt.xml"; v start "$a"
observe "$a" "$alt" "$work/alt.serial" alternate_actual_kvm_boot
test "$(v domstate "$s")" = running
test "$(cat "$work/stock_actual_kvm_boot.pid")" != "$(cat "$work/alternate_actual_kvm_boot.pid")"
mark concurrent_distinct_processes
# This boot-sector-only fixture has no mounted filesystem. Power-off is deliberately
# not counted as graceful guest shutdown. Profile transition is stopped-only.
v destroy "$a"; test "$(v domstate "$a")" = "shut off"
test "$(v domstate "$s")" = running
xml "$a" "$stock" "$work/alternate.raw" "$work/switch.serial" "$work/switch.xml"
v define "$work/switch.xml"; v start "$a"
observe "$a" "$stock" "$work/switch.serial" stopped_profile_switch
test "$(v domstate "$s")" = running
v destroy "$a"; v undefine "$a"
# Same valid shape with an absent executable: either definition or startup must refuse.
xml "$n" "$missing" "$work/negative.raw" "$work/negative.serial" "$work/negative.xml"
owned+=("$n")
if v define "$work/negative.xml" >"$work/negative.log" 2>&1; then
  if v start "$n" >"$work/negative.log" 2>&1; then echo 'missing executable unexpectedly started' >&2; exit 1; fi
fi
grep -Fq "$missing" "$work/negative.log"
if v dominfo "$n" >/dev/null 2>&1; then
  test "$(v domstate "$n")" = "shut off"
  v undefine "$n"
fi
test ! -s "$work/negative.serial"
mark missing_emulator_refused
test "$(v domstate "$s")" = running
v destroy "$s"; v undefine "$s"
test "$(sha256sum "$stock" | cut -d' ' -f1)" = "$hash"
test "$(sha256sum "$alt" | cut -d' ' -f1)" = "$hash"
for role in stock alternate negative; do cmp "$work/boot.raw" "$work/$role.raw"; done
mark stock_and_fixture_bytes_preserved
for n in "${owned[@]}"; do if v dominfo "$n" >/dev/null 2>&1; then exit 1; fi; done
mark all_domains_absent

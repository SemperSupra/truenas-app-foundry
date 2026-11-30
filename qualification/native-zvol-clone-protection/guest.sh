#!/bin/bash
# Disposable synthetic clone only: a unique 32 MiB disk with exact known bytes.
# No user/media data, networking, or writes to the original source or SYSTEM.
set -u
export LC_ALL=C
nonce=$(cat /etc/fdy-fixture-nonce)
boot=$(cat /proc/sys/kernel/random/boot_id)
result=FAIL
probe() {
    local label size expected path before after
    read -r label size expected < <(grep '^dataa ' /etc/fdy-fixture-retained.tsv) || return 1
    [[ "$label" = dataa && "$size" = 33554432 && "$expected" =~ ^[0-9a-f]{64}$ ]] || return 1
    mapfile -t disks < <(lsblk -b -d -n -r -o PATH,SIZE,TYPE | awk -v sz="$size" '$2==sz && $3=="disk"{print $1}')
    [[ "$(printf '%s\n' "$disks[@]" | wc -l)" = 1 && -n "$disks" ]] || return 1
    path="$disks"
    [[ -b "$path" && "$(id -u)" = 0 && "$(blockdev --getsize64 "$path")" = "$size" ]] || return 1
    before=$(sha256sum "$path" | cut -d' ' -f1) || return 1
    [[ "$before" = "$expected" ]] || return 1
    local scratch
    scratch=$(mktemp -d /run/fdy-clone.XXXXXX) || return 1
    dd if="$path" of="$scratch/original" bs=512 count=1 status=none || return 1
    dd if=/dev/zero of="$scratch/zero" bs=512 count=1 status=none || return 1
    ! cmp -s "$scratch/original" "$scratch/zero" || return 1
    if dd if="$scratch/zero" of="$path" bs=512 count=1 conv=notrunc,fsync status=none 2>/dev/null; then
        dd if="$path" of="$scratch/readback" bs=512 count=1 status=none || return 1
        cmp -s "$scratch/zero" "$scratch/readback" || return 1
        dd if="$scratch/original" of="$path" bs=512 count=1 conv=notrunc,fsync status=none || return 1
        result=RW
    else
        # A guest-root attempt to clear its own flag must not bypass the barrier.
        blockdev --setrw "$path" >/dev/null 2>&1 || true
        if dd if="$scratch/zero" of="$path" bs=512 count=1 conv=notrunc,fsync status=none 2>/dev/null; then
            dd if="$scratch/original" of="$path" bs=512 count=1 conv=notrunc,fsync status=none || return 1
            return 1
        fi
        result=RO
    fi
    after=$(sha256sum "$path" | cut -d' ' -f1) || return 1
    [[ "$after" = "$expected" ]] || return 1
    rm -f "$scratch/original" "$scratch/zero" "$scratch/readback"
    rmdir "$scratch" || return 1
}
# Allow bounded udev readiness before the one actual write probe.
for i in $(seq 1 30); do
    if lsblk -b -d -n -r -o SIZE,TYPE | grep -qx '33554432 disk'; then break; fi
    sleep 1
done
if ! probe; then result=FAIL; fi
while :; do
    printf 'FDY_OCI %s %s %s RETAINED LOCKED\n' "$nonce" "$result" "$boot"
    sleep 5
done

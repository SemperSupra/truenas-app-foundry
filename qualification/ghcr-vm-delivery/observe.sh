#!/bin/bash
# One-shot PUBLIC SYNTHETIC VM control only; never use on a real volume.
# Reuses the previously qualified public outer-profile test vector. No user
# credential, path, device selector, network service, mount, format or repair.
set -Eeuo pipefail
umask 077
export LC_ALL=C
v=$(cat /etc/fdy-fixture-version)
nonce=$(cat /etc/fdy-fixture-nonce)
boot=$(cat /proc/sys/kernel/random/boot_id)
mapper=fdy-public-fixed-ro
phase=preflight
emit() { printf 'FDY_FIXED_RO %s %s %s %s\n' "$nonce" "$v" "$boot" "$1"; }
finish() {
    rc=$?
    if [[ $rc -ne 0 ]]; then
        # No blind close/retry after an uncertain effect. Disposable outer
        # harness must independently reconcile/retire this guest.
        emit "HOLD phase=$phase"
    fi
}
trap finish EXIT
[[ $(id -u) == 0 && ! -e /.dockerenv ]]
virt=$(systemd-detect-virt)
[[ "$virt" == kvm || "$virt" == qemu ]]
[[ "$nonce" =~ ^fdy[0-9]+\.[0-9]+$ && "$v" =~ ^0\.0\.1-rdte\.[0-9]+\.[0-9]+$ && "$boot" =~ ^[0-9a-f-]{36}$ ]]
[[ "$v" == "0.0.1-rdte.${nonce#fdy}" ]]
check_nonserving() {
    local swap_state smb_state
    swap_state=$(swapon --show --noheadings) || return 1
    [[ -z "$swap_state" ]] || return 1
    smb_state=$(systemctl show --property=ActiveState --value smbd.service) || return 1
    [[ "$smb_state" == inactive ]] || return 1
    if command -v veracrypt >/dev/null; then return 1; fi
    return 0
}
check_nonserving
test ! -e "/dev/mapper/$mapper" && test ! -L "/dev/mapper/$mapper"
declare -A devices sizes digests
phase=retained-enrollment
while read -r name bytes sha extra; do
    [[ "$name" == config || "$name" == dataa || "$name" == datab ]]
    [[ -z "${extra:-}" && "$bytes" =~ ^[1-9][0-9]{0,8}$ && "$sha" =~ ^[0-9a-f]{64}$ ]]
    [[ "$bytes" -le 67108864 && "$((bytes%512))" -eq 0 && ! -v "devices[$name]" ]]
    mapfile -t matches < <(lsblk -b -d -n -r -o PATH,SIZE,TYPE | awk -v sz="$bytes" '$2==sz && $3=="disk"{print $1}')
    [[ ${#matches[@]} == 1 ]]
    path="${matches[0]}"
    [[ "$path" =~ ^/dev/(vd[a-z]+|sd[a-z]+)$ && -b "$path" && ! -L "$path" ]]
    [[ $(blockdev --getsize64 "$path") == "$bytes" ]]
    for prior in "${devices[@]}"; do [[ "$prior" != "$path" ]]; done
    [[ $(sha256sum "$path" | cut -d' ' -f1) == "$sha" ]]
    devices[$name]="$path"; sizes[$name]="$bytes"; digests[$name]="$sha"
done < /etc/fdy-fixture-retained.tsv
[[ ${#devices[@]} == 3 && -v 'devices[config]' && -v 'devices[dataa]' && -v 'devices[datab]' ]]
verify_retained() {
    local slot dev
    for slot in config dataa datab; do
        dev="${devices[$slot]}"
        [[ -b "$dev" && $(blockdev --getsize64 "$dev") == "${sizes[$slot]}" ]]
        [[ $(sha256sum "$dev" | cut -d' ' -f1) == "${digests[$slot]}" ]]
    done
}
source="${devices[dataa]}"
phase=source-barrier
# No attempt to change the source's read-only policy: refusal is intentional
# if the outer native provider has not established it before this guest runs.
[[ $(blockdev --getro "$source") == 1 ]]
emit LOCKED_BEFORE
phase=read-only-open
# The following value is the PUBLIC upstream test-vector input from the
# already-qualified synthetic donor, not a user passphrase or real key.
printf '%s\n' aaaaaaaaaaaa | timeout -k 5s 90s cryptsetup tcryptOpen --readonly -h sha512 -c aes "$source" "$mapper" >/dev/null
udevadm settle --timeout=15
phase=read-only-observation
dev="/dev/mapper/$mapper"
[[ -b "$dev" && $(blockdev --getro "$dev") == 1 && $(blockdev --getro "$source") == 1 ]]
[[ $(blkid -p -o value -s UUID "$dev") == DEAD-BABE ]]
emit READ_ONLY_OUTER_OBSERVED
phase=close
timeout -k 5s 30s cryptsetup close "$mapper"
udevadm settle --timeout=15
phase=post-close
[[ ! -e "$dev" && ! -L "$dev" && $(blockdev --getro "$source") == 1 ]]
verify_retained
emit LOCKED_AFTER_RETAINED
# These are guest observations, not independently authenticated external
# effect/retirement witnesses or actual provider admission.

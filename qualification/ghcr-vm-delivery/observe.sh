#!/bin/bash
# Generic disposable fixture only. No management or network service.
set -u
export LC_ALL=C
v=$(cat /etc/fdy-fixture-version)
nonce=$(cat /etc/fdy-fixture-nonce)
boot=$(cat /proc/sys/kernel/random/boot_id)
inspect() {
    for c in cryptsetup dmsetup lsblk blkid ntfs-3g fsck.exfat smbd smbcontrol; do command -v "$c" >/dev/null || return 1; done
    [[ -z "$(swapon --show --noheadings)" ]] || return 1
    [[ ! -e /dev/mapper/fdy-tcrypt ]] || return 1
    ! systemctl is-active --quiet smbd.service || return 1
    ! command -v veracrypt >/dev/null || return 1
    ! command -v cloud-init >/dev/null || return 1
    ! command -v sshd >/dev/null || return 1
    ! command -v smbclient >/dev/null || return 1
    ! command -v gcc >/dev/null || return 1
    local name bytes sha path sum count=0
    while read -r name bytes sha; do
        mapfile -t matches < <(lsblk -b -d -n -r -o PATH,SIZE,TYPE | awk -v sz="$bytes" '$2==sz && $3=="disk"{print $1}')
        [[ "${#matches[@]}" = 1 ]] || return 1
        path="${matches[0]}"
        [[ -b "$path" ]] || return 1
        sum=$(sha256sum "$path" | cut -d' ' -f1) || return 1
        [[ "$sum" = "$sha" ]] || return 1
        count=$((count+1))
    done </etc/fdy-fixture-retained.tsv
    [[ "$count" = 3 ]]
}
while :; do
    if inspect; then printf 'FDY_OCI %s %s %s RETAINED LOCKED\n' "$nonce" "$v" "$boot"; else printf 'FDY_OCI %s %s FAIL\n' "$nonce" "$v"; fi
    sleep 5
done

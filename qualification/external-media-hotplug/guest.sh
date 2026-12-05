#!/bin/bash
# Public synthetic test observer. No real key, enrollment or auto-unlock policy.
set -Eeuo pipefail
export LC_ALL=C
umask 077
read -r partuuid luks_a fsuuid luks_b file_sha < /etc/fdy-attachment-spec
nonce=$(cat /etc/fdy-fixture-nonce)
[[ "$nonce" =~ ^fdy[0-9]+$ ]]
[[ "$partuuid" =~ ^[a-f0-9-]{36}$ && "$luks_a" =~ ^[a-f0-9-]{36}$ && "$fsuuid" =~ ^[a-f0-9-]{36}$ && "$luks_b" =~ ^[a-f0-9-]{36}$ && "$file_sha" =~ ^[a-f0-9]{64}$ ]]
w="/run/fdy-attachment"
mkdir -m 700 "$w";mkdir "$w/outer" "$w/a" "$w/b"
key="$w/public-test-vector"
printf 'public-attachment-vector:%s' "$nonce" > "$key"
ma="fdy-ext-a";mb="fdy-ext-b";loop=""
phase="entry"
mark(){ printf 'FDY_ATTACH %s %s\n' "$nonce" "$1" > /dev/ttyS0; }
retire(){
    local ok=0
    if mountpoint -q "$w/b"; then umount "$w/b" || ok=1; fi
    if [[ -e "/dev/mapper/$mb" ]]; then cryptsetup close "$mb" || ok=1; fi
    if [[ -n "$loop" ]]; then losetup -d "$loop" || ok=1; loop=""; fi
    if mountpoint -q "$w/a"; then umount "$w/a" || ok=1; fi
    if [[ -e "/dev/mapper/$ma" ]]; then cryptsetup close "$ma" || ok=1; fi
    if mountpoint -q "$w/outer"; then umount "$w/outer" || ok=1; fi
    return "$ok"
}
finish(){
    rc=$?
    trap - EXIT
    set +e
    retire; clean=$?
    rm -f "$key"
    if [[ "$rc" = 0 && "$clean" = 0 ]]; then mark PASS; else mark "FAIL_$phase"; fi
    systemctl poweroff --no-block
}
trap finish EXIT
disks(){ lsblk -dnro PATH,SERIAL,TYPE | awk -v s="$1" '$2==s && $3=="disk"{print $1}'; }
count(){ disks "$1" | awk 'END{print NR+0}'; }
locked(){ [[ ! -e "/dev/mapper/$ma" && ! -e "/dev/mapper/$mb" ]] && ! mountpoint -q "$w/outer" && ! mountpoint -q "$w/a" && ! mountpoint -q "$w/b"; }
wait_counts(){
    local end=$((SECONDS+120))
    while ((SECONDS<end)); do
        udevadm settle --timeout=5 || true
        if [[ "$(count FDYEXTA)" = "$1" && "$(count FDYEXTB)" = "$2" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
probe(){
    local stage="$1" apath bpath part file
    locked
    [[ "$(count FDYEXTA)" = 1 && "$(count FDYEXTB)" = 1 ]]
    apath="$(disks FDYEXTA)";bpath="$(disks FDYEXTB)"
    [[ -b "$apath" && -b "$bpath" && "$apath" != "$bpath" ]]
    [[ "$(blockdev --getro "$apath")" = 1 && "$(blockdev --getro "$bpath")" = 1 ]]
    [[ "$(blockdev --getsize64 "$apath")" = 134217728 && "$(blockdev --getsize64 "$bpath")" = 134217728 ]]
    part="$(lsblk -nr -o PATH,PARTUUID,TYPE "$apath" | awk -v p="$partuuid" 'tolower($2)==p && $3=="part"{print $1}')"
    [[ -b "$part" && "$(blockdev --getro "$part")" = 1 && "$(blockdev --getsize64 "$part")" = 67108864 ]]
    [[ "$(cryptsetup luksUUID "$part")" = "$luks_a" ]]
    [[ "$(blkid -p -s TYPE -o value "$bpath")" = ext4 && "$(blkid -p -s UUID -o value "$bpath")" = "$fsuuid" ]]
    locked
    mark "DISCOVERED_LOCKED_$stage"
    # Separate, explicitly preauthorized public test-vector operation, not
    # a product rule to unlock as a side effect of discovery.
    mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$bpath" "$w/outer"
    file="$w/outer/containers/volume.luks"
    [[ -d "$w/outer/containers" && ! -L "$w/outer/containers" && -f "$file" && ! -L "$file" ]]
    [[ "$(realpath -e "$file")" = "$file" && -L "$w/outer/containers/alias.luks" ]]
    [[ "$(sha256sum "$file" | cut -d' ' -f1)" = "$file_sha" && "$(stat -c %s "$file")" = 67108864 ]]
    loop="$(losetup --find --show --read-only --nooverlap "$file")"
    [[ "$loop" =~ ^/dev/loop[0-9]+$ && "$(blockdev --getro "$loop")" = 1 ]]
    [[ "$(cryptsetup luksUUID "$loop")" = "$luks_b" ]]
    cryptsetup open --readonly --type luks2 --key-file "$key" "$part" "$ma"
    cryptsetup open --readonly --type luks2 --key-file "$key" "$loop" "$mb"
    [[ "$(blockdev --getro "/dev/mapper/$ma")" = 1 && "$(blockdev --getro "/dev/mapper/$mb")" = 1 ]]
    mount -t ext4 -o ro,noload,nodev,nosuid,noexec "/dev/mapper/$ma" "$w/a"
    mount -t ext4 -o ro,noload,nodev,nosuid,noexec "/dev/mapper/$mb" "$w/b"
    [[ "$(cat "$w/a/payload")" = "public encrypted partition" && "$(cat "$w/b/payload")" = "public encrypted file" ]]
    # Explicit filesystem write negatives, never attempt to repair or format.
    if touch "$w/a/denied" 2>/dev/null || touch "$w/b/denied" 2>/dev/null; then return 1; fi
    retire
    locked
    if [[ "$stage" = FIRST ]]; then first_a="$apath";first_b="$bpath"
    else
        [[ "$first_a" != "$apath" && "$first_b" != "$bpath" ]]
        mark REORDERED_PATHS_IDENTITY_MATCH
    fi
    mark "EXACT_PAYLOAD_RELOCKED_$stage"
}
phase=initial_absent
locked
wait_counts 0 0
mark READY_ABSENT_LOCKED
phase=first_attachment
wait_counts 1 1
probe FIRST
phase=duplicate_identity
wait_counts 2 1
locked
# Both independently discovered devices advertise the same expected serial;
# there is no unique binding. The fixture does not choose either one.
mark DUPLICATE_REFUSED_LOCKED
phase=detach
wait_counts 0 0
locked
mark ABSENT_LOCKED
phase=reordered_attach
wait_counts 1 1
probe SECOND
phase=final_detach
wait_counts 0 0
locked
mark FINAL_ABSENT_LOCKED

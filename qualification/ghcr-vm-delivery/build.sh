#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C
test "${GITHUB_ACTIONS:-}" = true
out="$1"; here="$(cd "$(dirname "$0")" && pwd)"
test ! -e "$out" && test ! -L "$out"
mkdir -p "$out"
work="$(mktemp -d "$RUNNER_TEMP/ghcr-vm-build.XXXXXX")"
cid=""
cleanup() { if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi; sudo -n rm -rf -- "$work"; }
trap cleanup EXIT
export PYTHONPATH="$PWD"
source_sha=$(git rev-parse HEAD)
python3 "$here/contract.py" spec "$work/retained"
docker build --platform linux/amd64 -t fdy-minimal-rootfs:local -f "$here/Dockerfile.rootfs" "$here"
docker run --rm --network none fdy-minimal-rootfs:local dpkg-query -W -f='${Package}\t${Version}\t${Installed-Size}\n' >"$work/packages.tsv"
cid="$(docker create fdy-minimal-rootfs:local)"
mkdir "$work/root"
docker export "$cid" >"$work/rootfs.tar"
sudo -n tar --numeric-owner -xpf "$work/rootfs.tar" -C "$work/root"
rm -f "$work/rootfs.tar"
docker rm "$cid" >/dev/null; cid=""
sudo -n install -m 0644 "$work/retained/spec.tsv" "$work/root/etc/fdy-fixture-retained.tsv"
printf 'fdy%s.%s\n' "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" | sudo -n tee "$work/root/etc/fdy-fixture-nonce" >/dev/null
kernel="$(basename "$(find "$work/root/boot" -maxdepth 1 -name 'vmlinuz-*' -type f)")"
initrd="$(basename "$(find "$work/root/boot" -maxdepth 1 -name 'initrd.img-*' -type f)")"
test -n "$kernel" && test -n "$initrd"
cat >"$work/grub.cfg" <<EOF
set timeout=0
search --no-floppy --label FDYSYSTEM --set=root
linux /boot/$kernel root=LABEL=FDYSYSTEM ro console=tty0 console=ttyS0,115200n8
initrd /boot/$initrd
boot
EOF
grub-mkstandalone -O x86_64-efi --modules='part_gpt fat ext2 linux normal search search_label' -o "$work/BOOTX64.EFI" "boot/grub/grub.cfg=$work/grub.cfg"
truncate -s 64M "$work/esp.img"
mkfs.vfat -F 32 "$work/esp.img" >/dev/null
mmd -i "$work/esp.img" ::/EFI ::/EFI/BOOT
mcopy -i "$work/esp.img" "$work/BOOTX64.EFI" ::/EFI/BOOT/BOOTX64.EFI
for i in 1; do
  v="0.0.$i-rdte.$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT"
  dest="$out/v$i"; mkdir "$dest"
  printf '%s\n' "$v" | sudo -n tee "$work/root/etc/fdy-fixture-version" >/dev/null
  rm -f "$work/root.ext4" "$work/system.raw"
  truncate -s 1536M "$work/root.ext4"
  sudo -n mke2fs -q -F -t ext4 -L FDYSYSTEM -d "$work/root" "$work/root.ext4"
  truncate -s 6G "$work/system.raw"
  sgdisk --clear --new=1:2048:133119 --typecode=1:ef00 --new=2:133120:3278847 --typecode=2:8300 "$work/system.raw" >/dev/null
  sgdisk --verify "$work/system.raw"
  dd if="$work/esp.img" of="$work/system.raw" bs=1M seek=1 conv=notrunc,sparse status=none
  dd if="$work/root.ext4" of="$work/system.raw" bs=1M seek=65 conv=notrunc,sparse status=none
  qemu-img convert -f raw -O qcow2 -c "$work/system.raw" "$dest/system.qcow2"
  qemu-img check "$dest/system.qcow2"
  cp "$work/packages.tsv" "$dest/packages.tsv"
  python3 "$here/contract.py" make "$dest" "$work/retained/spec.json" "$v" "$source_sha"
  python3 "$here/contract.py" verify "$dest" "$work/retained/spec.json" "$v" "$source_sha"
  echo "BUILT_VERSION $v bytes=$(stat -c %s "$dest/system.qcow2")"
done
# Export the exact separate synthetic retained slots, not a second SYSTEM.
mkdir "$out/retained"
cp "$work/retained/"{config.raw,dataa.raw,datab.raw,spec.json,spec.tsv} "$out/retained/"
python3 "$here/contract.py" verify "$out/v1" "$out/retained/spec.json" "0.0.1-rdte.$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT" "$source_sha" >/dev/null

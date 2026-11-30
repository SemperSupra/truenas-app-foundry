#!/bin/bash
# Generic package-closure census only; not a bootable appliance, security or runtime verdict.
set -Eeuo pipefail
test "${GITHUB_ACTIONS:-}" = true
profile="$1"
out="$2"
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$out"
case "$profile" in
  debian-cloud) base=debian:13-slim; recipe=Debian; kernel=linux-image-cloud-amd64 ;;
  debian-full) base=debian:13-slim; recipe=Debian; kernel=linux-image-amd64 ;;
  alpine-virt) base=alpine:3.24; recipe=Alpine; kernel=linux-virt ;;
  alpine-full) base=alpine:3.24; recipe=Alpine; kernel=linux-lts ;;
  *) exit 2 ;;
esac
docker pull --platform linux/amd64 "$base"
pin="$(docker image inspect "$base" --format '{{index .RepoDigests 0}}')"
test -n "$pin"
printf '%s\n' "$pin" >"$out/base.txt"
docker image inspect "$base" --format '{{.Id}}' >"$out/base-id.txt"
docker build --platform linux/amd64 --build-arg "BASE=$pin" --build-arg "KERNEL=$kernel" -f "$here/Dockerfile.$recipe" -t fdy-footprint:local "$here"
docker image inspect fdy-footprint:local --format '{{.Id}}' >"$out/image-id.txt"
docker image inspect fdy-footprint:local --format '{{.Size}}' >"$out/oci-size.txt"
# These are stock package database records, not a bespoke inventory of the host.
if [[ "$recipe" = Debian ]]; then
  docker run --rm --network none fdy-footprint:local dpkg-query -W -f='${Package}\t${Version}\t${Installed-Size}\n' >"$out/packages.tsv"
else
  docker run --rm --network none fdy-footprint:local cat /lib/apk/db/installed >"$out/apk-db.txt"
fi
docker run --rm --network none fdy-footprint:local sh -ec '
 for c in cryptsetup dmsetup lsblk blkid mount smbd smbcontrol smbpasswd testparm ntfs-3g fsck.exfat; do
   printf "%s\t" "$c"; command -v "$c" || true
 done
' >"$out/primitives.tsv"
docker run --rm --network none fdy-footprint:local sh -ec '
 for d in /lib/modules /usr/lib/modules; do
   if [ -d "$d" ]; then find -L "$d" -type f -name "*.ko*" -print; fi
 done
' | sed 's@^/usr/lib/modules/@/lib/modules/@' | sort -u >"$out/kernel-modules.txt"
docker run --rm --network none fdy-footprint:local sh -ec '
 for f in /boot/config-*; do if [ -f "$f" ]; then echo "FILE $f"; cat "$f"; fi; done
' >"$out/kernel-config.txt"
cid="$(docker create fdy-footprint:local)"
tmp="$(mktemp -d "$RUNNER_TEMP/footprint.XXXXXX")"
trap 'docker rm "$cid" >/dev/null 2>&1 || true; rm -rf -- "$tmp"' EXIT
docker export "$cid" >"$tmp/rootfs.tar"
stat -c %s "$tmp/rootfs.tar" >"$out/rootfs-tar-bytes.txt"
gzip -n -1 -c "$tmp/rootfs.tar" >"$tmp/rootfs.tar.gz"
stat -c %s "$tmp/rootfs.tar.gz" >"$out/rootfs-gzip-bytes.txt"
python3 - "$out" "$profile" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]); profile=sys.argv[2]
if (d/"packages.tsv").exists():
    rows=[]
    for line in (d/"packages.tsv").read_text().splitlines():
        p,v,s=line.split("\t")
        rows.append((p,v,int(s or "0")*1024))
else:
    rows=[]
    for block in (d/"apk-db.txt").read_text().split("\n\n"):
        x={s[:1]:s[2:] for s in block.splitlines() if len(s)>2 and s[1]==":"}
        if "P" in x:rows.append((x["P"],x["V"],int(x.get("I","0"))))
    (d/"packages.tsv").write_text("".join(f"{p}\t{v}\t{s}\n" for p,v,s in sorted(rows)))
assert rows
names={p for p,v,s in rows}
mods=(d/"kernel-modules.txt").read_text().splitlines()
config=(d/"kernel-config.txt").read_text()
primitive=dict((s.split("\t",1)+[""])[:2] for s in (d/"primitives.tsv").read_text().splitlines())
driver_symbols=["CONFIG_BLK_DEV_DM","CONFIG_DM_CRYPT","CONFIG_BLK_DEV_LOOP","CONFIG_VIRTIO_BLK","CONFIG_SCSI_VIRTIO","CONFIG_SATA_AHCI","CONFIG_BLK_DEV_NVME","CONFIG_USB_STORAGE","CONFIG_USB_UAS","CONFIG_EXFAT_FS","CONFIG_NTFS3_FS","CONFIG_FUSE_FS","CONFIG_USB_XHCI_HCD"]
def symbol(s):
    for line in config.splitlines():
        if line.startswith(s+"="):return line.split("=",1)[1]
        if line=="# "+s+" is not set":return "n"
    return "UNKNOWN"
r={"scope":"stock package closure / rootfs census only; NOT bootable image, runtime qualification or security acceptance",
   "profile":profile,"package_install_mode":"apk-no-scripts-census-only" if profile.startswith("alpine-") else "normal-dpkg-install","base":(d/"base.txt").read_text().strip(),
   "oci_image_id":(d/"image-id.txt").read_text().strip(),
   "package_count":len(rows),"package_installed_bytes_sum":sum(s for _,_,s in rows),
   "exported_rootfs_tar_bytes":int((d/"rootfs-tar-bytes.txt").read_text()),
   "exported_rootfs_gzip1_bytes":int((d/"rootfs-gzip-bytes.txt").read_text()),
   "largest_packages":[{"package":p,"version":v,"bytes":s} for p,v,s in sorted(rows,key=lambda a:a[2],reverse=True)[:12]],
   "kernel_module_files":len(mods),"kernel_config":{s:symbol(s) for s in driver_symbols},
   "observed_commands":primitive,
   "selected_package_presence":{p:p in names for p in ["cloud-init","openssh-server","openssh","smbclient","samba-client","samba-ad-dc","samba-dc","python3","gcc","make"]}}
(d/"receipt.json").write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
print(json.dumps(r,indent=2,sort_keys=True))
PY

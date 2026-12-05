#!/bin/bash
# Prepare one run-owned vendor-verified Proxmox installer and read-only public payload.
set -Eeuo pipefail
umask 077
export LC_ALL=C
test "$GITHUB_ACTIONS" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test "$RUNNER_ENVIRONMENT" = github-hosted
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]]
w="$RUNNER_TEMP/proxmox-fixture"
test ! -e "$w"; mkdir -m 700 "$w"
phase=vendor_iso_download
receipt="$RUNNER_TEMP/proxmox-prepare.json"
test ! -e "$receipt"
trap 'rc=$?; python3 -c "import json,sys; print(json.dumps({\"phase\":sys.argv[1],\"exit_code\":int(sys.argv[2])}))" "$phase" "$rc" >"$receipt"; exit "$rc"' EXIT
src="$RUNNER_TEMP/native-image"
here="$(cd "$(dirname "$0")" && pwd)"
iso=proxmox-ve_9.3-1.iso
base=https://enterprise.proxmox.com/iso
curl -fsSL --max-time 600 "$base/$iso" -o "$w/$iso"
printf '%s  %s\n' cc4fc97b9ac3a5712ad5b665195753571923a18e11f5c2ebb113fdc29a50bd36 "$w/$iso" | sha256sum -c
phase=vendor_iso_dual_signature
curl -fsSL --max-time 60 "$base/$iso.asc" -o "$w/$iso.asc"
curl -fsSL --max-time 60 https://enterprise.proxmox.com/debian/proxmox-release-trixie.gpg -o "$w/release.gpg"
test "$(gpg --batch --show-keys --with-colons "$w/release.gpg" | awk -F: '$1=="fpr"{print $10;exit}')" = 24B30F06ECC1836A4E5EFECBA7BCD1420BFE778E
curl -fsSL --max-time 60 https://enterprise.proxmox.com/debian/proxmox-release-bookworm.gpg -o "$w/previous.gpg"
test "$(gpg --batch --show-keys --with-colons "$w/previous.gpg" | awk -F: '$1=="fpr"{print $10;exit}')" = F4E136C67CDCE41AE6DE6FC81140AF8F639E0C39
gpgv --status-fd 1 --keyring "$w/release.gpg" --keyring "$w/previous.gpg" "$w/$iso.asc" "$w/$iso" >"$w/signatures.status"
python3 - "$w/signatures.status" <<'PY'
import pathlib,sys
rows=pathlib.Path(sys.argv[1]).read_text().splitlines()
valid=[x.split()[2] for x in rows if x.startswith("[GNUPG:] VALIDSIG ")]
assert len(valid)==2 and set(valid)=={"24B30F06ECC1836A4E5EFECBA7BCD1420BFE778E","F4E136C67CDCE41AE6DE6FC81140AF8F639E0C39"}
assert not any(x.startswith(("[GNUPG:] BADSIG ","[GNUPG:] ERRSIG ","[GNUPG:] REVKEYSIG ","[GNUPG:] EXPKEYSIG ")) for x in rows)
print("VENDOR_ISO_BOTH_PINNED_SIGNATURES_VERIFIED")
PY
phase=public_payload_preparation
mkdir "$w/payload"
cp "$src/v1/system.qcow2" "$w/payload/system.qcow2"
for slot in config dataa datab; do cp "$src/$slot.raw" "$w/payload/$slot.raw"; done
python3 - "$src" "$w/payload" <<'PY'
import hashlib,json,pathlib,sys
s,d=map(pathlib.Path,sys.argv[1:])
v=json.loads((s/"registry-replay.json").read_text())
assert v["source_sha"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb" and v["versions"][0]["digest"]=="sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4"
spec=json.loads((s/"fixture-retained.json").read_text())
slots={"system":{"name":"system.qcow2","size":6442450944,"sha256":v["versions"][0]["system_sha256"]}}
slots.update({k:{"name":k+".raw","size":x["size"],"sha256":"sha256:"+x["sha256"]} for k,x in spec.items()})
assert set(slots)=={"system","config","dataa","datab"}
for k,x in slots.items():
    with (d/x["name"]).open("rb") as f:assert "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()==x["sha256"]
(d/"payload.json").write_text(json.dumps({"registry_manifest":v["versions"][0]["digest"],"source_revision":v["source_sha"],"slots":slots},sort_keys=True)+"\n")
PY
xorriso -as mkisofs -quiet -V FDYPAYLOAD -J -R -o "$w/payload.iso" "$w/payload"
rm -rf -- "$w/payload"
# Unique discarded password hash, never in receipt or console output.
pw_hash="$(openssl rand -hex 32 | openssl passwd -6 -stdin)"
cat > "$w/answer.toml" <<EOF
[global]
keyboard = "en-us"
country = "us"
fqdn = "fdy-pve-$GITHUB_RUN_ID.example.invalid"
mailto = "fixture@example.invalid"
timezone = "UTC"
root-password-hashed = "$pw_hash"
reboot-on-error = false
[network]
source = "from-dhcp"
[disk-setup]
filesystem = "ext4"
disk-list = ["vda"]
lvm.swapsize = 0
[first-boot]
source = "from-iso"
ordering = "fully-up"
EOF
unset pw_hash
install -m 0700 "$here/firstboot.py" "$w/firstboot.py"
image="fdy-pve-assistant:$GITHUB_RUN_ID"
phase=assistant_build
docker build --tag "$image" -f "$here/Dockerfile.assistant" "$here"
phase=answer_validation
docker run --rm --network none --mount "type=bind,src=$w,dst=/work" "$image" validate-answer /work/answer.toml >"$w/validate.log" 2>&1 || { echo ANSWER_VALIDATION_FAILED; exit 1; }
phase=automated_iso_preparation
docker run --rm --network none --mount "type=bind,src=$w,dst=/work" "$image" prepare-iso --fetch-from iso --answer-file /work/answer.toml --on-first-boot /work/firstboot.py --output /work/auto.iso /work/"$iso" >"$w/prepare.log" 2>&1 || { echo ISO_PREPARATION_FAILED; exit 1; }
test -s "$w/auto.iso"
rm -- "$w/answer.toml" "$w/$iso" "$w/$iso.asc" "$w/release.gpg" "$w/previous.gpg" "$w/signatures.status" "$w/validate.log" "$w/prepare.log"
# The derived ISO contains only a disposable synthetic root credential hash.
# It remains private to this runner and is never uploaded.
phase=automated_iso_prepared
echo AUTOMATED_ISO_PREPARED

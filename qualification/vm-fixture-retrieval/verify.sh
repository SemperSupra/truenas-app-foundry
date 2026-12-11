#!/bin/bash
# Fixed public artifact retrieval. No container start, VM, or TrueNAS access.
set -Eeuo pipefail
umask 077
export LC_ALL=C
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == SemperSupra/truenas-app-foundry && ${GITHUB_RUN_ATTEMPT:-} == 1 ]]
producer=$(realpath "$1")
out=$(realpath -m "$2")
[[ "$out" == "$RUNNER_TEMP/vm-fixture-retrieval.json" && ! -e "$out" && ! -L "$out" ]]
source=5a91bac3795813f5b73ae1282e99cb31c791c8fb
version=0.0.1-rdte.46445267839.1
repository=ghcr.io/sempersupra/foundry-native-vm-fixture
manifest=sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4
system=sha256:dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b
image="$repository@$manifest"
[[ $(git -C "$producer" rev-parse HEAD) == "$source" ]]
[[ -z $(git -C "$producer" status --porcelain) ]]
# A cached or foreign reference is not this run's owned input.
if docker image inspect "$image" >/dev/null 2>&1; then
    echo 'Existing image reference refused'; exit 1
fi
work=$(mktemp -d "$RUNNER_TEMP/vm-fixture-retrieval.XXXXXX")
export DOCKER_CONFIG="$work/auth"
mkdir -m 700 "$DOCKER_CONFIG" "$work/bundle"
cid=''
cleanup() {
    if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi
    docker image rm "$image" >/dev/null 2>&1 || true
    docker logout ghcr.io >/dev/null 2>&1 || true
    rm -rf -- "$work"
}
trap cleanup EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin >/dev/null
unset GH_TOKEN
docker pull --platform linux/amd64 "$image" >/dev/null
docker image inspect "$image" > "$work/image.json"
python3 - "$work/image.json" "$image" "$source" "$version" <<'PY'
import json,sys
path, image, source, version = sys.argv[1:]
rows = json.load(open(path, encoding='utf-8'))
assert len(rows) == 1
row = rows[0]
assert image in row['RepoDigests']
assert row['Os'] == 'linux' and row['Architecture'] == 'amd64'
assert 0 < row['Size'] <= 2 * 1024**3
labels = row['Config']['Labels']
assert labels['org.opencontainers.image.revision'] == source
assert labels['org.opencontainers.image.version'] == version
assert row['Config']['Cmd'] == ['/vm-bundle-not-executable']
PY
cid=$(docker create --network none "$image")
[[ $(docker inspect --format '{{.State.Status}}' "$cid") == created ]]
docker cp "$cid:/bundle/." "$work/bundle"
[[ $(docker inspect --format '{{.State.Status}}' "$cid") == created ]]
(
    cd "$producer"
    export PYTHONPATH="$producer"
    python3 qualification/ghcr-vm-delivery/contract.py spec "$work/spec"
    python3 qualification/ghcr-vm-delivery/contract.py verify "$work/bundle" "$work/spec/spec.json" "$version" "$source" > "$work/verified.json"
)
[[ "sha256:$(sha256sum "$work/bundle/system.qcow2" | cut -d' ' -f1)" == "$system" ]]
# Preserve metadata only; no container execution and no SYSTEM export.
docker rm "$cid" >/dev/null
if docker inspect "$cid" >/dev/null 2>&1; then echo 'Owned container retirement unproven'; exit 1; fi
cid=''
docker image rm "$image" >/dev/null
if docker image inspect "$image" >/dev/null 2>&1; then echo 'Owned image retirement unproven'; exit 1; fi
docker logout ghcr.io >/dev/null
python3 - "$work" "$out" "$image" "$source" "$system" <<'PY'
import json, pathlib, sys
root, out, image, source, system = sys.argv[1:]
root = pathlib.Path(root)
release = json.loads((root / 'verified.json').read_text())
meta = json.loads((root / 'image.json').read_text())[0]
assert release['envelope']['artifact']['sha256'] == system
receipt = {'classification': 'HISTORICAL_FIXTURE_RETRIEVED_NOT_ADMITTED',
           'image': image, 'source_sha': source, 'system_sha256': system,
           'image_config_id': meta['Id'], 'image_uncompressed_bytes': meta['Size'],
           'disk_bytes': release['disk_bytes'], 'virtual_bytes': release['virtual_bytes'],
           'materialization_identity': release['materialization_identity'],
           'package_contract_verified': True, 'container_never_started': True,
           'owned_container_retired': True, 'owned_image_reference_retired': True,
           'native_executed': False, 'read_only_effect_verified': False,
           'native_launch_authorized': False, 'product_acceptance_inferred': False}
# Stage receipt in owned scratch; promote only after scratch cleanup below.
(root / 'receipt.json').write_text(json.dumps(receipt, sort_keys=True, indent=2)+'\n')
PY
receipt=$(cat "$work/receipt.json")
rm -rf -- "$work"
[[ ! -e "$work" && ! -L "$work" ]]
trap - EXIT
(set -o noclobber; printf '%s\n' "$receipt" > "$out")
cat "$out"

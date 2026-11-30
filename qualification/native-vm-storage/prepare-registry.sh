#!/bin/bash
# Extract exact independently booted public fixture images. No package writes.
set -Eeuo pipefail
umask 077
export LC_ALL=C PYTHONPATH="$PWD"
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = "SemperSupra/truenas-app-foundry"
out="$1"; producer="$2"
source_sha=fe90bcb5aa3fcc023587edc0217dbc7ad5c8ebda
test "$(git -C "$producer" rev-parse HEAD)" = "$source_sha"
contract="$producer/qualification/ghcr-vm-delivery/contract.py"
repo=ghcr.io/sempersupra/foundry-native-vm-fixture
tags=(0.0.1-rdte.46425858935.1 0.0.2-rdte.46425858935.1)
digests=(sha256:1d59a701cc9790e14dd8bdb576b35c87a8eaeb6224e9f4228cc4a7b591e93cab sha256:0101cfe62942756a9051d6d8594c15fd34b7d29ddf63a15d814993a4f934b790)
systems=(sha256:b461f61f3e270c693116af5068ffc257f0475d1ee7455406e8024353e586b347 sha256:b2c86fb930213f1e28ddbfa52d20da59542db37d3723cde6e740defdc5992d76)
mkdir -p "$out"
export DOCKER_CONFIG="$(mktemp -d "$RUNNER_TEMP/native-ghcr-auth.XXXXXX")"
cid=""
cleanup() { if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi; docker logout ghcr.io >/dev/null 2>&1 || true; rm -rf -- "$DOCKER_CONFIG"; }
trap cleanup EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
unset GH_TOKEN
python3 "$contract" spec "$out"
mv "$out/spec.json" "$out/fixture-retained.json"
for i in 0 1; do
  tag="${tags[$i]}"; digest="${digests[$i]}"; disk="${systems[$i]}"
  observed="$(skopeo inspect --authfile "$DOCKER_CONFIG/config.json" --format '{{.Digest}}' "docker://$repo:$tag")"
  test "$digest" = "$observed"
  docker pull "$repo@$digest"
  cid="$(docker create --network none "$repo@$digest")"
  dest="$out/v$((i+1))"; mkdir "$dest"
  docker cp "$cid:/bundle/." "$dest"
  docker rm "$cid" >/dev/null; cid=""
  python3 "$contract" verify "$dest" "$out/fixture-retained.json" "$tag" "$source_sha" >/dev/null
  test "sha256:$(sha256sum "$dest/system.qcow2" | cut -d' ' -f1)" = "$disk"
  qemu-img check "$dest/system.qcow2"
  qemu-img info --output=json "$dest/system.qcow2" >"$out/image-v$((i+1)).json"
  python3 - "$out/image-v$((i+1)).json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
assert x["format"]=="qcow2" and x["virtual-size"]==6*1024**3 and not x.get("backing-filename")
PY
done
python3 - "$out" "$source_sha" "$repo" "${tags[@]}" "${digests[@]}" "${systems[@]}" <<'PY'
import json,pathlib,sys
d,source,repo,t1,t2,m1,m2,s1,s2=sys.argv[1:]
x={"schema":"public-native-registry-replay/v1","repository":repo,"source_sha":source,"versions":[{"tag":t,"digest":m,"system_sha256":s} for t,m,s in ((t1,m1,s1),(t2,m2,s2))]}
(pathlib.Path(d)/"registry-replay.json").write_text(json.dumps(x,indent=2)+"\n")
print(json.dumps(x,sort_keys=True))
PY

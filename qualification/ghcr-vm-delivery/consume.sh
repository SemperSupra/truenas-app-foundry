#!/bin/bash
set -Eeuo pipefail
umask 077
export LC_ALL=C PYTHONPATH="$PWD"
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = "SemperSupra/truenas-app-foundry"
repo=ghcr.io/sempersupra/foundry-native-vm-fixture
out="$1"; mkdir -p "$out"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d "$RUNNER_TEMP/fdy-registry-consumer.XXXXXX")"
export DOCKER_CONFIG="$work/auth"; mkdir -m 700 "$DOCKER_CONFIG"
pid=""; cid=""
cleanup() {
  if [[ -n "$pid" ]]; then sudo -n kill "$pid" 2>/dev/null || true; fi
  if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null 2>&1 || true; fi
  docker logout ghcr.io >/dev/null 2>&1 || true
  sudo -n rm -rf -- "$work"
}
trap cleanup EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
unset GH_TOKEN
test "$TAG1" = "0.0.1-rdte.$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT"
test "$TAG2" = "0.0.2-rdte.$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT"
for digest in "$DIGEST1" "$DIGEST2"; do [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]; done
test "$DIGEST1" != "$DIGEST2"
skopeo list-tags --authfile "$DOCKER_CONFIG/config.json" "docker://$repo" >"$work/tags.json"
# Bounded synthetic release channel only; tags are discovery, never apply identity.
python3 - "$work/tags.json" "$TAG1" "$TAG2" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
a,b=sys.argv[2:]
assert a in x["Tags"] and b in x["Tags"]
print("UPDATE_DISCOVERED",a,"->",b)
PY
python3 "$here/contract.py" spec "$work/retained"
source_sha=$(git rev-parse HEAD)
for i in 1 2; do
  t="TAG$i"; tag="${!t}"; d="DIGEST$i"; digest="${!d}"
  observed="$(skopeo inspect --authfile "$DOCKER_CONFIG/config.json" --format '{{.Digest}}' "docker://$repo:$tag")"
  test "$digest" = "$observed"
  docker pull "$repo@$digest"
  # Never run the OCI package. Extract only its fixed data directory.
  cid="$(docker create --network none "$repo@$digest")"
  dest="$work/v$i"; mkdir "$dest"
  docker cp "$cid:/bundle/." "$dest"
  docker rm "$cid" >/dev/null; cid=""
  docker image inspect "$repo@$digest" --format '{{json .Config.Labels}}' >"$work/labels$i.json"
  python3 - "$work/labels$i.json" "$tag" "$source_sha" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
assert x["org.opencontainers.image.source"]=="https://github.com/SemperSupra/truenas-app-foundry"
assert x["org.opencontainers.image.version"]==sys.argv[2] and x["org.opencontainers.image.revision"]==sys.argv[3]
PY
  python3 "$here/contract.py" verify "$dest" "$work/retained/spec.json" "$tag" "$source_sha" >"$out/release-v$i.json"
  qemu-img info --output=json "$dest/system.qcow2" >"$out/image-v$i.json"
  qemu-img check "$dest/system.qcow2"
  python3 - "$out/image-v$i.json" <<'PY'
import json,sys
i=json.load(open(sys.argv[1]))
assert i["format"]=="qcow2" and i["virtual-size"]==6*1024**3 and not i.get("backing-filename")
PY
done
python3 - "$out" <<'PY'
import json,pathlib,sys
p=pathlib.Path(sys.argv[1]); a,b=[json.loads((p/f"release-v{i}.json").read_text()) for i in (1,2)]
assert a["retained_layout"]==b["retained_layout"]
assert a["materialization_identity"]!=b["materialization_identity"]
assert a["envelope"]["artifact"]["sha256"]!=b["envelope"]["artifact"]["sha256"]
print("DISTINCT_SYSTEM_IDENTITIES SAME_RETAINED_CONTRACT")
PY
verify_retained() {
  python3 - "$work/retained" <<'PY'
import hashlib,json,pathlib,sys
d=pathlib.Path(sys.argv[1])
for k,v in json.loads((d/"spec.json").read_text()).items():
    p=d/(k+".raw")
    assert p.stat().st_size==v["size"]
    with p.open("rb") as f: assert hashlib.file_digest(f,"sha256").hexdigest()==v["sha256"]
PY
}
boot() {
  local i="$1" phase="$2" tagvar="TAG$1" tag nonce log marker overlay vars
  tag="${!tagvar}"; nonce="fdy$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT"
  overlay="$work/$phase.qcow2"; vars="$work/$phase-vars.fd"; log="$work/$phase.log"
  qemu-img create -q -f qcow2 -F qcow2 -b "$work/v$i/system.qcow2" "$overlay"
  cp /usr/share/OVMF/OVMF_VARS_4M.fd "$vars"
  touch "$log"
  sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 1536 \
    -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
    -drive "if=pflash,format=raw,file=$vars" \
    -drive "file=$overlay,format=qcow2,if=virtio" \
    -drive "file=$work/retained/config.raw,format=raw,if=virtio,readonly=on" \
    -drive "file=$work/retained/dataa.raw,format=raw,if=virtio,readonly=on" \
    -drive "file=$work/retained/datab.raw,format=raw,if=virtio,readonly=on" \
    -nic none -display none -monitor "unix:$work/$phase.monitor,server=on,wait=off" -serial "file:$log" \
    -daemonize -pidfile "$work/$phase.pid"
  pid="$(sudo -n cat "$work/$phase.pid")"
  for _ in $(seq 1 120); do
    if grep -F "FDY_OCI $nonce $tag " "$log" | grep -q 'RETAINED LOCKED'; then break; fi
    sudo -n kill -0 "$pid" 2>/dev/null || break
    sleep 2
  done
  marker="$(grep -F "FDY_OCI $nonce $tag " "$log" | grep -m1 'RETAINED LOCKED' | sed -E 's/^.*(FDY_OCI .*RETAINED LOCKED).*$/\1/' | tr -d '\r')" || { tail -n 30 "$log" | grep -Ei 'FDY_OCI|error|fail|root|panic' || true; return 1; }
  printf '%s %s\n' "$phase" "$marker" >>"$out/boots.txt"
  # ACPI request, not host signal: distinguish guest shutdown from cleanup.
  sudo -n python3 - "$work/$phase.monitor" <<'PY'
import socket,sys
with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(5)
    s.connect(sys.argv[1])
    s.sendall(b"system_powerdown\n")
PY
  for _ in $(seq 1 120); do if ! sudo -n kill -0 "$pid" 2>/dev/null; then break; fi; sleep 1; done
  if sudo -n kill -0 "$pid" 2>/dev/null; then echo "ACPI_SHUTDOWN_TIMEOUT $phase"; tail -n 40 "$log"; return 1; fi
  printf "PASS ACPI graceful shutdown %s\n" "$phase" | tee -a "$out/shutdown.txt"
  pid=""
  rm -f "$overlay" "$vars"
  verify_retained
  python3 "$here/contract.py" verify "$work/v$i" "$work/retained/spec.json" "$tag" "$source_sha" >/dev/null
  printf 'PASS %s retained bytes and immutable SYSTEM\n' "$phase"
}
boot 1 install
boot 2 update
# Same desired digest is a no-op in this bounded discovery/plan fixture.
test "$(skopeo inspect --authfile "$DOCKER_CONFIG/config.json" --format '{{.Digest}}' "docker://$repo:$TAG2")" = "$DIGEST2"
echo 'PASS same admitted digest -> NOOP (transport plan only)'
boot 1 rollback
python3 - "$out" "$TAG1" "$TAG2" "$DIGEST1" "$DIGEST2" <<'PY'
import json,pathlib,re,sys
p=pathlib.Path(sys.argv[1]);a,b,d1,d2=sys.argv[2:]
lines=(p/"boots.txt").read_text().splitlines()
assert len(lines)==3
ids=[]
for line,phase,v in zip(lines,("install","update","rollback"),(a,b,a)):
    m=re.fullmatch(re.escape(phase)+r" FDY_OCI fdy[0-9]+\.[0-9]+ "+re.escape(v)+r" ([a-f0-9-]{36}) RETAINED LOCKED",line)
    assert m,line
    ids.append(m[1])
assert len(set(ids))==3
r={"scope":"public OCI transport plus direct UEFI VM fixture only; NOT nested TrueNAS or product qualification","classification":"EXECUTED_PASSED","versions":[{"tag":a,"digest":d1},{"tag":b,"digest":d2}],"checks":["registry_discovery","manifest_digest_pin","payload_and_contract_verification","three_distinct_guest_boots","update","same_digest_transport_noop","rollback","retained_full_bytes","original_system_bytes","acpi_graceful_guest_exit"],"boot_ids":ids}
(p/"receipt.json").write_text(json.dumps(r,indent=2)+"\n")
print(json.dumps(r,indent=2))
PY

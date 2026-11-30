#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "$GITHUB_REPOSITORY" = "SemperSupra/truenas-app-foundry"
repo=ghcr.io/sempersupra/foundry-native-vm-fixture
out="$1"
export DOCKER_CONFIG="$RUNNER_TEMP/fdy-publish-auth"
mkdir -m 700 "$DOCKER_CONFIG"
trap 'docker logout ghcr.io >/dev/null 2>&1 || true; rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
unset GH_TOKEN
for i in 1 2; do
  tag="0.0.$i-rdte.$GITHUB_RUN_ID.$GITHUB_RUN_ATTEMPT"
  dest="$out/v$i"
  # Run/attempt namespace and a preflight: never overwrite an existing version.
  if docker manifest inspect "$repo:$tag" >/dev/null 2>&1; then echo "Refusing existing version $tag"; exit 1; fi
  docker build --platform linux/amd64 -t "$repo:$tag" \
    --label org.opencontainers.image.source=https://github.com/SemperSupra/truenas-app-foundry \
    --label "org.opencontainers.image.revision=$(git rev-parse HEAD)" \
    --label "org.opencontainers.image.version=$tag" \
    --label "org.opencontainers.image.description=Public synthetic VM delivery fixture; not runnable as a container" \
    -f - "$dest" <<'DOCKER'
FROM scratch
COPY system.qcow2 release.json packages.tsv /bundle/
CMD ["/vm-bundle-not-executable"]
DOCKER
  docker push "$repo:$tag" | tee "$out/push-v$i.log"
  digest="$(skopeo inspect --authfile "$DOCKER_CONFIG/config.json" --format '{{.Digest}}' "docker://$repo:$tag")"
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  grep -F "$digest" "$out/push-v$i.log"
  printf 'tag%s=%s\ndigest%s=%s\n' "$i" "$tag" "$i" "$digest" >>"$GITHUB_OUTPUT"
  printf 'PUBLISHED %s@%s version=%s\n' "$repo" "$digest" "$tag"
done

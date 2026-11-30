#!/bin/bash
# Bounded public upstream regular-file header comparison. No mapping/host disks.
set -Eeuo pipefail
umask 077
export LC_ALL=C
test "$GITHUB_ACTIONS" = true
test "$GITHUB_REPOSITORY" = SemperSupra/truenas-app-foundry
test "$(id -u)" != 0
out="$1"
mkdir -p "$out"
out="$(realpath "$out")"
work="$(mktemp -d "$RUNNER_TEMP/tcrypt-kdf.XXXXXX")"
phase=init
finish() {
  local rc=$?
  trap - EXIT
  rm -rf -- "$work"
  printf '%s\n' "phase=$phase exit=$rc" > "$out/terminal.txt"
  test ! -e "$work" && echo 'owned_cleanup=true' >> "$out/terminal.txt"
  exit "$rc"
}
trap finish EXIT
stable=25d1fb4892b0390dba18a044342a8f4b18f03068
development=ee1c86745a7333a8e97c85b63541b92af9a2e331
build() {
  local label="$1" commit="$2" src_blob="$3" vector_blob="$4"
  phase="fetch-$label"
  git init -q "$work/$label"
  git -C "$work/$label" remote add origin https://github.com/mbroz/cryptsetup.git
  git -C "$work/$label" -c protocol.file.allow=never fetch --depth=1 origin "$commit"
  git -C "$work/$label" checkout -q --detach FETCH_HEAD
  test "$(git -C "$work/$label" rev-parse HEAD)" = "$commit"
  test "$(git -C "$work/$label" rev-parse HEAD:lib/tcrypt/tcrypt.c)" = "$src_blob"
  test "$(git -C "$work/$label" hash-object lib/tcrypt/tcrypt.c)" = "$src_blob"
  test "$(git -C "$work/$label" hash-object tests/tcrypt-images.tar.xz)" = "$vector_blob"
  printf '%s %s %s %s\n' "$label" "$commit" "$src_blob" "$vector_blob" >> "$out/source.txt"
  phase="build-$label"
  (
    cd "$work/$label"
    ./autogen.sh
    ./configure --disable-asciidoc --disable-ssh-token --disable-external-tokens --disable-nls --enable-libargon2
    make -j2 cryptsetup
    ./cryptsetup --version
  ) > "$out/build-$label.log" 2>&1 || { tail -n 40 "$out/build-$label.log"; return 1; }
  "$work/$label/cryptsetup" --version >> "$out/versions.txt"
}
dpkg-query -W gcc make libssl-dev libdevmapper-dev libargon2-dev libjson-c-dev > "$out/build-packages.txt"
build stable "$stable" a0bb49fbd104d285a7649e554de6b2cb0115185d 388c142663a75bd01391e411ea717ed94603a756
build development "$development" 7f187006f96da2f2dd0b6dfed318cdde6dd63d27 f431393ad321749da327f6362be1a7348d2421f3
phase=vectors
mkdir "$work/vectors"
tar -xJf "$work/development/tests/tcrypt-images.tar.xz" -C "$work/vectors" --no-same-owner --no-same-permissions
sha256sum "$work/development/tests/tcrypt-images.tar.xz" | cut -d' ' -f1 > "$out/vector-archive.sha256"
dir="$work/vectors/tcrypt-images"
test -d "$dir"
# Select exact cipher/KDF profiles from upstream test-vector names. Never inspect a host device.
choose() {
  local pattern="$1"
  find "$dir" -maxdepth 1 -type f -name "$pattern" -print | LC_ALL=C sort | sed -n '1p'
}
old="$(choose 'vc_*-sha512-xts-aes')"
if [[ -z "$old" ]]; then old="$(choose 'vc_*-sha512-xts-aes-hidden')"; fi
modern="$(choose 'vc_*-argon2id-xts-aes')"
if [[ -z "$modern" ]]; then modern="$(choose 'vc_*-argon2id-xts-aes-hidden')"; fi
pim="$(choose 'vcpim_1_*-argon2id-xts-aes')"
if [[ -z "$pim" ]]; then pim="$(choose 'vcpim_1_*-argon2id-xts-aes-hidden')"; fi
hidden="$(choose 'vc_*-argon2id-xts-aes-hidden')"
test -n "$old" && test -n "$modern" && test -n "$pim"
printf 'old=%s\nmodern=%s\npim=%s\nhidden=%s\n' "$(basename "$old")" "$(basename "$modern")" "$(basename "$pim")" "$(basename "$hidden")" > "$out/vectors.txt"
test -f "$old" && test -f "$modern" && test -f "$pim"
pim_value="$(basename "$pim" | sed -nE 's/^vcpim_1_([0-9]+).*/\1/p')"
[[ "$pim_value" =~ ^[0-9]{1,3}$ ]]
# Use public known fixture passwords only, never accept external inputs.
check() {
  local label="$1" bin="$2" image="$3" hash="$4" pw="$5" expect="$6"
  shift 6
  phase="$label"
  test -f "$image" && test ! -L "$image"
  local before after rc
  before="$(sha256sum "$image" | cut -d' ' -f1)"
  set +e
  printf '%s\n' "$pw" | timeout -k 5s 120s "$bin" tcryptDump -h "$hash" -c aes "$@" "$image" > "$work/header.txt" 2>&1
  rc=$?
  set -e
  after="$(sha256sum "$image" | cut -d' ' -f1)"
  printf '%s rc=%s before=%s after=%s\n' "$label" "$rc" "$before" "$after" >> "$out/checks.txt"
  test "$before" = "$after"
  if [[ "$expect" = allow ]]; then
    test "$rc" -eq 0
    if [[ "$hash" = argon2id ]]; then grep -Eq '^PBKDF:[[:space:]]+Argon2id' "$work/header.txt"; fi
  else
    # Distinguish an ordinary CLI/header refusal from signal/timeout; no credential
    # inference for older source that lacks the requested KDF.
    [[ "$rc" = 1 || "$rc" = 2 ]]
  fi
  printf '%s PASS\n' "$label" >> "$out/checks.txt"
  rm -f "$work/header.txt"
}
sb="$work/stable/cryptsetup"
db="$work/development/cryptsetup"
check stable-old-positive "$sb" "$old" sha512 aaaaaaaaaaaa allow
check development-old-positive "$db" "$old" sha512 aaaaaaaaaaaa allow
check stable-modern-refused "$sb" "$modern" argon2id aaaaaaaaaaaa deny
check development-modern-positive "$db" "$modern" argon2id aaaaaaaaaaaa allow
check development-pim-positive "$db" "$pim" argon2id cccccccccccccccccccc allow --veracrypt-pim "$pim_value"
check development-modern-wrong-password "$db" "$modern" argon2id wrong-public-fixture-password deny
if [[ -n "$hidden" ]]; then
  check development-hidden-positive "$db" "$hidden" argon2id bbbbbbbbbbbb allow --tcrypt-hidden
else
  echo 'development-hidden NOT_AVAILABLE_IN_SELECTED_UPSTREAM_PROFILE' >> "$out/checks.txt"
fi
phase=complete

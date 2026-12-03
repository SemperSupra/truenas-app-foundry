#!/bin/bash
set -Eeuo pipefail
umask 077
test "$GITHUB_ACTIONS" = true
test -c /dev/kvm
test -w /dev/kvm
out="$1"; mkdir -p "$out"; out="$(realpath "$out")"
here="$(cd "$(dirname "$0")" && pwd)"
w="$(mktemp -d "$RUNNER_TEMP/mobile-smb.XXXXXX")"
guest_pid=""; emulator_pid=""
phase=preflight
stage(){ phase="$1"; printf "%s\n" "$phase" >> "$out/phases.txt"; }
stage sdk-discovery
finish(){
  rc=$?
  trap - EXIT
  set +e
  if [[ -n "$emulator_pid" ]]; then
    adb -s emulator-5554 emu kill >/dev/null 2>&1 || true
    kill "$emulator_pid" 2>/dev/null || true; wait "$emulator_pid" 2>/dev/null || true
  fi
  if [[ -n "$guest_pid" ]]; then kill "$guest_pid" 2>/dev/null || true; wait "$guest_pid" 2>/dev/null || true; fi
  if [[ -f "$w/guest.receipt" ]]; then tr -d '\r' < "$w/guest.receipt" | grep '^FDY_MOBILE ' > "$out/server.txt" || true; fi
  printf "exit=%s phase=%s\n" "$rc" "$phase" > "$out/execution-status.txt"
  rm -rf "$w"
  exit "$rc"
}
trap finish EXIT
# The emulator is an actual Android OS; this shell-UID library probe is not an app UI or SAF permission test.
export ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/usr/local/lib/android/sdk}}"
if [[ ! -d "$ANDROID_HOME" || ! -w "$ANDROID_HOME" ]]; then export ANDROID_HOME="$w/sdk"; mkdir -p "$ANDROID_HOME"; fi
export ANDROID_SDK_ROOT="$ANDROID_HOME"
toolbin="$ANDROID_HOME/cmdline-tools/latest/bin"
if [[ ! -x "$toolbin/sdkmanager" || ! -x "$toolbin/avdmanager" ]]; then
  stage sdk-vendor-acquisition
  curl -fsSL --retry 3 https://dl.google.com/android/repository/commandlinetools-linux-15859902_latest.zip -o "$w/sdk-tools.zip"
  echo "4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583  $w/sdk-tools.zip" | sha256sum -c -
  unzip -q "$w/sdk-tools.zip" -d "$w/sdk-tools"
  toolbin="$w/sdk-tools/cmdline-tools/bin"
fi
test -x "$toolbin/sdkmanager" && test -x "$toolbin/avdmanager"
export PATH="$toolbin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
"$toolbin/sdkmanager" --version > "$out/sdkmanager-version.txt"
stage sdk-packages
set +o pipefail
yes | "$toolbin/sdkmanager" --sdk_root="$ANDROID_HOME" --licenses >/dev/null
license_rc=$?
set -o pipefail
test "$license_rc" = 0
"$toolbin/sdkmanager" --sdk_root="$ANDROID_HOME" --install 'platform-tools' 'platforms;android-35' 'build-tools;35.0.0' 'system-images;android-35;google_apis;x86_64' emulator >/dev/null
test -x "$ANDROID_HOME/build-tools/35.0.0/d8"
stage avd-create
echo no | "$toolbin/avdmanager" create avd --force --name fdy-mobile --package 'system-images;android-35;google_apis;x86_64' >/dev/null
stage dependencies
mvn -B -f "$here/pom.xml" org.apache.maven.plugins:maven-dependency-plugin:3.8.1:copy-dependencies -DoutputDirectory="$w/libs" >/dev/null
mkdir "$w/classes" "$w/dex"
stage java-compile
javac -source 8 -target 8 -cp "$w/libs/*:$ANDROID_HOME/platforms/android-35/android.jar" -d "$w/classes" "$here/MobileProbe.java"
jar cf "$w/probe.jar" -C "$w/classes" .
stage dex-compile
"$ANDROID_HOME/build-tools/35.0.0/d8" --min-api 26 --lib "$ANDROID_HOME/platforms/android-35/android.jar" --output "$w/dex" "$w/probe.jar" "$w/libs/"*.jar
# Bundle all dex files in one jar for Android runtime class path.
(cd "$w/dex" && zip -q "$w/probe-dex.jar" classes*.dex)
sha256sum "$w/libs/"*.jar | sed "s|$w/libs/||" > "$out/dependencies.sha256"
stage guest-acquire
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
curl -fsSL --retry 3 "$base" -o "$w/base.qcow2"
test "$(openssl dgst -sha512 -binary "$w/base.qcow2" | base64 -w0 | tr -d '=')" = '9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
qemu-img convert -f qcow2 -O qcow2 "$w/base.qcow2" "$w/guest.qcow2"; qemu-img resize "$w/guest.qcow2" 5G
mkdir "$w/seed"; cp "$here/guest.sh" "$w/seed/user-data"
printf 'instance-id: fdy-mobile-server\nlocal-hostname: fdy-mobile-server\n' > "$w/seed/meta-data"
xorriso -as mkisofs -quiet -V cidata -J -R -o "$w/seed.iso" "$w/seed"
stage launch-guests
# Fixed serial belongs only to this disposable standard runner.
test -z "$(adb devices | awk '$1=="emulator-5554"{print $1}')"
qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 -drive "file=$w/guest.qcow2,format=qcow2,if=virtio" \
  -drive "file=$w/seed.iso,format=raw,media=cdrom,readonly=on" -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:1445-:1445,hostfwd=tcp:127.0.0.1:18081-:18081 \
  -display none -monitor none -serial "file:$w/guest.serial" -serial "file:$w/guest.receipt" -no-reboot & guest_pid=$!
emulator -avd fdy-mobile -port 5554 -no-window -no-audio -no-snapshot -wipe-data -no-boot-anim -gpu swiftshader_indirect -cores 2 -memory 2048 >"$w/emulator.log" 2>&1 & emulator_pid=$!
timeout 180s adb -s emulator-5554 wait-for-device
for n in {1..120}; do if [[ "$(adb -s emulator-5554 shell getprop sys.boot_completed | tr -d '\r')" = 1 ]]; then break; fi; sleep 2; done
test "$(adb -s emulator-5554 shell getprop sys.boot_completed | tr -d '\r')" = 1
python3 - <<'PY'
import socket,time
for _ in range(240):
    try:
        with socket.create_connection(("127.0.0.1",18081),timeout=2) as s:
            s.sendall(b"PING\n");s.shutdown(socket.SHUT_WR)
            if s.recv(16)==b"OK\n":break
    except OSError:pass
    time.sleep(2)
else:raise SystemExit("encrypted server not ready")
PY
stage android-probe
adb -s emulator-5554 push "$w/probe-dex.jar" /data/local/tmp/fdy-mobile-probe.jar >/dev/null
set +e
timeout 240s adb -s emulator-5554 shell 'CLASSPATH=/data/local/tmp/fdy-mobile-probe.jar app_process /system/bin fixture.MobileProbe' >"$w/client.log" 2>&1
rc=$?
set -e
tr -d '\r' < "$w/client.log" | grep '^FDY_MOBILE_CLIENT ' > "$out/client.txt" || true
test "$rc" = 0
grep -qx 'FDY_MOBILE_CLIENT RESULT PASS' "$out/client.txt"
grep -qx 'FDY_MOBILE_CLIENT PASS encrypted-library-rw' "$out/client.txt"
grep -qx 'FDY_MOBILE_CLIENT PASS share-readonly-denial' "$out/client.txt"
stage server-retirement
for attempt in {1..180}; do
  if ! kill -0 "$guest_pid" 2>/dev/null; then break; fi
  sleep 1
done
if kill -0 "$guest_pid" 2>/dev/null; then
  printf '%s\n' 'guest-exit-timeout' > "$out/retirement-status.txt"
  exit 1
fi
wait "$guest_pid"; guest_pid=""
printf '%s\n' 'guest-natural-exit-zero' > "$out/retirement-status.txt"
tr -d '\r' < "$w/guest.receipt" | grep '^FDY_MOBILE ' > "$out/server.txt"
python3 - "$out/server.txt" <<'PY'
import pathlib,sys
lines=pathlib.Path(sys.argv[1]).read_text().splitlines()
required=["PASS smbd-process-group-isolated","PASS independent-server-payload-and-no-denied-file","PASS smbd-retired-listener-absent","PASS filesystem-unmounted","PASS mapper-closed","PASS loop-retired","PASS owned-cleanup","RESULT PASS","PHASE guest-poweroff"]
markers=["FDY_MOBILE "+x for x in required]
assert all(lines.count(x)==1 for x in markers)
positions=[lines.index(x) for x in markers]
assert positions==sorted(positions) and not any(x.startswith("FDY_MOBILE RESULT FAIL") for x in lines)
PY
printf '%s\n' 'EXECUTED_PASSED: Android runtime library interoperability; not native Files UI, SAF, hardware energy or product qualification' > "$out/result.txt"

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
  # Retain only fixed diagnostic categories from synthetic emulator output.
  if [[ -f "$w/emulator.log" ]]; then
    python3 - "$w/emulator.log" "$out/emulator-diagnostics.json" <<'PY'
import json,pathlib,re,sys
s=pathlib.Path(sys.argv[1]).read_text(errors="replace").lower()
patterns={"kvm_permission":r"(kvm|acceleration).*(permission denied|not accessible|not supported)","graphics_backend":r"(invalid|unknown|unsupported).*(gpu|swiftshader)|(gpu|swiftshader).*(invalid|unknown|unsupported)","avd_image":r"(avd|system image).*(not found|missing|invalid)","port_conflict":r"address already in use|port.*already.*use","disk_space":r"no space left|not enough disk space","fatal":r"fatal:|panic:|segmentation fault"}
pathlib.Path(sys.argv[2]).write_text(json.dumps({"log_nonempty":bool(s),"categories":[k for k,p in patterns.items() if re.search(p,s)]},sort_keys=True)+"\n")
PY
  fi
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
stage emulator-loader-preflight
# The previous exact run failed loading libpulse.so.0 before execution.
# Probe the actual emulator launcher and retain bounded, non-secret loader
# evidence; no fallback to another binary or weaker runtime profile.
dpkg-query -W -f='${Package} ${Version}\n' libpulse0 > "$out/emulator-runtime-package.txt"
ldconfig -p | grep 'libpulse.so.0 ' > "$out/pulse-library.txt"
test -x "$ANDROID_HOME/emulator/emulator"
test -x "$ANDROID_HOME/emulator/qemu/linux-x86_64/qemu-system-x86_64"
stage emulator-preflight
if timeout 30s "$ANDROID_HOME/emulator/emulator" -version > "$w/emulator-version.log" 2>&1; then
  head -n 1 "$w/emulator-version.log" > "$out/emulator-version.txt"
else
  rc=$?
  printf 'version-exit=%s\n' "$rc" > "$out/emulator-loader-status.txt"
  python3 - "$w/emulator-version.log" "$out/emulator-loader-missing.json" <<'PY'
import json,pathlib,re,sys
s=pathlib.Path(sys.argv[1]).read_text(errors="replace")
names=sorted(set(re.findall(r"error while loading shared libraries: ([A-Za-z0-9._+-]+):",s)))
pathlib.Path(sys.argv[2]).write_text(json.dumps({"missing_sonames":names[:32]},sort_keys=True)+"\n")
PY
  exit "$rc"
fi
timeout 30s "$ANDROID_HOME/emulator/emulator" -accel-check > "$w/accel-check.log" 2>&1
grep -Eqi 'KVM.*(installed|usable)' "$w/accel-check.log"
printf '%s\n' 'kvm-acceleration-admitted' > "$out/acceleration.txt"
timeout 30s "$ANDROID_HOME/platform-tools/adb" start-server >/dev/null
stage launch-guests
# Fixed serial belongs only to this disposable standard runner.
test -z "$(adb devices | awk '$1=="emulator-5554"{print $1}')"
qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 -drive "file=$w/guest.qcow2,format=qcow2,if=virtio" \
  -drive "file=$w/seed.iso,format=raw,media=cdrom,readonly=on" -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:1445-:1445,hostfwd=tcp:127.0.0.1:18081-:18081 \
  -display none -monitor none -serial "file:$w/guest.serial" -serial "file:$w/guest.receipt" -no-reboot & guest_pid=$!
stage launch-emulator
# Current vendor documentation deprecates swiftshader_indirect; select
# documented software renderer explicitly. No disabled SELinux or TCG fallback.
"$ANDROID_HOME/emulator/emulator" -avd fdy-mobile -port 5554 -no-window -no-audio -no-snapshot -wipe-data -no-boot-anim -accel on -gpu swiftshader -cores 2 -memory 2048 >"$w/emulator.log" 2>&1 & emulator_pid=$!
stage adb-device-registration
registered=0
for n in {1..90}; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then stage emulator-exited-before-registration; exit 1; fi
  if timeout 4s adb -s emulator-5554 get-state 2>/dev/null | grep -Fxq device; then registered=1; break; fi
  sleep 2
done
test "$registered" = 1
stage android-boot-completion
booted=0
for n in {1..120}; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then stage emulator-exited-before-boot; exit 1; fi
  if [[ "$(timeout 5s adb -s emulator-5554 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)" = 1 ]]; then booted=1; break; fi
  sleep 2
done
test "$booted" = 1
test "$(adb -s emulator-5554 shell getprop ro.build.version.sdk | tr -d '\r')" = 35
test "$(adb -s emulator-5554 shell getenforce | tr -d '\r')" = Enforcing
stage encrypted-server-readiness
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
required=["PASS smbd-owned-unit-active","PASS independent-server-payload-and-no-denied-file","PASS smbd-retired-listener-absent","PASS filesystem-unmounted","PASS mapper-closed","PASS loop-retired","PASS owned-cleanup","RESULT PASS","PHASE guest-poweroff"]
markers=["FDY_MOBILE "+x for x in required]
assert all(lines.count(x)==1 for x in markers)
positions=[lines.index(x) for x in markers]
assert positions==sorted(positions) and not any(x.startswith("FDY_MOBILE RESULT FAIL") for x in lines)
PY
printf '%s\n' 'EXECUTED_PASSED: Android runtime library interoperability; not native Files UI, SAF, hardware energy or product qualification' > "$out/result.txt"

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
  # The exact startup exit is recorded before cleanup; do not confuse it with an intentional termination.
  if [[ -f "$w/emulator.log" ]]; then
    python3 - "$w/emulator.log" "$out/emulator-diagnostics.json" <<'PY'
import json,pathlib,re,sys
s=pathlib.Path(sys.argv[1]).read_text(errors="replace").lower()
patterns={"kvm_permission":r"(kvm|acceleration).*(permission denied|not accessible|not supported)","graphics_backend":r"(invalid|unknown|unsupported).*(gpu|swiftshader)|(gpu|swiftshader).*(invalid|unknown|unsupported)","avd_image":r"(avd|system image).*(not found|missing|invalid)","port_conflict":r"address already in use|port.*already.*use","disk_space":r"no space left|not enough disk space","fatal":r"fatal:|panic:|segmentation fault"}
patterns.update({
 "unknown_option":r"unknown (?:command.line )?option|unrecognized option|invalid option",
 "qt_platform":r"could not (?:load|find|initialize).*(?:qt|platform plugin)|no qt platform plugin|qt\.qpa",
 "vulkan_egl":r"(?:vulkan|egl|opengl|gles).*(?:failed|error|cannot|could not|not found|unavailable)|(?:failed|cannot|could not).*(?:vulkan|egl|opengl|gles)",
 "missing_library":r"error while loading shared libraries|cannot open shared object file|dlopen.*(?:failed|error)",
 "avd_lock":r"another emulator instance|multiple emulators with the same avd|failed to acquire.*lock|already running",
 "avd_unknown_name":r"unknown avd name",
 "avd_missing_ini":r"there is no file.*\.ini|no .*\.ini file|cannot find.*\.ini",
 "avd_search_path":r"directories are searched|android_avd_home|android_user_home|android_sdk_home",
 "avd_path_resolution":r"cannot find.*avd|cannot locate.*avd|unable to find.*avd|no avd found",
 "invalid_gpu_mode":r"invalid gpu mode|gpu mode.*not supported|unsupported gpu mode",
 "sdk_path":r"(?:sdk path|sdk root|android_home|android_sdk_root).*(?:not set|not found|invalid|does not exist|not defined)",
 "permission":r"permission denied|access denied|operation not permitted",
 "file_absence":r"no such file or directory|does not exist",
 "hardware_profile":r"hardware profile|hardware configuration|invalid.*device",
 "unsupported_arch":r"unsupported (?:architecture|cpu|abi)|requires.*(?:x86|arm64)",

 "memory_limit":r"cannot allocate memory|not enough (?:ram|memory)|out of memory|insufficient memory|memory size.*(?:invalid|minimum)",
 "kvm_init":r"failed to (?:initialize|open).*kvm|kvm.*(?:failed|error)|kvm_create_vm|acceleration.*(?:failed|error)",
 "image_path":r"broken avd system path|cannot find avd system path|missing kernel|cannot find.*(?:kernel|ramdisk|system\.img)",
 "configuration":r"invalid (?:configuration|avd|parameter)|failed to (?:load|read|parse).*config",
 "crash_signal":r"abort(?:ed|ing)|sigsegv|sigabrt|segmentation fault",
 "adb":r"adb.*(?:failed|error|cannot|could not)",
 "emulator_binary":r"cannot find.*qemu|missing.*qemu.*binary|failed to launch.*qemu",
})
lines=s.splitlines()
missing=sorted(set(re.findall(r"error while loading shared libraries: ([a-z0-9._+-]{1,120}):",s)))[:32]
options=[x for x in ("-avd","-port","-no-window","-no-audio","-no-snapshot","-wipe-data","-no-boot-anim","-accel","-gpu","-cores","-memory","-verbose") if any(x in l and re.search(patterns["unknown_option"],l) for l in lines)]
categories=[k for k,p in patterns.items() if re.search(p,s)]
# Only retain ordered occurrences of fixed public diagnostic vocabulary.
# No original line, path, arbitrary value, hostname, env value, or token is emitted.
phrases=("unknown avd name","there is no file","directories are searched","android_avd_home","android_user_home","android_sdk_home","android_emulator_home","android_sdk_root","android_home","list-avds","fdy-mobile.ini","invalid gpu mode","unsupported gpu mode","permission denied","no such file or directory","failed to initialize","failed to open","cannot find","not found","not supported","does not exist","unable to","requires","system image","system path","hardware profile","kernel","ramdisk","vulkan","egl","swiftshader","kvm","qt","qemu","sdk","avd","memory","disk space","error","fatal","panic")
phrase_re=re.compile(r"(?<![a-z0-9_])(?:"+"|".join(re.escape(x) for x in sorted(phrases,key=len,reverse=True))+r")(?![a-z0-9_])")
error_signatures=[phrase_re.findall(l)[:24] for l in lines if re.search(r"^\s*(error|fatal)\s*[|:]|^panic:",l)][:16]
severity={k:sum(bool(re.search(r"^\s*"+k+r"\s*[|:]",l)) for l in lines) for k in ("error","fatal","warning")}
pathlib.Path(sys.argv[2]).write_text(json.dumps({"log_nonempty":bool(s),"line_count":len(lines),"categories":categories,"severity_counts":severity,"error_signatures":error_signatures,"missing_sonames":missing,"rejected_launch_options":options},sort_keys=True)+"\n")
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
stage avd-discovery-admission
# Distinguish the prior seven-line early exit from a boot/runtime failure.
# Vendor documents -list-avds and the AVD directory search order.
avd_census(){
  local label="$1" crc=0 present=0
  timeout 30s "$ANDROID_HOME/emulator/emulator" -list-avds > "$w/avd-list.txt" 2>"$w/avd-list.err" || crc=$?
  if [[ "$crc" = 0 ]] && grep -Fxq fdy-mobile "$w/avd-list.txt"; then present=1; fi
  printf '%s exit=%s expected_name_present=%s\n' "$label" "$crc" "$present" >> "$out/avd-admission.txt"
  if [[ "$crc" != 0 ]]; then return 2; fi
  [[ "$present" = 1 ]]
}
if avd_census inherited; then
  :
else
  census_rc=$?
  # A failed census is not proof of absence. Only a successful missing-name census can authorize repair.
  test "$census_rc" = 1
  stage avd-owned-directory-repair
  # Only repair the observed lookup mismatch. Do not fall back on a different image.
  export ANDROID_USER_HOME="$w/android-user"
  export ANDROID_EMULATOR_HOME="$ANDROID_USER_HOME"
  export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
  unset ANDROID_SDK_HOME
  mkdir -p "$ANDROID_AVD_HOME"
  echo no | "$toolbin/avdmanager" create avd --name fdy-mobile --path "$ANDROID_AVD_HOME/fdy-mobile.avd" --package 'system-images;android-35;google_apis;x86_64' >/dev/null
  test -f "$ANDROID_AVD_HOME/fdy-mobile.ini"
  test -f "$ANDROID_AVD_HOME/fdy-mobile.avd/config.ini"
  avd_census owned
fi
timeout 30s "$ANDROID_HOME/platform-tools/adb" start-server >/dev/null
stage isolated-emulator-preflight
# Fixed serial belongs only to this disposable standard runner.
test -z "$(adb devices | awk '$1=="emulator-5554"{print $1}')"
# Start Android alone to distinguish emulator launch failure from concurrent
# guest pressure. No storage guest is created before Android admission.
python3 - "$out/host-resources.json" <<'PY'
import json,pathlib,shutil,sys,os
mem={}
for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
    p=line.split()
    if p[0] in ("MemTotal:","MemAvailable:","SwapFree:"):mem[p[0][:-1]]=int(p[1])
events={}
for name in ("memory.events","memory.max","memory.current"):
    p=pathlib.Path("/sys/fs/cgroup")/name
    if p.is_file():
        value=p.read_text().strip()
        if name=="memory.events":
            events[name]={k:int(v) for k,v in (l.split() for l in value.splitlines())}
        else:events[name]=int(value) if value.isdigit() else ("unlimited" if value=="max" else None)
pathlib.Path(sys.argv[1]).write_text(json.dumps({"mem_kib":mem,"available_disk_bytes":shutil.disk_usage(os.environ["RUNNER_TEMP"]).free,"cpu_count":os.cpu_count(),"root_cgroup":events},sort_keys=True)+"\n")
PY
record_emulator_exit(){
  local erc=0
  wait "$emulator_pid" || erc=$?
  printf 'emulator_exit=%s\n' "$erc" > "$out/emulator-exit.txt"
  emulator_pid=""
}
stage launch-emulator
# Current vendor documentation deprecates swiftshader_indirect; select
# documented software renderer explicitly. No disabled SELinux or TCG fallback.
"$ANDROID_HOME/emulator/emulator" -avd fdy-mobile -port 5554 -no-window -no-audio -no-snapshot -wipe-data -no-boot-anim -accel on -gpu swiftshader -cores 2 -memory 2048 -verbose >"$w/emulator.log" 2>&1 & emulator_pid=$!
stage adb-device-registration
registered=0
for n in {1..90}; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then stage emulator-exited-before-registration; record_emulator_exit; exit 1; fi
  if timeout 4s adb -s emulator-5554 get-state 2>/dev/null | grep -Fxq device; then registered=1; break; fi
  sleep 2
done
test "$registered" = 1
stage android-boot-completion
booted=0
for n in {1..120}; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then stage emulator-exited-before-boot; record_emulator_exit; exit 1; fi
  if [[ "$(timeout 5s adb -s emulator-5554 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)" = 1 ]]; then booted=1; break; fi
  sleep 2
done
test "$booted" = 1
test "$(adb -s emulator-5554 shell getprop ro.build.version.sdk | tr -d '\r')" = 35
test "$(adb -s emulator-5554 shell getenforce | tr -d '\r')" = Enforcing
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
stage launch-storage-guest-after-android-admission
qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 -drive "file=$w/guest.qcow2,format=qcow2,if=virtio" \
  -drive "file=$w/seed.iso,format=raw,media=cdrom,readonly=on" -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:1445-:1445,hostfwd=tcp:127.0.0.1:18081-:18081 \
  -display none -monitor none -serial "file:$w/guest.serial" -serial "file:$w/guest.receipt" -no-reboot & guest_pid=$!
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

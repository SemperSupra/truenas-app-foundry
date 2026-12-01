#!/bin/bash
set -Eeuo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test -c /dev/kvm
mode="$1"; out="$2"; profile="$3"
case "$profile" in direct|native-seal|wg|wg-seal|esp) ;; *) exit 2;; esac
case "$mode" in iscsi|smb|nfs) ;; *) exit 2;; esac
mkdir -p "$out"
out="$(realpath "$out")"
here="$(cd "$(dirname "$0")" && pwd)"
w="$(mktemp -d "$RUNNER_TEMP/dual-storage.XXXXXX")"
sp= cp=
finish(){
  rc=$?
  trap - EXIT
  set +e
  for role in server client; do
    if [[ -f "$w/$role.pid" ]]; then
      pid="$(cat "$w/$role.pid")"
      # Only kill the exact QEMU process owning this run's image.
      if sudo -n test -r "/proc/$pid/cmdline" && sudo -n cat "/proc/$pid/cmdline" | tr '\0' ' ' | grep -Fq "file=$w/$role.qcow2,"; then sudo -n kill -TERM "$pid"; fi
    fi
    if [[ -f "$w/$role.receipt" ]]; then
      tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_WIRE (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|OFFLOAD|DIAG) ' > "$out/$role.txt" || true
    fi
  done
  [[ -z "$sp" ]] || wait "$sp" 2>/dev/null
  [[ -z "$cp" ]] || wait "$cp" 2>/dev/null
  rm -rf "$w"
  exit "$rc"
}
trap finish EXIT
base=https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2
expected='9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ'
curl -fsSL --retry 3 "$base" -o "$w/base.qcow2"
test "$(openssl dgst -sha512 -binary "$w/base.qcow2" | base64 -w0 | tr -d '=')" = "$expected"
sha256sum "$w/base.qcow2" | cut -d' ' -f1 > "$out/base.sha256"
# Per-job synthetic transport credentials, never in the evidence directory.
if [[ "$profile" = wg || "$profile" = wg-seal ]]; then
  for role in server client; do wg genkey > "$w/$role.key"; wg pubkey < "$w/$role.key" > "$w/$role.pub"; done
elif [[ "$profile" = esp ]]; then
  openssl rand -hex 36 > "$w/esp-a"; openssl rand -hex 36 > "$w/esp-b"
fi
for role in server client; do
  qemu-img convert -f qcow2 -O qcow2 "$w/base.qcow2" "$w/$role.qcow2"
  qemu-img resize "$w/$role.qcow2" 7G
  mkdir "$w/$role.seed"
  cp "$here/guest.sh" "$w/$role.seed/user-data"
  cp "$here/"{measure.py,transport.sh} "$w/$role.seed/"
  printf '%s\n' "$profile" > "$w/$role.seed/profile"
  if [[ "$profile" = wg || "$profile" = wg-seal ]]; then
    other=server; [[ "$role" != server ]] || other=client
    cp "$w/$role.key" "$w/$role.seed/local.key"; cp "$w/$other.pub" "$w/$role.seed/peer.pub"
  elif [[ "$profile" = esp ]]; then cp "$w/"{esp-a,esp-b} "$w/$role.seed/"; fi
  printf '%s\n' "$role" > "$w/$role.seed/role"
  printf '%s\n' "$mode" > "$w/$role.seed/mode"
  printf 'instance-id: fdy-load-%s-%s\nlocal-hostname: fdy-load-%s\n' "$GITHUB_RUN_ID" "$role" "$role" > "$w/$role.seed/meta-data"
  xorriso -as mkisofs -quiet -V cidata -J -R -o "$w/$role.iso" "$w/$role.seed"
  touch "$w/$role.receipt"
done
launch(){
  role="$1"; link="$2"; mac="$3"
  timeout -k 15s 1080s sudo -n qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 2048 \
    -drive "file=$w/$role.qcow2,format=qcow2,if=virtio,cache=none" \
    -drive "file=$w/$role.iso,format=raw,media=cdrom,readonly=on" \
    -nic user,model=virtio-net-pci -netdev "socket,id=bench,$link" \
    -device "virtio-net-pci,netdev=bench,mac=$mac" -display none -monitor none \
    -serial "file:$w/$role.serial" -serial "file:$w/$role.receipt" -pidfile "$w/$role.pid" -no-reboot
}
# Private point-to-point Ethernet via host loopback only; no external storage forwarding.
launch server listen=127.0.0.1:38276 52:54:00:12:34:01 & sp=$!
for n in {1..100}; do [[ ! -s "$w/server.pid" ]] || break; kill -0 "$sp"; sleep .2; done
test -s "$w/server.pid"
launch client connect=127.0.0.1:38276 52:54:00:12:34:02 & cp=$!
set +e
wait "$cp"; c=$?; cp=
wait "$sp"; s=$?; sp=
set -e
printf 'server_exit=%s\nclient_exit=%s\n' "$s" "$c" > "$out/exits.txt"
for role in server client; do tr -d '\r' < "$w/$role.receipt" | grep -E '^FDY_WIRE (RESULT|PHASE|PACKAGE|KERNEL|METRIC|READY|PASS|OFFLOAD|DIAG) ' > "$out/$role.txt" || true; done
python3 - "$out" "$mode" "$profile" "$s" "$c" <<'PY'
import json,pathlib,sys
d=pathlib.Path(sys.argv[1]);mode,profile=sys.argv[2:4];r={}
expected={"idle","write","read","metadata"}
for role in ("server","client"):
    lines=(d/f"{role}.txt").read_text().splitlines()
    metrics=[json.loads(x.removeprefix("FDY_WIRE METRIC ")) for x in lines if x.startswith("FDY_WIRE METRIC ")]
    r[role]={"passed":"FDY_WIRE RESULT PASS" in lines and f"FDY_WIRE PASS {role}-payload" in lines and "FDY_WIRE PASS transport-configured" in lines,"samples":metrics,"last_phase":next((x for x in reversed(lines) if x.startswith("FDY_WIRE PHASE ")),None)}
    if mode=="smb" and profile in ("wg","wg-seal"):
        marker="smb-tunnel-only-listener" if role=="server" else "smb-tunnel-mount"
        r[role]["tunnel_binding_observed"]="FDY_WIRE PASS "+marker in lines
        r[role]["passed"] &= r[role]["tunnel_binding_observed"]
    r[role]["diagnostic_categories"]=[x.removeprefix("FDY_WIRE DIAG ") for x in lines if x.startswith("FDY_WIRE DIAG ")]
    r[role]["traffic_ok"]=len(metrics)==4 and {m["scenario"] for m in metrics}==expected and all(m["capture"]["kernel_drops"]==0 for m in metrics)
    for m in metrics:
        if m["scenario"]=="idle":continue
        cls=m["capture"]["classes"]
        if profile in ("wg","wg-seal"): ok=cls.get("wireguard_udp",0)>0 and cls.get("storage_tcp",0)==0
        elif profile=="esp":ok=cls.get("esp",0)>0 and cls.get("storage_tcp",0)==0
        else:ok=cls.get("storage_tcp",0)>0
        r[role]["traffic_ok"] &= ok
ok=all(int(x)==0 for x in sys.argv[4:]) and all(x["passed"] and x["traffic_ok"] for x in r.values())
receipt={"protocol":mode,"profile":profile,"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED","scope":"two Debian guests, fixed 32MiB direct-I/O transfers and synthetic metadata, matched inner MTU 1420, virtual Ethernet frame capture not physical wire; static ESP benchmark only; metadata summaries only; not security certification or product qualification", "roles":r}
(d/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")
print(json.dumps(receipt,indent=2));sys.exit(0 if ok else 1)
PY

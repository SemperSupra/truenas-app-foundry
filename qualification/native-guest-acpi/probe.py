#!/usr/bin/env python3
"""Read-only public fixture ACPI diagnostic; not a native lifecycle acceptance test."""
import hashlib,json,os,pathlib,re,socket,subprocess,sys,time

d=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve()
assert os.environ.get("GITHUB_ACTIONS")=="true"
assert os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry"
assert d.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
assert out.parent==d.parent
release=json.loads((d/"registry-replay.json").read_text())
spec=json.loads((d/"fixture-retained.json").read_text())
i=int(sys.argv[3]); assert i in (1,2)
assert release["source_sha"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb"
v=release["versions"][i-1]
assert v["digest"]==("sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4","sha256:e06147721fb7fb11ebf7f7e46b0fb6946685b121018ef1171e184d90cc872303")[i-1]
image=d/f"v{i}/system.qcow2"
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def retained():
    return all(sha(d/(k+".raw"))==s["sha256"] for k,s in spec.items())
assert "sha256:"+sha(image)==v["system_sha256"] and retained()
out.mkdir(exist_ok=True)
report={"scope":"public synthetic exact-image direct QEMU ACPI diagnostic only","release":v,"classification":"INCOMPLETE","events":[]}
pkgs={}
for line in (d/f"v{i}/packages.tsv").read_text().splitlines():
    cols=line.split("\t")
    if len(cols)>=2:pkgs[cols[0]]=cols[1]
report["package_census"]={k:pkgs.get(k) for k in ("systemd","systemd-sysv","libpam-systemd","dbus","dbus-daemon","dbus-broker","acpid")}
overlay=d/f"acpi-{i}-overlay.qcow2"
sock=d/f"acpi-{i}.qmp"
serial=d/f"acpi-{i}.serial"
vars=d/f"acpi-{i}-vars.fd"
proc=None
s=None
try:
    subprocess.run(["qemu-img","create","-f","qcow2","-F","qcow2","-b",str(image),str(overlay)],check=True)
    vars.write_bytes(pathlib.Path("/usr/share/OVMF/OVMF_VARS_4M.fd").read_bytes())
    args=["qemu-system-x86_64","-enable-kvm","-cpu","host","-smp","2","-m","1536","-no-reboot",
          "-drive","if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
          "-drive",f"if=pflash,format=raw,file={vars}",
          "-drive",f"file={overlay},format=qcow2,if=virtio",
          "-nic","none","-display","none","-monitor","none","-serial",f"file:{serial}",
          "-qmp",f"unix:{sock},server=on,wait=off"]
    for k in ("config","dataa","datab"):
        args+=["-drive",f"file={d/(k+'.raw')},format=raw,if=virtio,readonly=on"]
    proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    deadline=time.monotonic()+240
    marker=re.compile(rb"FDY_OCI fdy46445267839\.1 "+re.escape(v["tag"].encode())+rb" ([0-9a-f-]{36}) RETAINED LOCKED")
    while time.monotonic()<deadline and proc.poll() is None:
        m=marker.search(serial.read_bytes()[-262144:]) if serial.exists() else None
        if m:
            report["boot_id"]=m.group(1).decode()
            break
        time.sleep(1)
    if "boot_id" not in report:raise RuntimeError("boot oracle absent")
    s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    s.settimeout(10);s.connect(str(sock));f=s.makefile("rb")
    def recv():
        line=f.readline()
        if not line:raise EOFError("QMP closed")
        return json.loads(line)
    def send(command):
        s.sendall((json.dumps({"execute":command,"id":command})+"\n").encode())
    assert "QMP" in recv()
    send("qmp_capabilities")
    assert "return" in recv()
    send("system_powerdown")
    report["powerdown_requested"]=True
    deadline=time.monotonic()+120
    # Poll the socket in short bounded intervals without buffered-reader timeout corruption.
    import select
    f.close()
    s.setblocking(False)
    pending=b""
    while time.monotonic()<deadline:
        ready,_,_=select.select([s],[],[],1)
        if ready:
            try: chunk=s.recv(65536)
            except BlockingIOError:continue
            if not chunk:break
            pending+=chunk
            if len(pending)>1048576:raise RuntimeError("oversized QMP")
            while b"\n" in pending:
                line,pending=pending.split(b"\n",1)
                item=json.loads(line)
                if item.get("id")=="system_powerdown":
                    assert "return" in item
                    report["powerdown_ack"]=True
                if item.get("event") in ("POWERDOWN","SHUTDOWN"):
                    data=item.get("data",{})
                    report["events"].append({"event":item["event"],"guest":data.get("guest"),"reason":data.get("reason")})
        if proc.poll() is not None and not ready:break
    try:rc=proc.wait(timeout=5)
    except subprocess.TimeoutExpired:rc=None
    report["exit_code_before_cleanup"]=rc
    report["retained_unchanged"]=retained()
    report["system_unchanged"]="sha256:"+sha(image)==v["system_sha256"]
    guest_shutdown=any(e["event"]=="SHUTDOWN" and e["guest"] is True and e["reason"]=="guest-shutdown" for e in report["events"])
    if rc==0 and guest_shutdown and report.get("powerdown_ack") and report["retained_unchanged"] and report["system_unchanged"]:
        report["classification"]="GRACEFUL_GUEST_SHUTDOWN"
    elif rc is None and report.get("powerdown_ack"):
        report["classification"]="ACPI_TIMEOUT"
    else:
        report["classification"]="NONQUALIFYING_EXIT"
except Exception as exc:
    report["error_class"]=type(exc).__name__
    report["classification"]="DIAGNOSTIC_ERROR"
finally:
    if s:s.close()
    if proc and proc.poll() is None:
        report["forced_cleanup_only"]=True
        proc.terminate()
        try:proc.wait(timeout=10)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()
    report["cleanup_complete"]=proc is None or proc.poll() is not None
    if serial.exists():
        # Include only bounded public guest shutdown/logind observations.
        lines=serial.read_text(errors="replace").splitlines()
        report["serial_shutdown_observations"]=[line[:300] for line in lines if re.search(r"logind|login service|power key|power.off|shutdown|dbus|D-Bus|ACPI.*button",line,re.I)][-40:]
    (out/"acpi.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    print(json.dumps(report,sort_keys=True))
# ACPI_TIMEOUT is a successful diagnostic, not graceful-shutdown acceptance.
sys.exit(0 if report["classification"] in ("GRACEFUL_GUEST_SHUTDOWN","ACPI_TIMEOUT") and report.get("cleanup_complete") else 1)

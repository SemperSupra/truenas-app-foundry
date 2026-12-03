#!/usr/bin/env python3
"""Native clients against a disposable loopback-only encrypted Linux fixture."""
import ctypes,errno,hashlib,io,json,os,pathlib,platform,re,shutil,socket,subprocess,sys,tempfile,time,urllib.request
import pycdlib
out=pathlib.Path(sys.argv[1]);out.mkdir(parents=True,exist_ok=True)
here=pathlib.Path(__file__).parent
mode=sys.argv[2];win=mode=="iscsi"
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry"
assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
assert (win and platform.system()=="Windows") or (mode=="nfs" and platform.system()=="Darwin")
checks=[];r={"mode":mode,"platform":platform.platform(),"architecture":platform.machine(),"checks":checks,"classification":"EXECUTED_FAILED","scope":"synthetic native client, isolated loopback. NFS AUTH_SYS diagnostic only; iSCSI CHAP not transport encryption, read-only test only; no physical media or product."}
phase="preflight";proc=None;uart=None;mount=None;portal=False;service_started=False;target=None;disk_id=None
def cmd(args,timeout=60,ok=True):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and p.returncode:raise RuntimeError("command-"+pathlib.Path(args[0]).name+"-exit-"+str(p.returncode))
    return p
def ps(code,timeout=60,ok=True):
    return cmd(["powershell.exe","-NoProfile","-NonInteractive","-Command","$ErrorActionPreference='Stop'; "+code],timeout,ok)
def qemu(name):
    exe=shutil.which(name)
    if not exe and win:
        p=pathlib.Path(os.environ["ProgramFiles"])/"qemu"/(name+".exe")
        if p.is_file():exe=str(p)
    assert exe;return exe
def control(msg,timeout=40):
    with socket.create_connection(("127.0.0.1",18081),timeout=timeout) as c:
        c.sendall(msg+b"\n");c.shutdown(socket.SHUT_WR)
        assert c.makefile("rb").read(3)==b"OK\n"
def make_seed(path,initiator):
    iso=pycdlib.PyCdlib();iso.new(interchange_level=3,joliet=3,rock_ridge="1.09",vol_ident="cidata")
    entries=[("user-data","USERDATA",(here/"guest.sh").read_bytes()),("meta-data","METADATA",b"instance-id: fdy-native-extra\nlocal-hostname: fdy-native-extra\n"),("mode","MODE",mode.encode())]
    if win:entries += [("target","TARGET",target.encode()),("initiator","INIT",initiator.encode())]
    for name,short,data in entries:iso.add_fp(io.BytesIO(data),len(data),"/"+short+".;1",rr_name=name,joliet_path="/"+name)
    iso.write(str(path));iso.close()
def mount_nfs(w):
    global mount
    p=w/"nfs";p.mkdir(exist_ok=True)
    assert not os.path.ismount(p)
    mount=p
    cmd(["sudo","-n","/sbin/mount","-t","nfs","-o","vers=4.1,tcp,port=12049,sec=sys,nocallback,soft,intr,timeo=20,retrans=2,retrycnt=0","127.0.0.1:/",str(p)],timeout=60)
    assert os.path.ismount(p)
    listing=cmd(["/usr/bin/nfsstat","-m"]).stdout
    # Require explicit negotiated version, not just requested mount option.
    blocks=re.split(r"\n(?=\S)",listing)
    selected=[b for b in blocks if str(p) in b and "127.0.0.1:/" in b]
    assert len(selected)==1 and re.search(r"\b(?:vers|nfsvers)\s*=\s*4\.1\b",selected[0],re.I),"native NFS version not observed"
    return p
def detach_nfs():
    global mount
    if mount is not None:
        if os.path.ismount(mount):cmd(["sudo","-n","/sbin/umount",str(mount)],timeout=60)
        assert not os.path.ismount(mount)
        mount=None
def windows_detach():
    global portal,service_started
    if portal:
        ps("$s=@(Get-IscsiSession | Where-Object TargetNodeAddress -eq '"+target+"'); if($s.Count -gt 1){throw 'ambiguous session'}; if($s.Count -eq 1){$s | Disconnect-IscsiTarget -Confirm:$false}; if(@(Get-IscsiSession | Where-Object TargetNodeAddress -eq '"+target+"').Count){throw 'retained session'}; $p=@(Get-IscsiTargetPortal | Where-Object { $_.TargetPortalAddress -eq '127.0.0.1' -and $_.TargetPortalPortNumber -eq 13260 }); if($p.Count -gt 1){throw 'ambiguous portal'}; if($p.Count -eq 1){$p | Remove-IscsiTargetPortal -Confirm:$false}; if(@(Get-IscsiTargetPortal | Where-Object {$_.TargetPortalAddress -eq '127.0.0.1' -and $_.TargetPortalPortNumber -eq 13260}).Count){throw 'retained portal'}")
        portal=False
def windows_restore_service():
    global service_started
    if service_started:
        ps("if(@(Get-IscsiSession).Count){throw 'foreign session'}; Stop-Service MSiSCSI; if((Get-Service MSiSCSI).Status -ne 'Stopped'){throw 'service retained'}")
        service_started=False
def windows_read(number):
    # No write-capable open, disk initialization, online/offline or readonly
    # attribute mutation. Exact native session and disk identity checked first.
    from ctypes import wintypes as W
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.CreateFileW.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,W.LPVOID,W.DWORD,W.DWORD,W.HANDLE];k.CreateFileW.restype=W.HANDLE
    k.ReadFile.argtypes=[W.HANDLE,W.LPVOID,W.DWORD,ctypes.POINTER(W.DWORD),W.LPVOID];k.ReadFile.restype=W.BOOL
    k.CloseHandle.argtypes=[W.HANDLE];k.CloseHandle.restype=W.BOOL
    h=k.CreateFileW("\\\\.\\PhysicalDrive"+str(number),0x80000000,3,None,3,0,None)
    if h==ctypes.c_void_p(-1).value:raise OSError(ctypes.get_last_error(),"readonly disk open")
    d=hashlib.sha256();buf=ctypes.create_string_buffer(1024*1024)
    try:
        for _ in range(32):
            n=W.DWORD()
            if not k.ReadFile(h,buf,len(buf),ctypes.byref(n),None):raise OSError(ctypes.get_last_error(),"readonly disk read")
            assert n.value==len(buf);d.update(buf.raw)
    finally:k.CloseHandle(h)
    return d.hexdigest()
try:
    with tempfile.TemporaryDirectory(prefix="fdy-native-extra-") as tmp:
        w=pathlib.Path(tmp).resolve()
        try:
            initiator=""
            if win:
                phase="native-initiator-admission"
                run=os.environ["GITHUB_RUN_ID"];assert re.fullmatch(r"[0-9]+",run)
                target="iqn.2026-12.example.invalid:fdy"+run
                initial=ps("(Get-Service MSiSCSI).Status.ToString()").stdout.strip()
                assert initial in ("Running","Stopped")
                if initial=="Stopped":ps("Start-Service MSiSCSI");service_started=True
                ps("if(@(Get-IscsiSession).Count -or @(Get-IscsiTargetPortal).Count){throw 'preexisting initiator state'}")
                initiator=ps("@(Get-InitiatorPort -ConnectionType iSCSI | Select-Object -ExpandProperty NodeAddress -Unique) | ForEach-Object { $_ }").stdout.strip()
                assert re.fullmatch(r"iqn\.[a-zA-Z0-9.:-]+",initiator)
                old=json.loads(ps("ConvertTo-Json -Compress -InputObject @(Get-Disk | Select-Object -ExpandProperty Number)").stdout)
                checks.append("native-initiator-admitted")
            phase="pinned-server"
            q=qemu("qemu-system-x86_64");qi=qemu("qemu-img");r["qemu"]=cmd([q,"--version"]).stdout.splitlines()[0]
            base=w/"base.qcow2";guest=w/"guest.qcow2";seed=w/"seed.iso";uart=w/"receipt.txt"
            url="https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2"
            with urllib.request.urlopen(url,timeout=60) as f,base.open("wb") as o:shutil.copyfileobj(f,o)
            import base64
            with base.open("rb") as f:digest=base64.b64encode(hashlib.file_digest(f,"sha512").digest()).decode().rstrip("=")
            assert digest=="9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ"
            checks.append("pinned-debian-image")
            cmd([qi,"convert","-f","qcow2","-O","qcow2",str(base),str(guest)],120);cmd([qi,"resize",str(guest),"5G"]);make_seed(seed,initiator)
            port="13260-:3260" if win else "12049-:2049"
            with (w/"qemu-stderr.txt").open("wb") as err:
                proc=subprocess.Popen([q,"-accel","tcg","-cpu","max","-smp","2","-m","2048","-drive",f"file={guest},format=qcow2,if=virtio","-drive",f"file={seed},format=raw,media=cdrom,readonly=on","-nic","user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:"+port+",hostfwd=tcp:127.0.0.1:18081-:18081","-display","none","-monitor","none","-serial",f"file:{w/'serial.txt'}","-serial",f"file:{uart}","-no-reboot"],stdout=subprocess.DEVNULL,stderr=err)
                phase="server-readiness"
                for _ in range(300):
                    if proc.poll() is not None:raise RuntimeError("server-exited-before-ready")
                    try:control(b"PING",3);break
                    except (OSError,AssertionError):time.sleep(3)
                else:raise RuntimeError("server-readiness-timeout")
                checks.append("encrypted-server-ready")
                if win:
                    phase="native-chap-session"
                    portal=True
                    ps("New-IscsiTargetPortal -TargetPortalAddress 127.0.0.1 -TargetPortalPortNumber 13260 | Out-Null")
                    ps("Connect-IscsiTarget -NodeAddress '"+target+"' -TargetPortalAddress 127.0.0.1 -TargetPortalPortNumber 13260 -AuthenticationType ONEWAYCHAP -ChapUsername fixture -ChapSecret fixture-public-pass -IsPersistent $false -ReportToPnP $true | Out-Null",90)
                    qscript="$s=@(Get-IscsiSession | Where-Object TargetNodeAddress -eq '"+target+"'); if($s.Count -ne 1 -or -not $s[0].IsConnected -or $s[0].IsPersistent -or $s[0].AuthenticationType -ne 'ONEWAYCHAP'){throw 'session scope'}; $d=@($s[0] | Get-Disk); if($d.Count -ne 1){throw 'disk association'}; $d[0] | Select-Object Number,UniqueId,BusType,Size,IsBoot,IsSystem,IsReadOnly,IsOffline | ConvertTo-Json -Compress"
                    phase="native-disk-identity"
                    d=json.loads(ps(qscript).stdout)
                    assert d["Number"] not in old and d["Size"]==33554432 and str(d["BusType"]) in ("iSCSI","9") and not d["IsBoot"] and not d["IsSystem"] and d["UniqueId"]
                    disk_id=(d["Number"],d["UniqueId"])
                    checks.append("native-chap-and-exact-new-disk")
                    r["native_reported_readonly"]=d["IsReadOnly"];r["native_reported_offline"]=d["IsOffline"]
                    phase="native-readonly-raw-read"
                    repeat=json.loads(ps(qscript).stdout)
                    assert (repeat["Number"],repeat["UniqueId"])==disk_id and repeat["Size"]==33554432 and not repeat["IsBoot"] and not repeat["IsSystem"]
                    expected=b"\0"*4096+hashlib.shake_256(b"public native readonly LUN").digest(33554432-8192)+b"\0"*4096
                    assert windows_read(d["Number"])==hashlib.sha256(expected).hexdigest()
                    checks.append("native-readonly-full-payload")
                    windows_detach();checks.append("native-session-portal-retired")
                else:
                    phase="native-nfs-rw"
                    m=mount_nfs(w)
                    assert (m/"marker.txt").read_bytes()==b"native synthetic NFS marker\n"
                    data=hashlib.shake_256(b"public native NFS payload").digest(8*1024*1024)
                    with (m/"payload.bin").open("wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
                    assert (m/"payload.bin").read_bytes()==data
                    checks.append("native-nfsv41-rw-payload");detach_nfs()
                    phase="server-ro-transition"
                    control(b"RO");m=mount_nfs(w)
                    assert (m/"payload.bin").read_bytes()==data
                    try:
                        with (m/"denied.txt").open("wb") as f:f.write(b"synthetic denied write")
                    except OSError as e:assert e.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
                    else:raise RuntimeError("server-readonly-export-allowed-write")
                    assert not (m/"denied.txt").exists()
                    checks.append("native-nfs-server-ro-denial");detach_nfs();checks.append("native-nfs-detached")
                phase="server-retirement"
                control(b"DONE");r["natural_exit"]=proc.wait(timeout=180)
                assert r["natural_exit"]==0
                lines=uart.read_text(errors="replace").splitlines()
                role=["PASS iscsi-ro-mapper-backstore-lun-active","PASS independent-server-integrity","PASS iscsi-target-and-session-retired"] if win else ["PASS nfs-rw-export-active","PASS nfs-server-ro-policy-observed","PASS independent-server-integrity","PASS nfs-export-and-workers-retired"]
                required=["FDY_NATIVE "+x for x in role+["PASS filesystem-unmounted-or-not-mounted","PASS mapper-closed","PASS loop-retired","PASS owned-cleanup","RESULT PASS","PHASE guest-poweroff"]]
                assert all(lines.count(x)==1 for x in required)
                ix=[lines.index(x) for x in required];assert ix==sorted(ix)
                assert not any(x.startswith("FDY_NATIVE RESULT FAIL") for x in lines)
                checks.append("independent-server-integrity-and-retirement")
        finally:
            try:
                if win:windows_detach();windows_restore_service()
                else:detach_nfs()
            finally:
                if proc is not None and proc.poll() is None:proc.terminate();proc.wait(timeout=30)
                if uart is not None and uart.exists():(out/"server.txt").write_text("\n".join(x for x in uart.read_text(errors="replace").splitlines() if x.startswith("FDY_NATIVE "))+"\n")
    checks.append("owned-client-cleanup")
    r["classification"]="EXECUTED_PASSED"
except Exception as e:
    r["failure"]={"phase":phase,"class":type(e).__name__}
    if isinstance(e,OSError):r["failure"]["errno"]=e.errno
    raise
finally:
    (out/"receipt.json").write_text(json.dumps(r,sort_keys=True,indent=2)+"\n")

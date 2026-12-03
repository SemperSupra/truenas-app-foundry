import hashlib,json,os,pathlib,platform,shutil,socket,subprocess,sys,tempfile,time,urllib.request
import pycdlib
out=pathlib.Path(sys.argv[1]);out.mkdir(parents=True,exist_ok=True)
here=pathlib.Path(__file__).parent
win=platform.system()=="Windows"
assert win or platform.system()=="Darwin"
checks=[]; receipt={"platform":platform.platform(),"architecture":platform.machine(),"checks":checks,"scope":"native desktop SMB3 against synthetic Debian encrypted filesystem over host-loopback QEMU forward; not product, iSCSI, NFS or speed qualification"}
proc=None; mount=None; drive=None; uart=None
def command(args,timeout=60,ok=True):
    r=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and r.returncode: raise RuntimeError(f"{pathlib.Path(args[0]).name} exit={r.returncode}")
    return r
def ps(code,ok=True): return command(["powershell.exe","-NoProfile","-NonInteractive","-Command","$ErrorActionPreference='Stop'; "+code],ok=ok)
def qemu(name):
    exe=shutil.which(name)
    if not exe and win:
        p=pathlib.Path(os.environ["ProgramFiles"])/"qemu"/(name+".exe")
        if p.is_file(): exe=str(p)
    if not exe: raise RuntimeError("QEMU executable unavailable")
    return exe
def control(msg,timeout=3):
    with socket.create_connection(("127.0.0.1",18081),timeout=timeout) as c:
        c.sendall(msg+b"\n");c.shutdown(socket.SHUT_WR)
        reply=b""
        while len(reply)<3:
            part=c.recv(3-len(reply))
            if not part:break
            reply+=part
        assert reply==b"OK\n"
def make_seed(p):
    iso=pycdlib.PyCdlib();iso.new(interchange_level=3,joliet=3,rock_ridge="1.09",vol_ident="cidata")
    import io
    for name,iso_name,data in [
        ("user-data","/USERDATA.;1",(here/"guest.sh").read_bytes()),
        ("meta-data","/METADATA.;1",b"instance-id: fdy-desktop-smoke\nlocal-hostname: fdy-desktop\n")]:
        iso.add_fp(io.BytesIO(data),len(data),iso_name,rr_name=name,joliet_path="/"+name)
    iso.write(str(p));iso.close()
def attach(share,w):
    global mount,drive
    if win:
        code="if (-not (Get-Command New-SmbMapping).Parameters.ContainsKey('TcpPort')) { throw 'alternate port not available' }; $d=65..90 | Sort-Object -Descending | ForEach-Object { [char]$_ } | Where-Object { -not (Get-PSDrive -Name $_ -ErrorAction SilentlyContinue) -and -not (Get-SmbMapping -LocalPath ($_.ToString()+':') -ErrorAction SilentlyContinue) } | Select-Object -First 1; if (-not $d) { throw 'no free drive' }; Write-Output ($d.ToString()+':')"
        drive=ps(code).stdout.strip().splitlines()[-1];assert len(drive)==2 and drive[1]==":"
        ps("New-SmbMapping -LocalPath '"+drive+"' -RemotePath '\\\\127.0.0.1\\"+share+"' -TcpPort 1445 -UserName 'nobody' -Password 'fixture-public-pass' -RequirePrivacy $true -RequireIntegrity $true -Persistent $false | Out-Null")
        mount=pathlib.Path(drive+"\\")
    else:
        mount=w/("mnt-"+share);mount.mkdir()
        command(["/sbin/mount_smbfs","-N","//nobody:fixture-public-pass@127.0.0.1:1445/"+share,str(mount)])
    return mount
def detach():
    global mount,drive
    if win and drive:
        ps("Remove-SmbMapping -LocalPath '"+drive+"' -Force -ErrorAction Stop; if (Get-SmbMapping -LocalPath '"+drive+"' -ErrorAction SilentlyContinue) { throw 'mapping retained' }")
        drive=None
    elif mount is not None and not win:
        command(["/sbin/umount",str(mount)])
    mount=None
try:
    with tempfile.TemporaryDirectory(prefix="fdy-desktop-") as tmp:
        w=pathlib.Path(tmp)
        try:
            q=qemu("qemu-system-x86_64");qi=qemu("qemu-img")
            receipt["qemu"]=command([q,"--version"]).stdout.splitlines()[0]
            base=w/"base.qcow2";guest=w/"guest.qcow2";seed=w/"seed.iso";uart=w/"receipt.txt"
            url="https://cloud.debian.org/cdimage/cloud/trixie/20261001-2618/debian-13-genericcloud-amd64-20261001-2618.qcow2"
            with urllib.request.urlopen(url,timeout=60) as r,base.open("wb") as f: shutil.copyfileobj(r,f)
            import base64
            with base.open("rb") as f: digest=base64.b64encode(hashlib.file_digest(f,"sha512").digest()).decode().rstrip("=")
            assert digest=="9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ"
            checks.append("pinned-debian-image")
            command([qi,"convert","-f","qcow2","-O","qcow2",str(base),str(guest)],timeout=120)
            command([qi,"resize",str(guest),"5G"]);make_seed(seed)
            with (w/"qemu-stderr.txt").open("wb") as err:
                proc=subprocess.Popen([q,"-accel","tcg","-cpu","max","-smp","2","-m","2048","-drive",f"file={guest},format=qcow2,if=virtio","-drive",f"file={seed},format=raw,media=cdrom,readonly=on","-nic","user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:1445-:1445,hostfwd=tcp:127.0.0.1:18081-:18081","-display","none","-monitor","none","-serial",f"file:{w/'serial.txt'}","-serial",f"file:{uart}","-no-reboot"],stdout=subprocess.DEVNULL,stderr=err)
                for _ in range(300):
                    if proc.poll() is not None: raise RuntimeError("server guest exited before ready")
                    try: control(b"PING");break
                    except (OSError,AssertionError): time.sleep(3)
                else: raise RuntimeError("server guest not ready")
                checks.append("encrypted-server-ready")
                m=attach("fixture",w)
                assert (m/"marker.txt").read_bytes()==b"public synthetic encrypted share\n"
                data=hashlib.shake_256(b"native desktop public synthetic payload").digest(16*1024*1024)
                t=time.monotonic_ns()
                with (m/"payload.bin").open("wb") as f: f.write(data);f.flush();os.fsync(f.fileno())
                receipt["write_fsync_ns"]=time.monotonic_ns()-t
                assert hashlib.sha256((m/"payload.bin").read_bytes()).digest()==hashlib.sha256(data).digest()
                checks.append("native-rw-payload");detach()
                m=attach("fixture_ro",w)
                assert hashlib.sha256((m/"payload.bin").read_bytes()).digest()==hashlib.sha256(data).digest()
                try:
                    with (m/"denied.txt").open("wb") as f: f.write(b"denied")
                except PermissionError: pass
                except OSError as e:
                    import errno
                    if e.errno not in (errno.EROFS,errno.EACCES,errno.EPERM): raise
                else: raise RuntimeError("read-only export allowed write")
                assert not (m/"denied.txt").exists()
                checks.append("native-ro-read-deny");detach()
                control(b"DONE",timeout=30)
                checks.append("server-done-ack")
                receipt["qemu_exit_before_cleanup"]=proc.wait(timeout=180)
                assert receipt["qemu_exit_before_cleanup"]==0
                lines=uart.read_text(errors="replace").splitlines()
                required=["PASS smbd-process-group-isolated","PASS independent-server-payload-and-no-denied-file","PASS smbd-retired-listener-absent","PASS filesystem-unmounted","PASS mapper-closed","PASS loop-retired","PASS owned-cleanup","RESULT PASS","PHASE guest-poweroff"]
                positions=[]
                for marker in required:
                    full="FDY_DESKTOP "+marker
                    assert lines.count(full)==1, marker
                    positions.append(lines.index(full))
                assert positions==sorted(positions) and not any(l.startswith("FDY_DESKTOP RESULT FAIL") for l in lines)
                checks.append("server-independent-verify-and-lock")
                checks.append("guest-natural-exit-zero")
        finally:
            try: detach()
            finally:
                if proc is not None and proc.poll() is None: proc.terminate();proc.wait(timeout=30)
                if uart is not None and uart.exists(): (out/"server.txt").write_text("\n".join(l for l in uart.read_text(errors="replace").splitlines() if l.startswith("FDY_DESKTOP "))+"\n")
    receipt["classification"]="EXECUTED_PASSED"
except Exception as e:
    receipt["classification"]="EXECUTED_FAILED";receipt["error_class"]=type(e).__name__
    if isinstance(e,RuntimeError): receipt["failure"]=str(e)
    raise
finally:
    (out/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")

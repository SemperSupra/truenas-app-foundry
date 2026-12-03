#!/usr/bin/env python3
"""Native ARM64 Linux client against exact public synthetic x86 Debian server."""
import base64,errno,hashlib,json,os,pathlib,platform,re,shutil,socket,subprocess,sys,tempfile,time
here=pathlib.Path(__file__).resolve().parent
mode=sys.argv[1]
assert mode in ("smb","nfs")
assert os.geteuid()==0 and platform.machine()=="aarch64"
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry"
assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
assert os.readlink("/proc/self/ns/mnt")!=os.environ["ORIGINAL_MOUNT_NAMESPACE"]
assert re.fullmatch(r"[0-9]+",os.environ["GITHUB_RUN_ID"])
temp=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
out=pathlib.Path(sys.argv[2]).resolve()
assert out==temp/"arm64-file-client-receipt" and out.is_dir()
base=pathlib.Path(sys.argv[3]).resolve()
assert base==temp/"arm64-file-base.qcow2" and base.is_file()
os.umask(0o077)
w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-arm64-file-",dir=temp))
m=w/"mount";m.mkdir()
uart=w/"receipt.txt"
proc=None;phase="preflight";mount_attempted=False
checks=[];diagnostics=[]
r={"mode":mode,"classification":"EXECUTED_FAILED","architecture":platform.machine(),"kernel":platform.release(),"checks":checks,"diagnostics":diagnostics,"scope":"native Ubuntu ARM64 Linux kernel client, x86 Debian synthetic encrypted server under TCG; loopback interoperability only; NFS AUTH_SYS diagnostic, SMB seal required; not product, speed, physical hardware or iSCSI qualification"}
def record(name):
    checks.append(name)
def cmd(args,timeout=60,ok=True,label=None):
    label=label or pathlib.Path(args[0]).name
    try:p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    except subprocess.TimeoutExpired:
        diagnostics.append({"phase":phase,"operation":label,"timeout":True})
        raise
    if p.returncode:
        v=(p.stdout+"\n"+p.stderr).lower()
        patterns={"denied":"permission denied|access denied","refused":"connection refused","unsupported":"not supported|unsupported","timeout":"timed out|timeout","not_found":"not found|no such","invalid":"invalid argument|incorrect mount option","network":"no route to host|network is unreachable"}
        diagnostics.append({"phase":phase,"operation":label,"exit":p.returncode,"categories":[k for k,p in patterns.items() if re.search(p,v)]})
        if ok:raise RuntimeError("command-"+label+"-exit-"+str(p.returncode))
    return p
def control(msg,timeout=40):
    with socket.create_connection(("127.0.0.1",18081),timeout=timeout) as c:
        c.sendall(msg+b"\n");c.shutdown(socket.SHUT_WR)
        assert c.makefile("rb").read(3)==b"OK\n"
def census_mount():
    # A failed census is not an authoritative empty set.
    p=cmd(["findmnt","--json","--output","TARGET,SOURCE,FSTYPE,OPTIONS"])
    def flatten(rows):
        for row in rows:
            yield row
            yield from flatten(row.get("children",[]))
    return [x for x in flatten(json.loads(p.stdout)["filesystems"]) if x["target"]==str(m)]
def detach():
    rows=census_mount()
    if rows:
        assert len(rows)==1 and rows[0]["fstype"] in ("cifs","nfs","nfs4")
        cmd(["umount",str(m)],timeout=30,label="native-unmount")
    assert census_mount()==[]
def attach(readonly_phase):
    global mount_attempted
    assert census_mount()==[]
    if mode=="smb":
        source="//127.0.0.1/"+("fixture_ro" if readonly_phase else "fixture")
        options="credentials="+str(w/"credentials")+",vers=3.1.1,sec=ntlmssp,seal,cache=none,port=1445,rw,nosuid,nodev,noexec"
        fstype="cifs"
    else:
        source="127.0.0.1:/"
        options="vers=4.0,proto=tcp,port=12049,sec=sys,soft,timeo=20,retrans=2,retry=0,rw,nosuid,nodev,noexec"
        fstype="nfs"
    mount_attempted=True
    cmd(["mount","-t",fstype,"-o",options,source,str(m)],timeout=60,label="native-"+mode+"-mount")
    rows=census_mount()
    assert len(rows)==1 and rows[0]["source"]==source
    opt=set(rows[0]["options"].split(","))
    assert {"rw","nodev","nosuid","noexec"}<=opt and "ro" not in opt
    if mode=="smb":
        assert rows[0]["fstype"]=="cifs" and "vers=3.1.1" in opt
        # The mount requests seal and the independently pinned server requires
        # encryption. Do not equate this with a negotiated cipher census.
    else:
        assert rows[0]["fstype"] in ("nfs","nfs4") and "vers=4.0" in opt and "proto=tcp" in opt and "sec=sys" in opt
    r.setdefault("mount_observations",[]).append({"phase":"server-ro" if readonly_phase else "rw","native_type":rows[0]["fstype"],"exact_version":True,"locally_writable":True})
try:
    phase="pinned-server"
    assert cmd(["findmnt","-n","-o","PROPAGATION","/"]).stdout.strip()=="private"
    assert census_mount()==[]
    for p in (1445 if mode=="smb" else 12049,18081):
        # No preexisting listener owned by another actor.
        assert not cmd(["ss","-H","-ltn",f"sport = :{p}"]).stdout.strip()
    with base.open("rb") as f:digest=base64.b64encode(hashlib.file_digest(f,"sha512").digest()).decode().rstrip("=")
    assert digest=="9G8GcablvexSkauJcrri8Q5UCML2SnQHjxHvwvBqQ2qdAxPtUOBHJULuq/eA6ffHkqwKMUxsIFB/zZ/YG0aMPQ"
    record("pinned-debian-image")
    r["qemu"]=cmd(["qemu-system-x86_64","--version"]).stdout.splitlines()[0]
    pkg="cifs-utils" if mode=="smb" else "nfs-common"
    r["native_client_package"]=cmd(["dpkg-query","-W","-f=\x24{Package} \x24{Version}",pkg]).stdout.strip()
    guest=w/"guest.qcow2";seed=w/"seed";seed.mkdir();iso=w/"seed.iso"
    source=here/("smb-guest.sh" if mode=="smb" else "nfs-guest.sh")
    r["server_script_sha256"]=hashlib.sha256(source.read_bytes()).hexdigest()
    shutil.copyfile(source,seed/"user-data")
    (seed/"meta-data").write_text("instance-id: fdy-arm64-file-"+os.environ["GITHUB_RUN_ID"]+"\nlocal-hostname: fdy-arm64-file\n")
    if mode=="nfs":(seed/"mode").write_text("nfs")
    else:(w/"credentials").write_text("username=nobody\npassword=fixture-public-pass\n")
    cmd(["qemu-img","convert","-f","qcow2","-O","qcow2",str(base),str(guest)],timeout=120)
    cmd(["qemu-img","resize",str(guest),"5G"])
    cmd(["xorriso","-as","mkisofs","-quiet","-V","cidata","-J","-R","-o",str(iso),str(seed)])
    phase="server-readiness"
    uart.touch()
    port="1445-:1445" if mode=="smb" else "12049-:2049"
    with (w/"qemu-stderr.txt").open("wb") as err:
        proc=subprocess.Popen(["qemu-system-x86_64","-accel","tcg","-cpu","max","-smp","2","-m","2048","-drive",f"file={guest},format=qcow2,if=virtio","-drive",f"file={iso},format=raw,media=cdrom,readonly=on","-nic","user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:"+port+",hostfwd=tcp:127.0.0.1:18081-:18081","-display","none","-monitor","none","-serial",f"file:{w/'serial.txt'}","-serial",f"file:{uart}","-no-reboot"],stdout=subprocess.DEVNULL,stderr=err)
        for _ in range(300):
            if proc.poll() is not None:raise RuntimeError("server-exited-before-ready")
            try:control(b"PING",3);break
            except (OSError,AssertionError):time.sleep(3)
        else:raise RuntimeError("server-readiness-timeout")
        record("encrypted-server-ready")
        phase="native-client-rw"
        attach(False)
        marker=b"public synthetic encrypted share\n" if mode=="smb" else b"native synthetic NFS marker\n"
        data=hashlib.shake_256(b"native desktop public synthetic payload" if mode=="smb" else b"public native NFS payload").digest(16*1024*1024 if mode=="smb" else 8*1024*1024)
        assert (m/"marker.txt").read_bytes()==marker
        with (m/"payload.bin").open("wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
        assert (m/"payload.bin").read_bytes()==data
        record("native-rw-full-payload")
        detach();record("native-first-detach")
        phase="server-ro-policy"
        if mode=="nfs":control(b"RO")
        attach(True)
        assert (m/"payload.bin").read_bytes()==data
        try:
            with (m/"denied.txt").open("wb") as f:f.write(b"synthetic denied write")
        except OSError as e:
            assert e.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
            r["readonly_denial_errno"]=e.errno
        else:raise RuntimeError("server-readonly-export-allowed-write")
        assert not (m/"denied.txt").exists()
        record("native-server-ro-denial")
        detach();record("native-final-detach")
        phase="server-retirement"
        control(b"DONE");r["natural_exit"]=proc.wait(timeout=180)
        assert r["natural_exit"]==0
        lines=uart.read_text(errors="replace").splitlines()
        if mode=="smb":
            prefix="FDY_DESKTOP "
            required=["PASS smbd-owned-unit-active","PASS independent-server-payload-and-no-denied-file","PASS smbd-retired-listener-absent","PASS filesystem-unmounted"]
        else:
            prefix="FDY_NATIVE "
            required=["PASS nfs-rw-export-active","PASS nfs-server-ro-policy-observed","PASS independent-server-integrity","PASS nfs-export-and-workers-retired","PASS filesystem-unmounted-or-not-mounted"]
        required=[prefix+x for x in required+["PASS mapper-closed","PASS loop-retired","PASS owned-cleanup","RESULT PASS","PHASE guest-poweroff"]]
        assert all(lines.count(x)==1 for x in required)
        ix=[lines.index(x) for x in required]
        assert ix==sorted(ix) and not any(l.startswith(prefix+"RESULT FAIL") for l in lines)
        record("independent-server-integrity-and-retirement")
    assert census_mount()==[]
    record("native-client-cleanup")
    r["classification"]="EXECUTED_PASSED"
except Exception as e:
    r["failure"]={"phase":phase,"class":type(e).__name__}
    if isinstance(e,OSError):r["failure"]["errno"]=e.errno
finally:
    cleanup_ok=False
    try:
        detach()
        cleanup_ok=True
    except Exception as e:
        r["cleanup_hold"]={"class":type(e).__name__}
        r["classification"]="EXECUTED_FAILED"
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate();proc.wait(timeout=30)
        if proc is not None and proc.poll() is None:cleanup_ok=False
    except Exception as e:
        cleanup_ok=False;r["classification"]="EXECUTED_FAILED";r["server_cleanup_hold"]=type(e).__name__
    if uart.exists():
        (out/"server.txt").write_text("\n".join(l for l in uart.read_text(errors="replace").splitlines() if l.startswith(("FDY_DESKTOP ","FDY_NATIVE ")))+"\n")
        os.chmod(out/"server.txt",0o644)
    if cleanup_ok:
        try:shutil.rmtree(w)
        except OSError:cleanup_ok=False
    r["owned_scratch_retired"]=cleanup_ok
    if not cleanup_ok:r["classification"]="EXECUTED_FAILED"
    (out/"receipt.json").write_text(json.dumps(r,sort_keys=True,indent=2)+"\n")
    os.chmod(out/"receipt.json",0o644)
    print(json.dumps(r,sort_keys=True))
    sys.exit(0 if r["classification"]=="EXECUTED_PASSED" else 1)

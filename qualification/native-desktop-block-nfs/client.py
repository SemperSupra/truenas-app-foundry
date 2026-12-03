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
checks=[];diagnostics=[];r={"command_diagnostics":diagnostics,"mode":mode,"platform":platform.platform(),"architecture":platform.machine(),"checks":checks,"classification":"EXECUTED_FAILED","scope":"synthetic native client, isolated loopback. NFS AUTH_SYS diagnostic only; iSCSI CHAP not transport encryption, read-only test only; no physical media or product."}
phase="preflight";proc=None;uart=None;mount=None;portal=False;service_started=False;target=None;disk_id=None;logout_dispatched=False;portal_remove_dispatched=False;session_id=None;portal_identity=None
def cmd(args,timeout=60,ok=True,label=None):
    label=label or pathlib.Path(args[0]).name
    try:p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    except subprocess.TimeoutExpired:
        diagnostics.append({"phase":phase,"operation":label,"timeout":True})
        raise
    if p.returncode:
        # Fixed classifications and numeric codes only; never retain raw output.
        s=(p.stdout+"\n"+p.stderr).lower()
        patterns={"connection_refused":"connection refused","timed_out":"timed out|timeout","access_denied":"access is denied|access denied|permission denied","unsupported":"not supported|unsupported","auth_failure":"authentication failure|authentication failed|chap.*(?:invalid|failed)","invalid_parameter":"invalid parameter|parameter binding|parameter cannot|cannot bind","not_found":"not found|no such|does not exist","no_matching_objects":"no matching.*objects","rpc_failure":"rpc.*(?:error|failed|unavailable)"}
        diagnostics.append({"phase":phase,"operation":label,"exit":p.returncode,"categories":[k for k,v in patterns.items() if re.search(v,s)],"hex_codes":sorted(set(re.findall(r"\b0x[0-9a-f]{8}\b",s)))[:8],"ps_errors":[{"category":int(x),"hresult":int(y)} for x,y in re.findall(r"fdy_ps category=(\d+) hresult=(-?\d+)",s)][:4]})
        if ok:raise RuntimeError("command-"+label+"-exit-"+str(p.returncode))
    return p
def ps(code,timeout=60,ok=True,label=None):
    wrapper="$ErrorActionPreference='Stop'; try { "+code+" } catch { [Console]::Error.WriteLine(('FDY_PS category={0} hresult={1}' -f [int]$_.CategoryInfo.Category,[int]$_.Exception.HResult)); [Console]::Error.WriteLine($_.ToString()); exit 1 }"
    return cmd(["powershell.exe","-NoProfile","-NonInteractive","-Command",wrapper],timeout,ok,label)
def transport_preflight():
    # Separate TCP forwarding from NFS RPC response and native OS mount behavior.
    with socket.create_connection(("127.0.0.1",13260 if win else 12049),timeout=10) as s:
        checks.append("loopback-transport-connected")
        if not win:
            import struct
            xid=0x46545931
            msg=struct.pack("!10I",xid,0,2,100003,4,0,0,0,0,0)
            s.sendall(struct.pack("!I",0x80000000|len(msg))+msg)
            def read(n):
                b=b""
                while len(b)<n:
                    part=s.recv(n-len(b))
                    if not part:raise RuntimeError("nfs-rpc-early-close")
                    b+=part
                return b
            response=b""
            for _ in range(8):
                marker=struct.unpack("!I",read(4))[0]
                length=marker&0x7fffffff
                assert length<=4096 and len(response)+length<=4096
                response+=read(length)
                if marker&0x80000000:break
            else:raise RuntimeError("nfs-rpc-fragment-limit")
            assert len(response)>=24
            reply_xid,kind,state,flavor,size=struct.unpack_from("!5I",response)
            assert (reply_xid,kind,state)==(xid,1,0) and size<=400
            pos=20+((size+3)//4)*4
            assert len(response)==pos+4 and struct.unpack_from("!I",response,pos)[0]==0
            checks.append("nfs-v4-null-rpc-reply")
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
    assert platform.mac_ver()[0].split(".")[0]=="15", "this lane is explicitly macOS 15 NFSv4.0"
    r["requested_nfs_version"]="4.0"
    cmd(["sudo","-n","/sbin/mount","-t","nfs","-o","vers=4,tcp,port=12049,sec=sys,nocallback,soft,intr,timeo=20,retrans=2,retrycnt=0","127.0.0.1:/",str(p)],timeout=60,label="native-nfs-mount")
    assert os.path.ismount(p)
    listing=cmd(["/usr/bin/nfsstat","-m"]).stdout
    # Require explicit negotiated version, not just requested mount option.
    blocks=re.split(r"\n(?=\S)",listing)
    selected=[b for b in blocks if str(p) in b and "127.0.0.1:/" in b]
    assert len(selected)==1 and re.search(r"\b(?:vers|nfsvers)\s*=\s*4(?:\.0)?\b(?!\.)",selected[0],re.I),"native NFS version not observed"
    return p
def detach_nfs():
    global mount
    if mount is not None:
        if os.path.ismount(mount):cmd(["sudo","-n","/sbin/umount",str(mount)],timeout=60)
        assert not os.path.ismount(mount)
        mount=None
def windows_portal_identity(label):
    code="$p=@(Get-IscsiTargetPortal); if($p.Count -ne 1 -or $p[0].TargetPortalAddress -ne '127.0.0.1' -or $p[0].TargetPortalPortNumber -ne 13260){throw 'portal-scope'}; $p[0] | Select-Object TargetPortalAddress,TargetPortalPortNumber,InitiatorInstanceName,InitiatorPortalAddress | ConvertTo-Json -Compress"
    x=json.loads(ps(code,label=label).stdout)
    assert x["TargetPortalAddress"]=="127.0.0.1" and x["TargetPortalPortNumber"]==13260
    assert all(x[k] is None or isinstance(x[k],str) for k in ("InitiatorInstanceName","InitiatorPortalAddress"))
    return x
def windows_detach():
    global portal,logout_dispatched,portal_remove_dispatched
    if not portal:return
    # All observations are successful, complete native censuses. Failure is
    # not an empty set. Admit only the original session/portal; dispatch once.
    binding="$s=@(Get-IscsiSession); $p=@(Get-IscsiTargetPortal); if(@($s | Where-Object TargetNodeAddress -ne '"+target+"').Count -or $s.Count -gt 1){throw 'foreign-or-ambiguous-session'}; if(@($p | Where-Object { $_.TargetPortalAddress -ne '127.0.0.1' -or $_.TargetPortalPortNumber -ne 13260 }).Count -or $p.Count -gt 1){throw 'foreign-or-ambiguous-portal'}; "
    census=binding+"@{sessions=$s.Count;portals=$p.Count;session_matches=($s.Count -eq 1 -and $s[0].SessionIdentifier -eq '"+(session_id or "")+"')} | ConvertTo-Json -Compress"
    def observe(label):
        x=json.loads(ps(census,label=label).stdout)
        assert x["sessions"] in (0,1) and x["portals"] in (0,1)
        return x
    x=observe("retire-initial-census")
    r.setdefault("retirement_observations",[]).append({"stage":"initial",**x})
    if x["sessions"]:
        assert session_id and x["session_matches"] and x["portals"]==1
        if logout_dispatched:raise RuntimeError("unresolved-logout-no-replay")
        logout_dispatched=True
        # The documented NodeAddress form is sufficient with an exact sole
        # admitted session; do not broaden to any unrelated target or disk.
        action=binding+"if($s.Count -ne 1 -or $p.Count -ne 1 -or $s[0].SessionIdentifier -ne '"+session_id+"'){throw 'session-identity-changed'}; Disconnect-IscsiTarget -NodeAddress '"+target+"' -Confirm:$false"
        result=ps(action,timeout=60,ok=False,label="native-logout")
        r["native_logout_exit"]=result.returncode
        # Observe even after an explicit error. Never replay a mutation on
        # an unknown outcome, and do not accept command error as success.
        for _ in range(20):
            x=observe("post-logout-census")
            if x["sessions"]==0:break
            time.sleep(.5)
        r["retirement_observations"].append({"stage":"post-logout",**x})
        if result.returncode or x["sessions"]:raise RuntimeError("native-logout-not-qualified")
    if x["portals"]:
        if portal_remove_dispatched:raise RuntimeError("unresolved-portal-remove-no-replay")
        portal_remove_dispatched=True
        # Both CDXML parameter sets failed; the latest returned InvalidType.
        # The public cmdlet advertises Int32 while the provider declares UInt16.
        # Probe the exact native CIM contract before one explicitly typed call.
        assert portal_identity is not None
        current=windows_portal_identity("pre-remove-portal-identity")
        assert current==portal_identity
        r["portal_identity_observed"]={"exact_address_port":True,"initiator_instance_present":bool(current["InitiatorInstanceName"]),"initiator_address_present":bool(current["InitiatorPortalAddress"])}
        def literal(v):
            assert isinstance(v,str) and len(v)<=512 and not any(ord(c)<32 for c in v)
            return "'"+v.replace("'","''")+"'"
        identity_guard=""
        for prop in ("InitiatorInstanceName","InitiatorPortalAddress"):
            val=current[prop]
            if val:
                identity_guard+="if([string]$p[0]."+prop+" -cne "+literal(val)+"){throw 'initiator-identity-changed'}; "
            else:
                identity_guard+="if(-not [string]::IsNullOrEmpty([string]$p[0]."+prop+")){throw 'initiator-identity-changed'}; "
        # Re-read provider class metadata; no assumption about static vs instance.
        # This is the documented native provider method, not a second fallback
        # on a possibly already-completed mutation.
        provider = (
            "$ns='Root\\\\Microsoft\\\\Windows\\\\Storage'; "
            "$c=Get-CimClass -Namespace $ns -ClassName MSFT_iSCSITargetPortal; "
            "$m=$c.CimClassMethods['Remove']; if($null -eq $m){throw 'remove-method-absent'}; "
            "$expected=@{InitiatorInstanceName='String';InitiatorPortalAddress='String';TargetPortalPortNumber='UInt16';TargetPortalAddress='String'}; "
            "if($m.Parameters.Count -ne 4){throw 'remove-method-arity'}; "
            "foreach($k in $expected.Keys){if($null -eq $m.Parameters[$k] -or $m.Parameters[$k].CimType.ToString() -ne $expected[$k]){throw 'remove-method-type'}}; "
            "$static=$false; if($null -ne $m.Qualifiers['Static']){$static=[bool]$m.Qualifiers['Static'].Value}; "
        )
        preflight=ps(provider+"@{typed_method=$true;static=$static;port_type=$m.Parameters['TargetPortalPortNumber'].CimType.ToString()} | ConvertTo-Json -Compress",label="native-portal-provider-schema")
        schema=json.loads(preflight.stdout)
        assert schema["typed_method"] is True and schema["port_type"]=="UInt16" and isinstance(schema["static"],bool)
        r["native_portal_provider_schema"]=schema
        action=binding+"if($s.Count -ne 0 -or $p.Count -ne 1){throw 'portal-identity-changed'}; "+identity_guard+provider
        action+="if($static -ne "+("$true" if schema["static"] else "$false")+"){throw 'remove-method-static-changed'}; "
        action+="$a=@{TargetPortalAddress=[string]$p[0].TargetPortalAddress;TargetPortalPortNumber=[uint16]$p[0].TargetPortalPortNumber;InitiatorInstanceName=[string]$p[0].InitiatorInstanceName;InitiatorPortalAddress=[string]$p[0].InitiatorPortalAddress}; "
        action+="if($static){$v=Invoke-CimMethod -CimClass $c -MethodName Remove -Arguments $a -Confirm:$false}else{$v=Invoke-CimMethod -InputObject $p[0] -MethodName Remove -Arguments $a -Confirm:$false}; "
        action+="if($null -eq $v -or $null -eq $v.ReturnValue){throw 'remove-result-unknown'}; @{provider_return=[uint32]$v.ReturnValue} | ConvertTo-Json -Compress"
        result=ps(action,timeout=60,ok=False,label="native-portal-remove")
        r["native_portal_remove_exit"]=result.returncode
        if not result.returncode:
            value=json.loads(result.stdout)["provider_return"]
            assert isinstance(value,int) and 0<=value<=4294967295
            r["native_portal_provider_return"]=value
        for _ in range(20):
            x=observe("post-portal-remove-census")
            if x["portals"]==0:break
            time.sleep(.5)
        r["retirement_observations"].append({"stage":"post-portal-remove",**x})
        if result.returncode or r.get("native_portal_provider_return")!=0 or x["sessions"] or x["portals"]:raise RuntimeError("native-portal-remove-not-qualified")
    final=observe("retire-final-census")
    r["retirement_observations"].append({"stage":"final",**final})
    if final["sessions"] or final["portals"]:raise RuntimeError("native-retirement-not-observed")
    # Refuse a successful final classification if a mutation failed earlier.
    if r.get("native_logout_exit",0)!=0 or r.get("native_portal_remove_exit",0)!=0:
        raise RuntimeError("historical-native-retirement-error")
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
    finally:
        if not k.CloseHandle(h):raise OSError(ctypes.get_last_error(),"readonly disk close")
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
                phase="protocol-transport-preflight"
                transport_preflight()
                if win:
                    phase="native-chap-session"
                    portal=True
                    ps("New-IscsiTargetPortal -TargetPortalAddress 127.0.0.1 -TargetPortalPortNumber 13260 | Out-Null",label="native-portal-create")
                    portal_identity=windows_portal_identity("created-portal-identity")
                    ps("Connect-IscsiTarget -NodeAddress '"+target+"' -TargetPortalAddress 127.0.0.1 -TargetPortalPortNumber 13260 -AuthenticationType ONEWAYCHAP -ChapUsername fixture -ChapSecret fixture-public16 -IsPersistent $false -ReportToPnP $true | Out-Null",90)
                    qscript="$s=@(Get-IscsiSession | Where-Object TargetNodeAddress -eq '"+target+"'); if($s.Count -ne 1 -or -not $s[0].IsConnected -or $s[0].IsPersistent -or $s[0].AuthenticationType -ne 'ONEWAYCHAP'){throw 'session scope'}; $d=@($s[0] | Get-Disk); if($d.Count -ne 1){throw 'disk association'}; $d[0] | Select-Object Number,UniqueId,BusType,Size,IsBoot,IsSystem,IsReadOnly,IsOffline | ConvertTo-Json -Compress"
                    phase="native-disk-identity"
                    d=json.loads(ps(qscript).stdout)
                    assert d["Number"] not in old and d["Size"]==33554432 and str(d["BusType"]) in ("iSCSI","9") and not d["IsBoot"] and not d["IsSystem"] and d["UniqueId"]
                    disk_id=(d["Number"],d["UniqueId"])
                    session_id=ps("$s=@(Get-IscsiSession); if($s.Count -ne 1 -or $s[0].TargetNodeAddress -ne '"+target+"'){throw 'session-identity'}; [string]$s[0].SessionIdentifier",label="native-session-identity").stdout.strip()
                    assert re.fullmatch(r"[A-Za-z0-9:-]{1,128}",session_id)
                    assert d["IsReadOnly"] is True and d["IsOffline"] is False
                    checks.append("native-chap-and-exact-new-disk")
                    r["native_reported_readonly"]=d["IsReadOnly"];r["native_reported_offline"]=d["IsOffline"]
                    phase="native-readonly-raw-read"
                    repeat=json.loads(ps(qscript).stdout)
                    assert (repeat["Number"],repeat["UniqueId"])==disk_id and repeat["Size"]==33554432 and not repeat["IsBoot"] and not repeat["IsSystem"]
                    expected=b"\0"*4096+hashlib.shake_256(b"public native readonly LUN").digest(33554432-8192)+b"\0"*4096
                    assert windows_read(d["Number"])==hashlib.sha256(expected).hexdigest()
                    checks.append("native-readonly-full-payload")
                    phase="native-client-retirement"
                    windows_detach();checks.append("native-session-portal-retired")
                else:
                    phase="native-nfs-rw"
                    m=mount_nfs(w)
                    assert (m/"marker.txt").read_bytes()==b"native synthetic NFS marker\n"
                    data=hashlib.shake_256(b"public native NFS payload").digest(8*1024*1024)
                    with (m/"payload.bin").open("wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
                    assert (m/"payload.bin").read_bytes()==data
                    checks.append("native-nfsv40-rw-payload");detach_nfs()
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
                primary=sys.exc_info()[0] is not None
                try:
                    if win:
                        # If retirement was already attempted unsuccessfully,
                        # the finally path must not issue another mutation.
                        if portal and (logout_dispatched or portal_remove_dispatched):
                            r["client_cleanup_hold"]="unresolved-native-retirement"
                        else:
                            windows_detach();windows_restore_service()
                    else:detach_nfs()
                except Exception as cleanup_error:
                    r["client_cleanup_failure"]={"class":type(cleanup_error).__name__}
                    if not primary:raise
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

#!/usr/bin/env python3
"""Public synthetic SMB3 durable V2 + lease and reconnect feasibility, not product."""
import hashlib, json, os, re, secrets, shutil, signal, socket, stat, subprocess as sp, sys, tempfile, time, uuid
from pathlib import Path
from importlib.metadata import version
from smbprotocol.connection import Connection
from smbprotocol.session import Session
from smbprotocol.tree import TreeConnect
from smbprotocol.open import Open, ImpersonationLevel, FilePipePrinterAccessMask, FileAttributes, ShareAccess, CreateDisposition, CreateOptions, RequestedOplockLevel
from smbprotocol.create_contexts import SMB2CreateDurableHandleRequestV2, SMB2CreateDurableHandleResponseV2, SMB2CreateDurableHandleReconnectV2, SMB2CreateRequestLeaseV2, SMB2CreateResponseLease, SMB2CreateResponseLeaseV2
from smbprotocol.exceptions import SMBResponseException
os.umask(0o077)
os.environ["LC_ALL"]="C.UTF-8"
ARM,OUT=sys.argv[1:];OUT=Path(OUT)
assert ARM in ("toggle-before-regrant","toggle-after-regrant","restart-withdrawn")
assert os.geteuid()==0
ENABLED=True
receipt={"schema":3,"arm":ARM,"scope":"synthetic durable-context configuration reenable and graceful server restart; no product/cache purge/global retirement claim","source":os.environ["FIXTURE_SOURCE_SHA"],"repetitions":[]}
def run(*a,check=True,data=None,timeout=15):
    p=sp.run(a,input=data,text=True,capture_output=True,timeout=timeout)
    if check and p.returncode:raise RuntimeError("command failed: "+a[0])
    return p
def wait(fn,seconds=12):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        v=fn()
        if v:return v
        time.sleep(.15)
    raise AssertionError("bounded observation not established")
def status(exc):
    return int(exc.status)
def retire_group(p):
    def gone():
        try:os.killpg(p.pid,0);return False
        except ProcessLookupError:return True
    if not gone():os.killpg(p.pid,signal.SIGTERM)
    try:p.wait(timeout=5)
    except sp.TimeoutExpired:pass
    try:wait(gone,5);return True
    except AssertionError:
        try:os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        p.wait(timeout=5)
        return False
def trial(i):
    rec={"repeat":i,"checks":{},"cleanup":False,"result":"FAIL"}
    receipt["repetitions"].append(rec)
    w=Path(tempfile.mkdtemp(prefix="fdy-smb-durable-",dir="/run"))
    users=[];group=None;server=None;connections=[];slog=None;phase="prepare"
    durable_now=ENABLED
    try:
        w.chmod(0o755)
        for d in ("private","state","cache","lock","pid","rpc","data"):
            (w/d).mkdir(mode=0o700)
        (w/"data").chmod(0o755)
        import grp,pwd
        candidate="fg"+secrets.token_hex(5)
        assert run("getent","group",candidate,check=False).returncode==2
        run("groupadd",candidate);group=candidate
        names={"a":"fr"+secrets.token_hex(5),"b":"fs"+secrets.token_hex(5)}
        targets={"a":"marker","b":"sibling"}
        payload={r:hashlib.shake_256(secrets.token_bytes(32)).digest(16384) for r in names}
        digests={r:hashlib.sha256(v).hexdigest() for r,v in payload.items()}
        for r,target in targets.items():
            f=w/"data"/target;f.write_bytes(payload[r])
            os.chown(f,0,grp.getgrnam(group).gr_gid);f.chmod(0o660)
        assert (w/"data"/"marker").stat().st_ino!=(w/"data"/"sibling").stat().st_ino
        cfg=w/"smb.conf"
        def config(admit_a):
            allowed=f"{names['a']} {names['b']}" if admit_a else names["b"]
            return f"""[global]
server role = standalone server
security = user
passdb backend = tdbsam:{w}/private/passdb.tdb
private dir = {w}/private
state directory = {w}/state
cache directory = {w}/cache
lock directory = {w}/lock
pid directory = {w}/pid
ncalrpc dir = {w}/rpc
log file = {w}/smb.log
interfaces = 127.0.0.1
bind interfaces only = yes
smb ports = 1445
server min protocol = SMB3_00
server smb encrypt = required
smb2 leases = {"yes" if ENABLED else "no"}
map to guest = Never
load printers = no
disable spoolss = yes
usershare max shares = 0
[fixture]
path = {w}/data
valid users = {allowed}
read only = no
oplocks = {"yes" if ENABLED else "no"}
kernel oplocks = no
kernel share modes = no
posix locking = {"no" if ENABLED else "yes"}
durable handles = {"yes" if durable_now else "no"}
"""
        cfg.write_text(config(True))
        run("testparm","-s",str(cfg))
        effective={}
        for parameter in ("read only","oplocks","kernel oplocks","kernel share modes","posix locking","durable handles"):
            effective[parameter]=run("testparm","-s","--section-name=fixture","--parameter-name="+parameter,str(cfg)).stdout.strip().lower()
        assert effective=={"read only":"no","oplocks":"yes" if ENABLED else "no","kernel oplocks":"no","kernel share modes":"no","posix locking":"no" if ENABLED else "yes","durable handles":"yes" if ENABLED else "no"}
        effective["smb2 leases"]=run("testparm","-s","--parameter-name=smb2 leases",str(cfg)).stdout.strip().lower()
        assert effective["smb2 leases"]==("yes" if ENABLED else "no")
        rec["effective_profile"]=effective
        for role,name in names.items():
            assert run("getent","passwd",name,check=False).returncode==2
            assert run("getent","group",name,check=False).returncode==2
            run("useradd","-U","-M","-s","/usr/sbin/nologin","-G",group,name);users.append(name)
            pw=secrets.token_hex(24)
            run("smbpasswd","-s","-c",str(cfg),"-a",name,data=pw+"\n"+pw+"\n")
            auth=w/(role+".auth")
            auth.write_text(f"username = {name}\npassword = {pw}\n");del pw
            assert stat.S_IMODE(auth.stat().st_mode)==0o600
            p=run("runuser","-u",name,"--","sha256sum",str(w/"data"/targets[role]))
            assert p.stdout.split()[0]==digests[role]
        def fresh(role,command):
            return run("smbclient","//127.0.0.1/fixture","-s",str(cfg),"-I","127.0.0.1","-p","1445","-t","4","-A",str(w/(role+".auth")),"--client-protection=encrypt","-m","SMB3","-c",command,check=False)
        def fresh_exact(role,label):
            dest=w/label
            q=fresh(role,f"get {targets[role]} {dest}")
            return q.returncode==0 and dest.is_file() and dest.read_bytes()==payload[role]
        def fresh_denied(role,stage):
            q=fresh(role,"ls")
            transcript=q.stdout+q.stderr
            codes=set(re.findall(r"NT_STATUS_[A-Z0-9_]+",transcript))
            assert q.returncode!=0
            if stage=="session":
                assert re.search(r"session setup failed",transcript,re.I) and codes.intersection({"NT_STATUS_ACCOUNT_DISABLED","NT_STATUS_LOGON_FAILURE","NT_STATUS_ACCESS_DENIED"})
            else:
                assert re.search(r"tree connect failed",transcript,re.I) and "NT_STATUS_ACCESS_DENIED" in codes
            return sorted(codes)
        def change_acl(allow):
            next_cfg=w/"next.conf";next_cfg.write_text(config(allow))
            run("testparm","-s",str(next_cfg));os.replace(next_cfg,cfg)
            run("smbcontrol","-s",str(cfg),"smbd","reload-config")
            if not allow:run("smbcontrol","-s",str(cfg),"smbd","close-denied-share","fixture")
        def set_disabled(disabled):
            run("smbpasswd","-c",str(cfg),"-d" if disabled else "-e",names["a"])
            flags=run("pdbedit","-s",str(cfg),"-L","-v","-u",names["a"]).stdout
            assert bool(re.search(r"Account Flags:\s*\[[^]]*D",flags))==disabled
        def census():
            raw=run("smbstatus","-s",str(cfg),"--json").stdout
            def strict(pairs):
                result={}
                for k,v in pairs:
                    assert k not in result,"duplicate observation key"
                    result[k]=v
                return result
            data=json.loads(raw,object_pairs_hook=strict)
            sessions,trees=data["sessions"],data["tcons"]
            assert isinstance(sessions,dict) and isinstance(trees,dict)
            result={}
            for role,name in names.items():
                ss=[r for r in sessions.values() if r.get("username")==name]
                ids={str(r["session_id"]) for r in ss}
                tt=[t for t in trees.values() if t.get("service")=="fixture" and str(t["session_id"]) in ids]
                for t in tt:
                    s=next(r for r in ss if str(r["session_id"])==str(t["session_id"]))
                    assert s["server_id"]==t["server_id"]
                    assert s["encryption"]["degree"]=="full" or t["encryption"]["degree"]=="full"
                result[role]={"sessions":len(ss),"trees":len(tt),"identity":sorted((str(t["session_id"]),str(t["tcon_id"]),str(t["server_id"]["pid"]),str(t["server_id"]["unique_id"])) for t in tt)}
            return result
        def counts(c):
            return {r:{k:c[r][k] for k in ("sessions","trees")} for r in names}
        def proc_identity(pid):
            p=Path("/proc")/str(pid)
            try:raw=(p/"stat").read_text()
            except FileNotFoundError:return None
            fields=raw[raw.rfind(")")+2:].split()
            birth,state,session=fields[19],fields[0],int(fields[3])
            assert session==server.pid
            if state!="Z":
                ex=(p/"exe").stat();expected=Path(shutil.which("smbd")).stat()
                assert (ex.st_dev,ex.st_ino)==(expected.st_dev,expected.st_ino)
            return birth,state
        def pin(c,role):
            assert c[role]["sessions"]==c[role]["trees"]==1
            pid=c[role]["identity"][0][2]
            ident=proc_identity(pid);assert ident and ident[1]!="Z"
            return pid,ident[0]
        def kernel_fd(role,pinned):
            pid,birth=pinned;ident=proc_identity(pid)
            if ident is None:return 0
            assert ident[0]==birth
            if ident[1]=="Z":return 0
            target=(w/"data"/targets[role]).stat()
            found=0
            for fd in (Path("/proc")/pid/"fd").iterdir():
                try:st=fd.stat()
                except FileNotFoundError:raise AssertionError("FD observation raced")
                if (st.st_dev,st.st_ino)==(target.st_dev,target.st_ino):found+=1
            ident2=proc_identity(pid)
            assert ident2 and ident2[0]==birth and ident2[1]!="Z"
            return found
        class Client:
            def __init__(self,role,guid=None):
                nonlocal phase
                self.role=role;self.guid=guid or uuid.uuid4();self.closed=False
                auth=dict(line.split(" = ",1) for line in (w/(role+".auth")).read_text().splitlines())
                self.conn=Connection(self.guid,"127.0.0.1",port=1445)
                connections.append(self)
                phase="connect_"+role
                self.conn.connect(timeout=8)
                phase="authenticate_"+role
                self.session=Session(self.conn,auth["username"],auth["password"],require_encryption=True,auth_protocol="ntlm")
                self.session.connect();assert self.session.encrypt_data is True
                phase="tree_"+role
                self.tree=TreeConnect(self.session,r"\\127.0.0.1\fixture");self.tree.connect()
                self.handle=None
            def open(self,contexts=None,lease=False):
                self.handle=Open(self.tree,targets[self.role])
                access=FilePipePrinterAccessMask.GENERIC_READ|FilePipePrinterAccessMask.GENERIC_WRITE
                share=ShareAccess.FILE_SHARE_READ|ShareAccess.FILE_SHARE_WRITE|ShareAccess.FILE_SHARE_DELETE
                responses=self.handle.create(ImpersonationLevel.Impersonation,access,FileAttributes.FILE_ATTRIBUTE_NORMAL,share,
                    CreateDisposition.FILE_OPEN,CreateOptions.FILE_NON_DIRECTORY_FILE,create_contexts=contexts,
                    oplock_level=RequestedOplockLevel.SMB2_OPLOCK_LEVEL_LEASE if lease else RequestedOplockLevel.SMB2_OPLOCK_LEVEL_NONE)
                self.file_id=self.handle.file_id;assert len(self.file_id)==16
                return responses or []
            def read(self):
                assert self.handle.file_id==self.file_id
                assert self.handle.read(0,len(payload[self.role]))==payload[self.role]
            def abrupt(self):
                if not self.closed:
                    self.conn.disconnect(False);self.closed=True
            def close(self):
                if not self.closed and self.handle is not None:
                    self.handle.close();self.handle=None
                self.abrupt()
        def lease_req(key):
            lease=SMB2CreateRequestLeaseV2()
            lease["lease_key"]=key;lease["lease_state"]=0x03;lease["lease_flags"]=0
            lease["lease_duration"]=0;lease["parent_lease_key"]=b"\x00"*16;lease["epoch"]=b"\x00\x00";lease["reserved"]=0
            return lease
        def grant_contexts(guid,key):
            d=SMB2CreateDurableHandleRequestV2()
            d["timeout"]=60000;d["flags"]=0;d["reserved"]=0;d["create_guid"]=guid
            return [d,lease_req(key)]
        def reconnect_contexts(old_id,guid,key):
            d=SMB2CreateDurableHandleReconnectV2()
            d["file_id"]=old_id;d["create_guid"]=guid;d["flags"]=0
            return [d,lease_req(key)]
        phase="startup"
        slog=(w/"server.log").open("w")
        server=sp.Popen(["smbd","-F","--no-process-group","-s",str(cfg)],stdout=slog,stderr=slog,start_new_session=True)
        def listener():
            if server.poll() is not None:raise RuntimeError("server exited before listener")
            with socket.socket() as sock:
                sock.settimeout(.3)
                return sock.connect_ex(("127.0.0.1",1445))==0
        wait(listener)
        wait(lambda:fresh_exact("a","startup-a"))
        assert fresh_exact("b","startup-b")
        phase="durable_and_lease_request"
        pa=Client("a");pb=Client("b")
        create_guid=uuid.uuid4();lease_key=secrets.token_bytes(16)
        response=pa.open(grant_contexts(create_guid,lease_key),lease=True)
        dur=[x for x in response if isinstance(x,SMB2CreateDurableHandleResponseV2)]
        leases=[x for x in response if isinstance(x,(SMB2CreateResponseLease,SMB2CreateResponseLeaseV2))]
        assert len(dur)<=1 and len(leases)<=1
        grant={"durable_v2":bool(dur),"lease_granted":bool(leases),"oplock_level":pa.handle.oplock_level}
        if dur:
            grant["timeout_ms"]=dur[0]["timeout"].get_value()
            grant["durable_flags"]=dur[0]["flags"].get_value()
            assert grant["durable_flags"]==0 and grant["timeout_ms"]>0
        if leases:
            assert leases[0]["lease_key"].get_value()==lease_key
            grant["lease_state"]=leases[0]["lease_state"].get_value()
        rec["grant"]=grant
        pa.read();pb.open();pb.read()
        base=wait(lambda:(lambda c:c if all(c[r]["sessions"]==c[r]["trees"]==1 for r in names) else None)(census()))
        pins={r:pin(base,r) for r in names}
        assert pins["a"][0]!=pins["b"][0]
        assert all(kernel_fd(r,pins[r])>0 for r in names)
        rec["checks"]["baseline_both_exact_read_and_kernel_presence"]=True
        def sibling():
            pb.read()
            c=census()
            assert c["b"]["identity"]==base["b"]["identity"] and kernel_fd("b",pins["b"])>0
        if not ENABLED:
            # Expected no durable grant; keep any contrary observation adverse.
            rec["classification"]="NO_DURABLE_OR_CACHE_LEASE_GRANT" if not dur and not leases and pa.handle.oplock_level==0 else "UNEXPECTED_DURABLE_OR_CACHE_GRANT"
            pa.close();pb.close()
        else:
            assert dur and leases and grant["lease_state"]&0x02 and pa.handle.oplock_level==0xff,"actual durable/handle-cache grant required"
            old_id=pa.file_id
            client_guid=pa.guid
            def reconnect():
                nonlocal phase
                c=Client("a",client_guid)
                phase="durable_reconnect_create"
                try:
                    c.open(reconnect_contexts(old_id,create_guid,lease_key),lease=True)
                except SMBResponseException as exc:
                    code=status(exc);c.abrupt()
                    return None,{"accepted":False,"status":f"0x{code:08x}"}
                persistent_same=c.file_id[:8]==old_id[:8]
                assert persistent_same,"reconnect changed persistent file identity"
                c.read()
                return c,{"accepted":True,"persistent_file_id_preserved":True,"exact_payload":True}
            if ARM=="reconnect-control":
                phase="transport_loss"
                started=time.monotonic();pa.abrupt()
                wait(lambda:census()["a"]["trees"]==0)
                sibling()
                rec["checks"]["disconnected_original_live_tree_absent"]=True
                c,obs=reconnect()
                obs["elapsed_ms"]=round((time.monotonic()-started)*1000)
                rec["reconnect_control"]=obs
                assert c is not None and obs["elapsed_ms"]<grant["timeout_ms"],"positive durable reconnect required"
                sibling();c.close();pb.close()
                rec["classification"]="DURABLE_RECONNECT_OBSERVED"
            else:
                if ARM in ("toggle-before-regrant","toggle-after-regrant","restart-withdrawn"):
                    phase="transport_loss_before_revocation"
                    started=time.monotonic();pa.abrupt()
                    wait(lambda:census()["a"]["trees"]==0)
                    rec["checks"]["disconnected_original_live_tree_absent"]=True
                    rec["original_kernel_presence_after_disconnect"]=kernel_fd("a",pins["a"])>0
                else:
                    started=None
                phase="disable_account"
                set_disabled(True)
                rec["disabled_fresh_status"]=fresh_denied("a","session")
                sibling()
                if ARM=="live-fence":
                    pa.read()
                    rec["checks"]["live_old_id_survives_account_disable"]=True
                phase="withdraw_acl_and_fence"
                if ARM.startswith("toggle-"):durable_now=False
                change_acl(False)
                rec["durable_setting_after_fence"]=run("testparm","-s","--section-name=fixture","--parameter-name=durable handles",str(cfg)).stdout.strip().lower()
                assert rec["durable_setting_after_fence"]==("yes" if durable_now else "no")
                after=wait(lambda:(lambda c:c if c["a"]["trees"]==0 and c["b"]["identity"]==base["b"]["identity"] else None)(census()))
                rec["after_fence"]=counts(after)
                rec["original_kernel_presence_after_fence"]=kernel_fd("a",pins["a"])>0
                sibling()
                if ARM=="live-fence":
                    assert not rec["original_kernel_presence_after_fence"]
                    try:pa.read()
                    except SMBResponseException as exc:
                        code=status(exc)
                        assert code in {0xc00000c9,0xc0000128,0xc0000203,0xc0000022,0xc0000008,0xc000035c}
                        rec["live_old_id_denial"]=f"0x{code:08x}"
                    else:raise AssertionError("revoked original ID still reads")
                    started=time.monotonic();pa.abrupt()
                # Account and share admission gates are tested independently;
                # neither is credited as durable-state destruction.
                if ARM=="quarantine-expiry":
                    phase="quarantine_withdrawn_access_until_granted_window_expires"
                    assert started is not None and 0<grant["timeout_ms"]<=60000,"unbounded granted timeout"
                    end=started+grant["timeout_ms"]/1000+2
                    while time.monotonic()<end:
                        sibling()
                        assert census()["a"]["trees"]==0
                        time.sleep(min(.5,max(0,end-time.monotonic())))
                    rec["quarantine_elapsed_ms"]=round((time.monotonic()-started)*1000)
                    rec["quarantine_disabled_status"]=fresh_denied("a","session")
                    assert rec["quarantine_elapsed_ms"]>=grant["timeout_ms"]+1900
                if ARM=="restart-withdrawn":
                    # Graceful restart of the same isolated daemon, same retained
                    # state/lock/cache/private directories and passdb. This lane
                    # explicitly allows sibling interruption; it cannot claim
                    # selective continuity or prove physical power-loss safety.
                    phase="restart_with_access_withdrawn"
                    pb.close()
                    assert retire_group(server),"original daemon retirement failed"
                    rec["checks"]["original_server_retired"]=True
                    server=sp.Popen(["smbd","-F","--no-process-group","-s",str(cfg)],stdout=slog,stderr=slog,start_new_session=True)
                    wait(listener)
                    rec["checks"]["restarted_listener"]=True
                    rec["restart_disabled_fresh_status"]=fresh_denied("a","session")
                    assert fresh_exact("b","sibling-after-restart")
                    rec["checks"]["fresh_sibling_after_restart"]=True
                    pb=Client("b");pb.open();pb.read()
                    base=wait(lambda:(lambda c:c if c["b"]["sessions"]==c["b"]["trees"]==1 and c["a"]["trees"]==0 else None)(census()))
                    pins["b"]=pin(base,"b")
                    assert kernel_fd("b",pins["b"])>0
                    rec["checks"]["new_sibling_identity_bound"]=True
                    sibling()
                if ARM=="toggle-before-regrant":
                    phase="restore_durable_setting_while_access_withdrawn"
                    durable_now=True
                    change_acl(False)
                    assert fresh_denied("a","session")
                    sibling()
                phase="reenable_account_share_still_withdrawn"
                set_disabled(False)
                rec["withdrawn_share_fresh_status"]=fresh_denied("a","tree")
                sibling()
                phase="explicit_synthetic_regrant"
                change_acl(True)
                # Prove tree admission using ls, not a fresh open of target A,
                # which could invalidate or break the old lease before the test.
                wait(lambda:fresh("a","ls").returncode==0)
                sibling()
                if ARM=="toggle-after-regrant":
                    phase="restore_durable_setting_after_regrant"
                    durable_now=True
                    change_acl(True)
                    assert fresh("a","ls").returncode==0
                    sibling()
                # Confirm the setting is back on before the only stale probe.
                assert durable_now
                rec["durable_setting_before_stale_probe"]=run("testparm","-s","--section-name=fixture","--parameter-name=durable handles",str(cfg)).stdout.strip().lower()
                assert rec["durable_setting_before_stale_probe"]=="yes"
                phase="stale_durable_reconnect_after_regrant"
                c,obs=reconnect()
                obs["elapsed_ms"]=round((time.monotonic()-started)*1000)
                rec["post_regrant_old_context"]=obs
                if ARM=="quarantine-expiry":
                    assert obs["elapsed_ms"]>=grant["timeout_ms"]+1900
                    obs["after_granted_window"]=True
                else:
                    assert obs["elapsed_ms"]<grant["timeout_ms"],"reconnect window elapsed; no revocation conclusion"
                    obs["after_granted_window"]=False
                if c:
                    c.close()
                    rec["classification"]="OLD_DURABLE_CONTEXT_RESTORED_AFTER_REGRANT"
                else:
                    assert obs["status"] in {"0xc0000034","0xc0000128","0xc0000008","0xc0000022","0xc00000c9","0xc0000203"}
                    rec["classification"]="OLD_DURABLE_CONTEXT_DENIED_AFTER_REGRANT"
                assert fresh_exact("a","fresh-after-regrant")
                sibling();pb.close()
        phase="verify_retirement_and_bytes"
        gone=wait(lambda:(lambda c:c if all(c[r]["sessions"]==c[r]["trees"]==0 for r in names) else None)(census()))
        rec["checks"]["live_sessions_trees_retired"]=True
        assert all(hashlib.sha256((w/"data"/targets[r]).read_bytes()).hexdigest()==digests[r] for r in names)
        rec["checks"]["synthetic_bytes_preserved"]=True
        rec["result"]="PASS"
    except Exception as e:
        rec["failure"]={"phase":phase,"category":type(e).__name__}
        if isinstance(e,SMBResponseException):rec["failure"]["nt_status"]=f"0x{status(e):08x}"
        if isinstance(e,AssertionError) and str(e) in {"actual durable/handle-cache grant required","positive durable reconnect required","reconnect changed persistent file identity","reconnect window elapsed; no revocation conclusion","revoked original ID still reads","bounded observation not established","FD observation raced","duplicate observation key"}:rec["failure"]["reason"]=str(e)
    finally:
        clean=True
        for c in connections:
            try:c.abrupt()
            except Exception:clean=False
        if server:clean=retire_group(server) and clean
        if slog:slog.close()
        for u in users:
            clean=run("userdel",u,check=False).returncode==0 and clean
            if run("getent","group",u,check=False).returncode==0:clean=run("groupdel",u,check=False).returncode==0 and clean
            clean=run("getent","passwd",u,check=False).returncode==2 and run("getent","group",u,check=False).returncode==2 and clean
        if group:clean=run("groupdel",group,check=False).returncode==0 and run("getent","group",group,check=False).returncode==2 and clean
        shutil.rmtree(w);rec["cleanup"]=clean and not w.exists()
        if not rec["cleanup"]:rec["result"]="FAIL"
try:
    run("ip","link","set","lo","up")
    assert [x["ifname"] for x in json.loads(run("ip","-j","link","show").stdout)]==["lo"]
    receipt["isolated_loopback_only"]=True
    receipt["client_library"]=version("smbprotocol");assert receipt["client_library"]=="1.17.0"
    receipt["samba_version"]=run("smbd","--version").stdout.strip()
    for i in (1,2):trial(i)
    receipt["result"]="OBSERVED" if all(r["result"]=="PASS" and r["cleanup"] for r in receipt["repetitions"]) else "UNQUALIFIED"
finally:
    OUT.write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n");OUT.chmod(0o644);print(json.dumps(receipt,sort_keys=True))
sys.exit(0 if receipt.get("result")=="OBSERVED" else 1)

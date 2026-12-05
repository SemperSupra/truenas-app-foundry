#!/usr/bin/env python3
"""Public-only native Samba credential vs live-tree withdrawal experiment."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import pwd
import subprocess as sp
import sys
import tempfile
import time
import uuid
from importlib.metadata import version
from smbprotocol.connection import Connection
from smbprotocol.session import Session
from smbprotocol.tree import TreeConnect
from smbprotocol.open import Open, ImpersonationLevel, FilePipePrinterAccessMask, FileAttributes, ShareAccess, CreateDisposition, CreateOptions
from smbprotocol.exceptions import SMBResponseException
from smbprotocol.open import SMB2LockElement, SMB2LockRequest, SMB2LockResponse

os.umask(0o077)
os.environ["LC_ALL"] = "C.UTF-8"
ARM = sys.argv[1]
OUT = Path(sys.argv[2])
assert ARM in ("disable-only", "disable-and-fence", "owner-close")
assert os.geteuid() == 0
PROFILE = os.environ.get("FIXTURE_SHARE_MODE", "corrected")
assert PROFILE == "corrected"
FILE_PROFILE=os.environ["FIXTURE_FILE_PROFILE"]
assert FILE_PROFILE=="same-file"
LOCK_PROFILE=os.environ["FIXTURE_LOCK_PROFILE"]
assert re.fullmatch(r"s[01]f[01]o[01]",LOCK_PROFILE)
SHARE_RW=LOCK_PROFILE[1]=="1"
FILE_RW=LOCK_PROFILE[3]=="1"
OPEN_RW=LOCK_PROFILE[5]=="1"
RANGE_PROFILE=os.environ["FIXTURE_RANGE_PROFILE"]
SEQUENCE=os.environ["FIXTURE_SEQUENCE"]
assert LOCK_PROFILE=="s1f1o1" and RANGE_PROFILE=="within-eof" and SEQUENCE=="read-only-probe"
OUT.parent.mkdir(parents=True, exist_ok=True)
receipt = {"schema": 8, "lock_profile":LOCK_PROFILE,"range_profile":RANGE_PROFILE,"sequence":SEQUENCE, "factors":{"share_rw":SHARE_RW,"file_rw":FILE_RW,"open_rw":OPEN_RW}, "share_mode": PROFILE, "file_profile":FILE_PROFILE, "arm": ARM, "repetitions": [], "source": os.environ.get("FIXTURE_SOURCE_SHA", "unknown"), "scope": "synthetic SMB3 uncertain unlock recovery after denied competing read; selective fencing versus no fence and explicit owner close; no payload writes"}
def run(*args, data=None, check=True, timeout=15):
    p = sp.run(args, input=data, text=True, capture_output=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError("command failed: " + args[0])
    return p

def await_true(fn, seconds=12):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = fn()
        if result:
            return result
        time.sleep(0.15)
    raise AssertionError("bounded observation not established")

def process_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False

def retire_server(p):
    if process_alive(p.pid):
        os.killpg(p.pid, signal.SIGTERM)
    try:
        p.wait(timeout=5)
    except sp.TimeoutExpired:
        pass
    until = time.monotonic() + 5
    while process_alive(p.pid) and time.monotonic() < until:
        time.sleep(.1)
    if process_alive(p.pid):
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=5)
        return False
    return True

def trial(i):
    rec = {"repeat": i, "checks": {}, "cleanup": False, "result": "FAIL"}
    receipt["repetitions"].append(rec)
    w = Path(tempfile.mkdtemp(prefix="smb-revoke-", dir="/run"))
    users = []
    shared_group = None
    clients = []
    held_clients = []
    server = None
    logs = []
    phase = "prepare"
    try:
        w.chmod(0o755)
        for d in ("private", "state", "cache", "lock", "pid", "rpc", "data"):
            (w/d).mkdir(mode=0o755 if d == "data" else 0o700)
        # A requested mode is masked by umask: only this public synthetic share
        # directory gets the explicit read/traverse permission in the treatment.
        # All private/state/auth material stays under the restrictive default.
        before_mode = stat.S_IMODE((w/"data").stat().st_mode)
        assert before_mode == 0o700
        if PROFILE == "corrected":
            (w/"data").chmod(0o755)
        actual_mode = stat.S_IMODE((w/"data").stat().st_mode)
        assert actual_mode == (0o755 if PROFILE == "corrected" else 0o700)
        assert stat.S_IMODE((w/"private").stat().st_mode) == 0o700
        rec["permissions"] = {"requested": "0755", "masked": format(before_mode,"04o"), "effective": format(actual_mode,"04o"), "profile": PROFILE}
        names = ["fr" + secrets.token_hex(5), "fs" + secrets.token_hex(5)]
        a, b = names
        marker = secrets.token_hex(32).encode() + b"\n"
        payload=marker+hashlib.shake_256(marker).digest(16384-len(marker))
        (w/"data"/"marker").write_bytes(payload)
        (w/"data"/"marker").chmod(0o644)
        if FILE_RW:
            import grp
            group="fg"+secrets.token_hex(5)
            assert run("getent","group",group,check=False).returncode==2
            run("groupadd",group);shared_group=group
            os.chown(w/"data"/"marker",0,grp.getgrnam(group).gr_gid)
            (w/"data"/"marker").chmod(0o660)
        digest = hashlib.sha256(payload).hexdigest()
        targets={"a":"marker","b":"marker" if FILE_PROFILE=="same-file" else "sibling"}
        if FILE_PROFILE=="distinct-file":
            (w/"data"/"sibling").write_bytes(marker);(w/"data"/"sibling").chmod(0o644)
            assert (w/"data"/"sibling").stat().st_ino!=(w/"data"/"marker").stat().st_ino
        cfg = w/"smb.conf"
        cfg.write_text(f"""[global]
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
map to guest = Never
load printers = no
disable spoolss = yes
usershare max shares = 0
[fixture]
path = {w}/data
valid users = {a} {b}
read only = {"no" if SHARE_RW else "yes"}
durable handles = no
locking = yes
strict locking = yes
""")
        run("testparm", "-s", str(cfg))
        effective={}
        for parameter in ("read only","locking","strict locking","posix locking","durable handles"):
            v=run("testparm","-s","--section-name=fixture","--parameter-name="+parameter,str(cfg)).stdout.strip().lower()
            assert v in {"yes","no","auto"}
            effective[parameter]=v
        assert effective["locking"]=="yes" and effective["strict locking"]=="yes" and effective["durable handles"]=="no"
        assert effective["read only"]==("no" if SHARE_RW else "yes")
        rec["effective_lock_profile"]=effective
        for role, name in zip(("a", "b"), names):
            assert run("getent", "passwd", name, check=False).returncode == 2
            assert run("getent", "group", name, check=False).returncode == 2
            args_user=["useradd","-U","-M","-s","/usr/sbin/nologin"]
            if shared_group:args_user+=["-G",shared_group]
            run(*args_user,name)
            users.append(name)
            password = secrets.token_hex(24)
            run("smbpasswd", "-s", "-c", str(cfg), "-a", name, data=password+"\n"+password+"\n")
            (w/(role+".auth")).write_text(f"username = {name}\npassword = {password}\n")
            del password
            flags = run("pdbedit", "-s", str(cfg), "-L", "-v", "-u", name).stdout
            assert re.search(r"Account Flags:\s*\[[^]]*U", flags) and not re.search(r"Account Flags:\s*\[[^]]*D", flags)
            posix = run("runuser","-u",name,"--","sha256sum",str(w/"data"/"marker"),check=False)
            ok = posix.returncode == 0 and posix.stdout.split()[0] == digest
            rec["permissions"][role+"_posix_exact_read"] = ok
            assert ok == (PROFILE == "corrected")
            assert stat.S_IMODE((w/(role+".auth")).stat().st_mode) == 0o600

        def args(role):
            return ["smbclient", "//127.0.0.1/fixture", "-s", str(cfg), "-I", "127.0.0.1", "-p", "1445", "-t", "4", "-A", str(w/(role+".auth")), "--client-protection=encrypt", "-m", "SMB3"]
        def fresh(role, cmd):
            return run(*args(role), "-c", cmd, check=False)
        fixture_uids = {r: pwd.getpwnam(n).pw_uid for r,n in zip(('a','b'),names)}
        def json_load(raw):
            # Reject duplicate JSON keys instead of silently applying last-writer-wins.
            def strict(pairs):
                result={}
                for k,v in pairs:
                    assert k not in result,"duplicate observation key"
                    result[k]=v
                return result
            return json.loads(raw,object_pairs_hook=strict)
        def extract(files):
            assert isinstance(files,dict)
            out={r:[] for r in ("a","b")}
            targets_by_path={str(w/"data"/n): (w/"data"/n).stat().st_ino for n in set(targets.values())}
            for k,f in files.items():
                assert isinstance(f,dict) and isinstance(f.get("opens"),dict)
                spath,fname=f.get("service_path"),f.get("filename")
                path=os.path.normpath(k)
                fields=os.path.normpath(os.path.join(spath,fname)) if isinstance(spath,str) and isinstance(fname,str) else None
                if path not in targets_by_path and fields not in targets_by_path:
                    continue
                actual=path if path in targets_by_path else fields
                assert isinstance(f.get("fileid"),dict) and f["fileid"].get("inode")==targets_by_path[actual],"file identity mismatch"
                for key,h in f["opens"].items():
                    uid=int(h["uid"])
                    assert uid in fixture_uids.values(),"unexpected open identity on fixture"
                    role=next(r for r,v in fixture_uids.items() if v==uid)
                    assert actual==str(w/"data"/targets[role]),"open on wrong role target"
                    out[role].append((str(h["server_id"]["pid"]),str(h["server_id"]["unique_id"]),str(h["share_file_id"])))
            return {r:sorted(v) for r,v in out.items()}
        def text_locks():
            # Parse only exact run-owned share path, numeric UID and process ID.
            # No raw names, paths, or process IDs are retained in evidence.
            text=run("smbstatus","-s",str(cfg),"-L","-n").stdout
            out={r:[] for r in ("a","b")}
            for line in text.splitlines():
                if str(w/"data") not in line:continue
                m=re.match(r"^\s*(\d+(?::\d+)?)\s+(\d+)\s+",line)
                assert m,"unknown textual lock row"
                pid,uid=m.groups();uid=int(uid)
                assert uid in fixture_uids.values(),"unexpected textual lock UID"
                role=next(r for r,v in fixture_uids.items() if v==uid)
                assert re.search(re.escape(str(w/"data"))+r"\s+"+re.escape(targets[role])+r"(?:\s|$)",line),"text lock path mismatch"
                out[role].append(pid.split(":")[-1])
            return {r:sorted(v) for r,v in out.items()}
        process_pins={}
        def proc_identity(pid):
            p=Path('/proc')/pid
            try:
                raw=(p/'stat').read_text()
            except FileNotFoundError:return None
            fields=raw[raw.rfind(')')+2:].split()
            birth,state,session=fields[19],fields[0],int(fields[3])
            # Linux comm/process title is mutable; compare the executable inode
            # and the run-owned session instead. For already-pinned zombies,
            # the executable link may be absent but birth/session still bind it.
            assert session==server.pid, 'foreign server session'
            if state!='Z':
                try:
                    executable=(p/'exe').stat()
                except FileNotFoundError:raise AssertionError('server executable observation absent')
                expected=Path(shutil.which('smbd')).stat()
                assert (executable.st_dev,executable.st_ino)==(expected.st_dev,expected.st_ino),'unexpected executable identity'
            return birth,state
        def kernel_presence(role,pid):
            target=(w/'data'/targets[role]).stat()
            identity=proc_identity(pid)
            if identity is None:return None,0
            assert identity[0]==process_pins[role][1], 'server PID reuse'
            if identity[1]=='Z':return identity,0
            fds=Path('/proc')/pid/'fd'
            observed=0
            # Denied or racy observations fail closed, never become empty census.
            for fd in fds.iterdir():
                try: st=fd.stat()
                except FileNotFoundError:raise AssertionError('FD observation changed')
                if (st.st_dev,st.st_ino)==(target.st_dev,target.st_ino):observed+=1
            after=proc_identity(pid)
            assert after is not None and after[0]==identity[0] and after[1]!='Z', 'server identity changed during FD census'
            return identity,observed
        def census():
            data=json_load(run("smbstatus","-s",str(cfg),"--json").stdout)
            sessions,trees,files=(data[k] for k in ("sessions","tcons","open_files"))
            assert all(isinstance(v,dict) for v in (sessions,trees,files))
            aggregate=extract(files)
            text=text_locks()
            per_user={}
            for role,name in zip(("a","b"),names):
                d=json_load(run("smbstatus","-s",str(cfg),"-L","-n","-u",name,"--json").stdout)
                filtered=extract(d["open_files"])
                assert not filtered["b" if role=="a" else "a"],"user filter escaped scope"
                per_user[role]=filtered[role]
            diag=rec["last_census"]={"aggregate_open_counts":{r:len(aggregate[r]) for r in aggregate},"text_open_counts":{r:len(text[r]) for r in text},"per_user_open_counts":{r:len(per_user[r]) for r in per_user},"roles":{}}
            # The prior controlled DOE disproved completeness of both aggregate
            # views on one inode and the per-user view in both layouts. Retain all
            # three; none can alone certify closure. Never hide a positive open.
            out={}
            for role,name in zip(("a","b"),names):
                uid=fixture_uids[role]
                ss=[row for row in sessions.values() if row.get("username")==name]
                ids={str(row["session_id"]) for row in ss}
                tt=[t for t in trees.values() if t.get("service")=="fixture" and str(t["session_id"]) in ids]
                rd={"sessions":len(ss),"trees":len(tt),"session_encryption":[],"tree_encryption":[]}
                diag["roles"][role]=rd
                assert len(ss)<=1 and len(tt)<=1,"ambiguous fixture session census"
                for t in tt:
                    row=next(row for row in ss if str(row["session_id"])==str(t["session_id"]))
                    assert t["server_id"]==row["server_id"] and int(row["uid"])==uid,"session/tree identity mismatch"
                    sd=row["encryption"]["degree"];td=t["encryption"]["degree"]
                    rd["session_encryption"].append(sd);rd["tree_encryption"].append(td)
                    assert sd=="full" or td=="full","no independently full encryption"
                if role not in process_pins:
                    assert len(ss)==len(tt)==1,"initial server process binding absent"
                    pid=str(ss[0]["server_id"]["pid"])
                    ident=proc_identity(pid)
                    assert ident is not None and ident[1]!='Z',"initial server process absent"
                    process_pins[role]=(pid,ident[0],str(ss[0]["server_id"]["unique_id"]))
                pid,birth,unique=process_pins[role]
                if ss:
                    assert str(ss[0]["server_id"]["pid"])==pid and str(ss[0]["server_id"]["unique_id"])==unique,"server process binding changed"
                ident,fd_count=kernel_presence(role,pid)
                if ident is None or ident[1]=='Z':
                    assert not ss and not tt,"live session on absent process"
                rd["kernel_matching_fd_count"]=fd_count
                rd["kernel_file_present"]=fd_count>0
                rd["server_process_observed"]=ident is not None and ident[1]!='Z'
                # Every positive native census record must map to this exact
                # process. A negative native count is not considered absence.
                for row in aggregate[role]+per_user[role]:
                    assert row[0]==pid and row[1]==unique and fd_count>0,"native positive contradicts kernel census"
                for p in text[role]:
                    assert p==pid and fd_count>0,"text positive contradicts kernel census"
                if fd_count>0 and not aggregate[role]:rec["aggregate_incomplete_observed"]=True
                if fd_count>0 and not per_user[role]:rec["scoped_incomplete_observed"]=True
                # handles is binary presence for THIS controlled single open,
                # not an inferred global SMB handle count. Exact file ID is
                # separately verified by client.read; PID generation and inode
                # anchor the independent kernel observation.
                target=(w/"data"/targets[role]).stat()
                out[role]={"sessions":len(ss),"trees":len(tt),"identity":[(str(t["session_id"]),str(t["tcon_id"]),str(t["server_id"]["unique_id"])) for t in tt],"handles":int(fd_count>0),"handle_identity":[(pid,birth,target.st_dev,target.st_ino)] if fd_count else []}
            assert process_pins["a"][0]!=process_pins["b"][0],"clients share one server process; unqualified"
            return out
        def count(c):
            return {r: {"sessions": c[r]["sessions"], "trees": c[r]["trees"], "handles":c[r]["handles"]} for r in ("a","b")}
        def valid_file(path):
            return path.is_file() and path.read_bytes() == payload
        class Held:
            def __init__(self,role):
                nonlocal phase
                phase="held_"+role+"_connect"
                rec.setdefault("held_client",{})[role]={}
                obs=rec["held_client"][role]
                auth=dict(line.split(" = ",1) for line in (w/(role+".auth")).read_text().splitlines())
                self.conn=Connection(uuid.uuid4(),"127.0.0.1",port=1445)
                held_clients.append(self)
                self.closed=False
                self.conn.connect(timeout=8)
                obs["connected"]=True
                phase="held_"+role+"_authenticate"
                self.session=Session(self.conn,auth["username"],auth["password"],require_encryption=True,auth_protocol="ntlm")
                self.session.connect()
                assert self.session.encrypt_data is True
                obs["encrypted_session"]=True
                phase="held_"+role+"_tree"
                self.tree=TreeConnect(self.session,r"\\127.0.0.1\fixture")
                self.tree.connect()
                obs["tree_connected"]=True
                phase="held_"+role+"_open"
                self.handle=Open(self.tree,targets[role])
                access=FilePipePrinterAccessMask.GENERIC_READ
                share=ShareAccess.FILE_SHARE_READ|ShareAccess.FILE_SHARE_WRITE
                if OPEN_RW:
                    access|=FilePipePrinterAccessMask.GENERIC_WRITE
                self.handle.create(ImpersonationLevel.Impersonation,access,
                    FileAttributes.FILE_ATTRIBUTE_NORMAL,share,
                    CreateDisposition.FILE_OPEN,CreateOptions.FILE_NON_DIRECTORY_FILE)
                self.file_id=self.handle.file_id
                assert len(self.file_id)==16
                obs["file_id_valid"]=True
                phase="held_"+role+"_read"
                self.read()
                obs["exact_read"]=True
            def read(self):
                assert self.handle.file_id==self.file_id
                data=self.handle.read(0,len(marker))
                assert data==marker
            def lock(self,offset,unlock=False):
                # Exact SMB2 LOCK on original FileId; use fail-immediately for
                # acquisition. Range beyond the fixture payload avoids conflating
                # lock conflict with the already-qualified payload read oracle.
                assert self.handle.file_id==self.file_id
                assert offset in (4096,8192,20480,24576)
                element=SMB2LockElement()
                element["offset"]=offset
                element["length"]=1
                element["flags"]=0x00000004 if unlock else 0x00000012
                msg=SMB2LockRequest()
                msg["file_id"]=self.file_id
                msg["locks"]=[element]
                request=self.conn.send(msg,sid=self.session.session_id,tid=self.tree.tree_connect_id)
                response=self.conn.receive(request,timeout=8)
                parsed=SMB2LockResponse()
                parsed.unpack(response["data"].get_value())
                assert parsed["structure_size"].get_value()==4, "invalid lock response structure"
            def conflict(self,offset):
                try:
                    self.lock(offset)
                except SMBResponseException as exc:
                    code=int(exc.status)
                    rec.setdefault("lock_conflict_observations",[]).append({"phase":phase,"status":f"0x{code:08x}"})
                    assert code in (0xc0000054,0xc0000055),"unexpected lock denial"
                    return f"0x{code:08x}"
                rec.setdefault("lock_conflict_observations",[]).append({"phase":phase,"status":"UNEXPECTED_SUCCESS"})
                self.lock(offset,unlock=True)
                raise AssertionError("conflicting exclusive lock unexpectedly granted")
            def retire(self):
                if not self.closed:
                    self.conn.disconnect(False)
                    self.closed=True

        phase = "native_server_start"
        slog = (w/"server.log").open("w")
        logs.append(slog)
        server = sp.Popen(["smbd","-F","--no-process-group","-s",str(cfg)], stdout=slog, stderr=slog, start_new_session=True)
        # Separate socket admission, encrypted authentication and positive data read.
        # Never lower AppArmor, change a system security profile or retain raw logs.
        def listener():
            if server.poll() is not None:
                raise RuntimeError("server exited before listener")
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(.3)
                return sock.connect_ex(("127.0.0.1",1445)) == 0
        rec["startup"] = {"listener": False, "positive_read": False, "attempts": 0}
        phase = "native_listener"
        await_true(listener, 12)
        rec["startup"]["listener"] = True
        phase = "native_encrypted_auth_and_read"
        def ready():
            q = fresh("a", f"get marker {w/'startup-read'}")
            diag = rec["startup"]
            diag["attempts"] += 1
            diag["last_client_exit"] = q.returncode
            transcript = (q.stdout+q.stderr).lower()
            diag["last_denial_stage"] = next((name for name,token in (("session_setup","session setup failed"),("tree_connect","tree connect failed"),("file_open","opening remote file")) if token in transcript), "unclassified")
            diag["last_nt_status"] = sorted(set(re.findall(r"NT_STATUS_[A-Z0-9_]+", q.stdout+q.stderr)))[:12]
            diag["positive_read"] = q.returncode == 0 and valid_file(w/"startup-read")
            return diag["positive_read"]
        if PROFILE == "masked-control":
            # Single-variable negative control: the correct synthetic user is
            # denied by filesystem traversal, not by changed credential policy.
            assert not ready()
            assert rec["startup"]["last_client_exit"] != 0
            assert "NT_STATUS_ACCESS_DENIED" in rec["startup"]["last_nt_status"]
            rec["checks"]["masked_directory_read_denied"] = True
            rec["checks"]["synthetic_bytes_preserved"] = hashlib.sha256((w/"data"/"marker").read_bytes()).hexdigest() == digest
            assert rec["checks"]["synthetic_bytes_preserved"]
            rec["result"] = "PASS"
            return True
        await_true(ready, 20)
        rec["startup"]["sibling_positive_read"] = fresh("b", f"get marker {w/'startup-sibling'}").returncode == 0 and valid_file(w/"startup-sibling")
        assert rec["startup"]["sibling_positive_read"]
        phase="factorial_open_admission"
        expected_admission=(not OPEN_RW) or (SHARE_RW and FILE_RW)
        rec["expected_open_admission"]=expected_admission
        try:
            pa,pb=Held("a"),Held("b")
        except SMBResponseException as exc:
            code=int(exc.status)
            rec["open_admission"]={"accepted":False,"status":f"0x{code:08x}"}
            # Access rejection is an observed admission result, not a passed
            # lock test. Require precise status and the open phase.
            assert phase in ("held_a_open","held_b_open") and code==0xc0000022
            assert hashlib.sha256((w/"data"/"marker").read_bytes()).hexdigest()==digest
            rec["checks"]["synthetic_bytes_preserved"]=True
            rec["result"]="PASS"
            return True
        rec["open_admission"]={"accepted":True}
        phase="baseline_both_exact_ids_read_after_both_open"
        pa.read();pb.read()
        rec["checks"]["both_original_handles_read_after_both_open"]=True
        phase="baseline_independent_census"
        before=await_true(lambda:(lambda c:c if all(c[r]["trees"]==1 and c[r]["sessions"]==1 and c[r]["handles"]==1 for r in ("a","b")) else None)(census()))
        rec["checks"]["baseline"]=count(before)
        label=RANGE_PROFILE
        offset,other=(4096,8192) if label=="within-eof" else (20480,24576)
        phase="lock_controls_"+label
        pa.lock(offset);pa.lock(offset,unlock=True)
        pb.lock(offset);pb.lock(offset,unlock=True)
        phase="a_exclusive_acquisition"
        pa.lock(offset)
        obs={"range":label,"individual_positive":True,"first_exclusive_ack":True}
        rec["ranges"]=[obs]
        def release(client,at):
            try:
                client.lock(at,unlock=True)
            except SMBResponseException as exc:
                code=int(exc.status)
                assert code==0xc000007e,"unexpected unlock failure"
                return f"0x{code:08x}"
            return "ACK"
        if SEQUENCE=="read-only-probe":
            phase="read_during_a_lock"
            try:
                data=pb.handle.read(offset,1)
                assert data==payload[offset:offset+1]
                obs["sibling_read_during_lock"]="READABLE"
            except SMBResponseException as exc:
                code=int(exc.status)
                assert code in (0xc0000054,0xc0000055)
                obs["sibling_read_during_lock"]=f"0x{code:08x}"
        phase="lock_conflict_"+label
        try:
            pb.lock(offset)
        except SMBResponseException as exc:
            code=int(exc.status)
            assert code in (0xc0000054,0xc0000055),"unexpected lock denial"
            obs["overlapping_lock"]=f"0x{code:08x}"
            obs["exclusion_enforced"]=True
        else:
            obs["overlapping_lock"]="GRANTED"
            obs["exclusion_enforced"]=False
            phase="b_release_overlapping_grant"
            obs["b_overlapping_release"]=release(pb,offset)
        if SEQUENCE=="nonoverlap-only":
            phase="b_nonoverlap_acquire"
            pb.lock(other)
            obs["nonoverlap_positive"]=True
            phase="b_nonoverlap_release"
            obs["nonoverlap_release"]=release(pb,other)
        phase="a_original_range_release"
        obs["a_original_release"]=release(pa,offset)
        # Preserve unexpected RANGE_NOT_LOCKED; never retry the uncertain unlock.
        # Probe fresh B reacquisition on the original B handle, with explicit result.
        phase="b_post_release_reacquisition"
        try:
            pb.lock(offset)
        except SMBResponseException as exc:
            code=int(exc.status)
            assert code in (0xc0000054,0xc0000055)
            obs["post_release_reacquisition"]=f"0x{code:08x}"
        else:
            obs["post_release_reacquisition"]="ACK"
            phase="b_post_release_unlock"
            obs["post_release_unlock"]=release(pb,offset)
        phase="same_original_handle_and_bytes"
        pa.read();pb.read()
        current=census()
        assert all(current[r]["identity"]==before[r]["identity"] and current[r]["handle_identity"]==before[r]["handle_identity"] for r in ("a","b"))
        obs["same_handles_preserved"]=True

        # Do not retry the ambiguous unlock. Require reproduction of both the
        # misleading status and the independently observed continuing conflict.
        phase="uncertain_release_admission"
        assert obs.get("sibling_read_during_lock")=="0xc0000054"
        assert obs["a_original_release"]=="0xc000007e"
        assert obs["post_release_reacquisition"]=="0xc0000055"
        rec["checks"]["uncertain_release_reproduced"]=True
        def try_reacquire():
            try:
                pb.lock(offset)
            except SMBResponseException as exc:
                code=int(exc.status)
                assert code in (0xc0000054,0xc0000055)
                return f"0x{code:08x}"
            else:
                pb.lock(offset,unlock=True)
                return "ACQUIRED_AND_RELEASED"
        if ARM in ("disable-only","disable-and-fence"):
            phase="disable_account"
            run("smbpasswd","-c",str(cfg),"-d",a)
            flags=run("pdbedit","-s",str(cfg),"-L","-v","-u",a).stdout
            assert re.search(r"Account Flags:\s*\[[^]]*D",flags)
            denied=fresh("a","ls")
            assert denied.returncode!=0 and re.search(r"NT_STATUS_(ACCOUNT_DISABLED|LOGON_FAILURE|ACCESS_DENIED)",denied.stdout+denied.stderr)
            rec["checks"]["fresh_disabled_principal_denied"]=True
            assert pa.handle.file_id==pa.file_id
            pa.read();pb.read()
            rec["checks"]["original_handles_still_read_after_disable"]=True
        if ARM=="disable-only":
            phase="disable_only_control"
            after=census()
            assert all(after[r]["identity"]==before[r]["identity"] and after[r]["handle_identity"]==before[r]["handle_identity"] for r in ("a","b"))
            rec["checks"]["disable_only_reacquire"]=try_reacquire()
            rec["classification"]="CONFLICT_PERSISTS_WITHOUT_FENCE" if rec["checks"]["disable_only_reacquire"]=="0xc0000055" else "OTHER_CONTROL_OUTCOME"
        else:
            if ARM=="disable-and-fence":
                phase="selective_tree_fence"
                old=cfg.read_text()
                new=old.replace(f"valid users = {a} {b}",f"valid users = {b}")
                assert new!=old
                temp=w/"smb.next.conf";temp.write_text(new)
                run("testparm","-s",str(temp))
                os.replace(temp,cfg)
                run("smbcontrol","-s",str(cfg),"smbd","reload-config")
                run("smbcontrol","-s",str(cfg),"smbd","close-denied-share","fixture")
                fenced=await_true(lambda:(lambda c:c if c["a"]["trees"]==0 and c["a"]["handles"]==0 else None)(census()))
                rec["checks"]["revoked_tree_and_fd_absent"]=True
                phase="old_id_denial"
                try:
                    pa.read()
                except SMBResponseException as exc:
                    code=int(exc.status)
                    assert code in {0xc00000c9,0xc0000128,0xc0000203,0xc0000022,0xc0000008,0xc000035c}
                    rec["checks"]["old_file_id_denied"]=f"0x{code:08x}"
                else:raise AssertionError("revoked old ID still readable")
            else:
                phase="owner_explicit_file_close"
                pa.handle.close()
                fenced=await_true(lambda:(lambda c:c if c["a"]["handles"]==0 else None)(census()))
                rec["checks"]["owner_file_fd_absent"]=True
                assert fenced["a"]["identity"]==before["a"]["identity"]
                rec["checks"]["owner_tree_retained"]=True
            phase="sibling_reacquire_after_retirement"
            assert fenced["b"]["identity"]==before["b"]["identity"] and fenced["b"]["handle_identity"]==before["b"]["handle_identity"]
            pb.read()
            rec["checks"]["sibling_reacquire_after_retirement"]=try_reacquire()
            rec["classification"]="RELEASE_VERIFIED" if rec["checks"]["sibling_reacquire_after_retirement"]=="ACQUIRED_AND_RELEASED" else "CONFLICT_REMAINS_AFTER_RETIREMENT"
            final=census()
            assert final["b"]["identity"]==before["b"]["identity"] and final["b"]["handle_identity"]==before["b"]["handle_identity"]
            rec["checks"]["same_sibling_handle_preserved"]=True

        phase = "retire_clients_and_verify_bytes"
        for c in held_clients:
            c.retire()
        gone = await_true(lambda: (lambda c: c if all(c[r]["trees"] == 0 and c[r]["sessions"] == 0 and c[r]["handles"]==0 for r in ("a","b")) else None)(census()))
        rec["checks"]["after_client_retirement"] = count(gone)
        assert all(hashlib.sha256((w/"data"/n).read_bytes()).hexdigest()==digest for n in set(targets.values()))
        rec["checks"]["synthetic_bytes_preserved"] = True
        rec["result"] = "PASS"
    except Exception as e:
        rec["failure"] = {"phase": phase, "category": type(e).__name__}
        if isinstance(e,SMBResponseException): rec["failure"]["nt_status"]=f"0x{int(e.status):08x}"
        if isinstance(e,AssertionError) and str(e) in {"file identity mismatch","fixture inode at unexpected path","unexpected open identity on fixture","session/tree identity mismatch","no independently full encryption","orphan or mismatched held open","bounded observation not established","duplicate observation key","user filter escaped scope","text and scoped open observations disagree","aggregate observation inconsistent","open on wrong role target","unknown textual lock row","unexpected textual lock UID","text lock path mismatch","unexpected server process","server PID reuse","FD observation changed","server identity changed during FD census","ambiguous fixture session census","initial server process binding absent","initial server process absent","server process binding changed","live session on absent process","native positive contradicts kernel census","text positive contradicts kernel census","clients share one server process; unqualified","foreign server session","server executable observation absent","unexpected executable identity","unexpected lock denial","conflicting exclusive lock unexpectedly granted","invalid lock response structure","unexpected unlock failure"}: rec["failure"]["reason"]=str(e)
        if server is not None:
            diag = rec.setdefault("startup", {})
            diag["server_exit_before_cleanup"] = server.poll()
            try:
                diag["server_lsm"] = (Path(f"/proc/{server.pid}/attr/current").read_text().strip().split(" ")[0] in ("smbd", "/usr/sbin/smbd"))
            except OSError:
                diag["server_lsm"] = None
            # Only fixed error categories; no account names, paths, secrets or raw transcripts.
            raw = ""
            for logfile in (w/"server.log", w/"smb.log"):
                if logfile.is_file():
                    with logfile.open("rb") as f:
                        f.seek(max(0,logfile.stat().st_size-65536))
                        raw += f.read(65536).decode("utf-8","replace")
            raw=raw.lower()
            diag["server_log_categories"] = [k for k,terms in {
                "PERMISSION": ("permission denied","access denied"),
                "BIND": ("bind failed","address already in use","failed to bind"),
                "INTERFACE": ("no network interfaces","no interfaces"),
                "CONFIG": ("error loading","unknown parameter","invalid configuration"),
                "PASSDB": ("passdb","pdb backend"),
                "RPC": ("dcerpc","ncalrpc"),
                "NT_STATUS": ("nt_status_",),
            }.items() if any(t in raw for t in terms)]
            k=run("dmesg","--time-format","iso",check=False)
            diag["kernel_audit_readable"]=k.returncode==0
            diag["apparmor_fixture_denial_count"]=sum('apparmor="DENIED"' in line and str(w) in line and 'smbd' in line for line in k.stdout.splitlines()) if k.returncode==0 else None
    finally:
        clean = True
        for c in held_clients:
            try: c.retire()
            except Exception: clean=False
        for p in clients:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except sp.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
                    clean = False
        if server is not None:
            clean = retire_server(server) and clean
        for log in logs:
            log.close()
        for u in users:
            if run("userdel",u,check=False).returncode:
                clean = False
            if run("getent","group",u,check=False).returncode == 0:
                clean = run("groupdel",u,check=False).returncode == 0 and clean
            clean = (run("getent","passwd",u,check=False).returncode == 2 and
                     run("getent","group",u,check=False).returncode == 2 and clean)
        if shared_group:
            clean=run("groupdel",shared_group,check=False).returncode==0 and clean
            clean=run("getent","group",shared_group,check=False).returncode==2 and clean
        shutil.rmtree(w)
        rec["cleanup"] = clean and not w.exists()
        if not rec["cleanup"]:
            rec["result"] = "FAIL"
    return rec["result"] == "PASS"

try:
    run("ip","link","set","lo","up")
    links = json.loads(run("ip","-j","link","show").stdout)
    assert [x["ifname"] for x in links] == ["lo"]
    receipt["isolated_loopback_only"] = True
    receipt["samba_version"] = run("smbd","--version").stdout.strip()
    receipt["client_library"] = version("smbprotocol")
    assert receipt["client_library"]=="1.17.0"
    receipt["kernel"] = run("uname","-r").stdout.strip()
    # Independent fresh passdb, user accounts, sessions and marker bytes on each repeat.
    for i in range(1,3): trial(i)
    receipt["result"] = "OBSERVED" if len(receipt["repetitions"]) == 2 and all(r["result"] == "PASS" and r["cleanup"] for r in receipt["repetitions"]) else "UNQUALIFIED"
finally:
    OUT.write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n")
    OUT.chmod(0o644)
    print(json.dumps(receipt,sort_keys=True))
sys.exit(0 if receipt.get("result") == "OBSERVED" else 1)

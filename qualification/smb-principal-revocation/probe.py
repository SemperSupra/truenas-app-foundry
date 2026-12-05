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
from smbprotocol.exceptions import SMBResponseException, SMBConnectionClosed

os.umask(0o077)
os.environ["LC_ALL"] = "C.UTF-8"
ARM = sys.argv[1]
OUT = Path(sys.argv[2])
assert ARM in ("cooperative-session-retirement", "cooperative-transport-retirement")
assert os.geteuid() == 0
PROFILE = os.environ.get("FIXTURE_SHARE_MODE", "corrected")
assert PROFILE == "corrected"
FILE_PROFILE=os.environ["FIXTURE_FILE_PROFILE"]
assert FILE_PROFILE=="distinct-file"
OUT.parent.mkdir(parents=True, exist_ok=True)
receipt = {"schema": 7, "share_mode": PROFILE, "file_profile":FILE_PROFILE, "arm": ARM, "repetitions": [], "source": os.environ.get("FIXTURE_SOURCE_SHA", "unknown"), "scope": "synthetic shared-transport cooperative session retirement versus explicit transport retirement; no noncooperative administrative revocation or stale wire replay"}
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
    clients = []
    held_clients = []
    shared_conn = None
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
        (w/"data"/"marker").write_bytes(marker)
        (w/"data"/"marker").chmod(0o644)
        digest = hashlib.sha256(marker).hexdigest()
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
smb2 leases = no
map to guest = Never
load printers = no
disable spoolss = yes
usershare max shares = 0
[fixture]
path = {w}/data
valid users = {a} {b}
read only = yes
durable handles = no
oplocks = no
""")
        run("testparm", "-s", str(cfg))
        for parameter,expected in (("read only","yes"),("durable handles","no"),("oplocks","no")):
            assert run("testparm","-s","--section-name=fixture","--parameter-name="+parameter,str(cfg)).stdout.strip().lower()==expected
        assert run("testparm","-s","--parameter-name=smb2 leases",str(cfg)).stdout.strip().lower()=="no"
        rec["checks"]["effective_ro_no_cache_no_durable"]=True
        for role, name in zip(("a", "b"), names):
            assert run("getent", "passwd", name, check=False).returncode == 2
            assert run("getent", "group", name, check=False).returncode == 2
            run("useradd", "-U", "-M", "-s", "/usr/sbin/nologin", name)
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
            assert process_pins["a"]==process_pins["b"],"shared worker identity not established"
            return out
        def count(c):
            return {r: {"sessions": c[r]["sessions"], "trees": c[r]["trees"], "handles":c[r]["handles"]} for r in ("a","b")}
        def valid_file(path):
            return path.is_file() and path.read_bytes() == marker
        class Held:
            def __init__(self,role):
                nonlocal phase,shared_conn
                phase="held_"+role+"_connect"
                rec.setdefault("held_client",{})[role]={}
                obs=rec["held_client"][role]
                auth=dict(line.split(" = ",1) for line in (w/(role+".auth")).read_text().splitlines())
                if shared_conn is None:
                    shared_conn=Connection(uuid.uuid4(),"127.0.0.1",port=1445)
                    shared_conn.connect(timeout=8)
                self.conn=shared_conn
                held_clients.append(self)
                self.closed=False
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
                self.handle.create(ImpersonationLevel.Impersonation,FilePipePrinterAccessMask.GENERIC_READ,
                    FileAttributes.FILE_ATTRIBUTE_NORMAL,ShareAccess.FILE_SHARE_READ,
                    CreateDisposition.FILE_OPEN,CreateOptions.FILE_NON_DIRECTORY_FILE)
                self.file_id=self.handle.file_id
                assert len(self.file_id)==16 and self.handle.oplock_level==0
                obs["file_id_valid"]=True
                phase="held_"+role+"_read"
                self.read()
                obs["exact_read"]=True
            def read(self):
                assert self.handle.file_id==self.file_id
                data=self.handle.read(0,len(marker))
                assert data==marker
            def retire(self):
                if not self.closed:
                    self.session.disconnect(close=False,timeout=8)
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
        phase = "baseline_two_live_trees"
        pa, pb = Held("a"), Held("b")
        assert pa.conn is pb.conn and pa.session.session_id!=pb.session.session_id
        rec["checks"]["one_transport_two_distinct_authenticated_sessions"]=True
        phase="baseline_both_exact_ids_read_after_both_open"
        pa.read();pb.read()
        rec["checks"]["both_original_handles_read_after_both_open"]=True
        phase="baseline_independent_census"
        before = await_true(lambda: (lambda c: c if all(c[r]["trees"] == 1 and c[r]["sessions"] == 1 and c[r]["handles"]==1 for r in ("a","b")) else None)(census()))
        rec["checks"]["baseline"] = count(before)
        assert process_pins["a"]==process_pins["b"] and before["a"]["identity"]!=before["b"]["identity"]
        rec["checks"]["shared_worker_distinct_inodes_independent_census"]=True
        phase = "disable_account"
        run("smbpasswd", "-c", str(cfg), "-d", a)
        flags = run("pdbedit", "-s", str(cfg), "-L", "-v", "-u", a).stdout
        assert re.search(r"Account Flags:\s*\[[^]]*D", flags)
        denied = fresh("a", "ls")
        assert denied.returncode != 0 and re.search(r"NT_STATUS_(ACCOUNT_DISABLED|LOGON_FAILURE|ACCESS_DENIED)", denied.stdout+denied.stderr)
        rec["checks"]["fresh_disabled_principal_denied"] = True
        # The decisive negative control: a login disable need not retire an existing tree.
        phase = "existing_tree_after_account_disable"
        pa.read(); pb.read()
        after_disable = census()
        assert all(after_disable[r]["identity"] == before[r]["identity"] and after_disable[r]["handle_identity"] == before[r]["handle_identity"] for r in ("a","b"))
        rec["checks"]["old_handle_still_reads_after_disable"] = True
        rec["checks"]["after_disable"] = count(after_disable)

        phase="withdraw_share_and_close_old_tree"
        original_cfg=cfg.read_text()
        withdrawn=original_cfg.replace(f"valid users = {a} {b}",f"valid users = {b}")
        assert withdrawn!=original_cfg
        def apply_cfg(content):
            candidate=w/"next.conf"
            assert not candidate.exists()
            candidate.write_text(content)
            run("testparm","-s",str(candidate))
            os.replace(candidate,cfg)
            run("smbcontrol","-s",str(cfg),"smbd","reload-config")
        apply_cfg(withdrawn)
        run("smbcontrol","-s",str(cfg),"smbd","close-denied-share","fixture")
        def sibling_bound(c):
            return c["b"]["identity"]==before["b"]["identity"] and c["b"]["handle_identity"]==before["b"]["handle_identity"]
        after=await_true(lambda:(lambda c:c if c["a"]["trees"]==c["a"]["handles"]==0 and sibling_bound(c) else None)(census()))
        rec["checks"]["after_tree_fence"]=count(after)
        phase="old_file_id_refusal"
        try:
            pa.read()
        except SMBResponseException as exc:
            code=int(exc.status)
            assert code in {0xc00000c9,0xc0000128,0xc0000203,0xc0000022,0xc0000008,0xc000035c}
            rec["checks"]["old_file_id_denied"]=f"0x{code:08x}"
        else:
            raise AssertionError("revoked old file still reads")
        pb.read()
        assert sibling_bound(census())
        original_session=pa.session.session_id
        def old_session_probe():
            # Never reconnect or authenticate again on the original connection.
            assert pa.session.session_id==original_session
            t=TreeConnect(pa.session,r"\\127.0.0.1\fixture")
            try:
                t.connect()
            except SMBResponseException as exc:
                code=int(exc.status)
                assert code in {0xc0000022,0xc00000cc,0xc0000203,0xc000035c,0xc00000c9}
                return {"accepted":False,"status":f"0x{code:08x}"}
            except SMBConnectionClosed:
                return {"accepted":False,"transport_closed":True}
            # Same pre-rotation session, newly opened tree and file, not stale FileId.
            h=Open(t,targets["a"])
            try:
                h.create(ImpersonationLevel.Impersonation,FilePipePrinterAccessMask.GENERIC_READ,
                    FileAttributes.FILE_ATTRIBUTE_NORMAL,ShareAccess.FILE_SHARE_READ,
                    CreateDisposition.FILE_OPEN,CreateOptions.FILE_NON_DIRECTORY_FILE)
                assert h.read(0,len(marker))==marker
                assert pa.session.session_id==original_session
                return {"accepted":True,"exact_bytes":True,"original_session":True}
            finally:
                h.close()
                t.disconnect()
        phase="old_session_with_share_withdrawn"
        withdrawn_probe=old_session_probe()
        rec["checks"]["withdrawn_old_session"]=withdrawn_probe
        assert not withdrawn_probe["accepted"],"withdrawn session unexpectedly admitted"
        pb.read()
        phase="rotate_synthetic_credential"
        old_auth=w/"old.auth"
        shutil.copyfile(w/"a.auth",old_auth)
        assert stat.S_IMODE(old_auth.stat().st_mode)==0o600
        pw=secrets.token_hex(24)
        run("smbpasswd","-s","-c",str(cfg),a,data=pw+"\n"+pw+"\n")
        (w/"a.auth").write_text(f"username = {a}\npassword = {pw}\n")
        del pw
        run("smbpasswd","-c",str(cfg),"-e",a)
        def old_fresh():
            return fresh("old","ls")
        def login_denied(p):
            return p.returncode!=0 and bool(re.search(r"NT_STATUS_(LOGON_FAILURE|WRONG_PASSWORD|ACCOUNT_DISABLED|ACCESS_DENIED)",p.stdout+p.stderr))
        assert login_denied(old_fresh()),"old password unexpectedly admitted"
        denied_new=fresh("a","ls")
        assert denied_new.returncode!=0 and "tree connect failed" in (denied_new.stdout+denied_new.stderr).lower() and "NT_STATUS_ACCESS_DENIED" in denied_new.stdout+denied_new.stderr
        rec["checks"]["rotated_password_old_denied_new_share_withdrawn"]=True
        current=census()
        assert sibling_bound(current) and current["a"]["trees"]==current["a"]["handles"]==0
        phase="shared_worker_scope_admission"
        assert current["a"]["sessions"]==current["b"]["sessions"]==1
        assert process_pins["a"]==process_pins["b"]
        # Never signal the shared worker. The original sibling still has a
        # valid session and file on the same transport and server process.
        rec["checks"]["worker_retirement_refused_shared_scope"]=True
        pb.read()
        if ARM=="cooperative-session-retirement":
            phase="cooperative_library_session_logoff"
            # The normal library API retires its own session state as well as
            # the server session. Do not retain retired cryptographic context
            # for a new request on the transport carrying the sibling.
            pa.retire()
            assert original_session not in shared_conn.session_table
            assert pb.session.session_id in shared_conn.session_table
            closed=await_true(lambda:(lambda c:c if c["a"]["sessions"]==c["a"]["trees"]==c["a"]["handles"]==0 and sibling_bound(c) else None)(census()))
            rec["checks"]["client_session_context_removed"]=True
            rec["checks"]["original_session_retired_shared_worker_preserved"]=True
            rec["checks"]["after_session_retirement"]=count(closed)
            pb.read()
        else:
            phase="explicit_cooperative_transport_retirement"
            # This intentionally retires BOTH sessions; not a selective
            # treatment, and never an automatically chosen shared-worker kill.
            shared_conn.disconnect(False)
            pa.closed=pb.closed=True
            assert not shared_conn.transport.connected
            closed=await_true(lambda:(lambda c:c if all(c[r]["sessions"]==c[r]["trees"]==c[r]["handles"]==0 for r in ("a","b")) else None)(census()))
            rec["checks"]["explicit_transport_and_both_sessions_retired"]=True
            rec["checks"]["after_transport_retirement"]=count(closed)
            rec["checks"]["sibling_interruption_intentional"]=True
        phase="explicit_regrant_after_observed_retirement"
        # This is cooperative retirement, not proof of hostile-client closure.
        apply_cfg(original_cfg)
        assert login_denied(old_fresh())
        assert fresh("a",f"get marker {w/'fresh-generation'}").returncode==0
        assert valid_file(w/"fresh-generation")
        rec["checks"]["old_credential_denied_new_credential_exact_read"]=True
        if ARM=="cooperative-session-retirement":
            pb.read()
            final=await_true(lambda:(lambda c:c if c["a"]["sessions"]==c["a"]["trees"]==c["a"]["handles"]==0 and sibling_bound(c) else None)(census()))
            rec["checks"]["same_sibling_tree_and_fd_preserved"]=True
            rec["classification"]="COOPERATIVE_SESSION_RETIREMENT_OBSERVED"
        else:
            assert fresh("b",f"get sibling {w/'fresh-sibling'}").returncode==0
            assert valid_file(w/"fresh-sibling")
            final=await_true(lambda:(lambda c:c if all(c[r]["sessions"]==c[r]["trees"]==c[r]["handles"]==0 for r in ("a","b")) else None)(census()))
            rec["checks"]["fresh_sibling_read_after_intentional_interruption"]=True
            rec["classification"]="COOPERATIVE_TRANSPORT_RETIREMENT_OBSERVED"
        rec["checks"]["after_fresh_generation"]=count(final)
        rec["checks"]["no_stale_session_replay"]=True

        phase = "retire_clients_and_verify_bytes"
        for c in held_clients:
            c.retire()
        if shared_conn.transport.connected:
            shared_conn.disconnect(False)
        gone = await_true(lambda: (lambda c: c if all(c[r]["trees"] == 0 and c[r]["sessions"] == 0 and c[r]["handles"]==0 for r in ("a","b")) else None)(census()))
        rec["checks"]["after_client_retirement"] = count(gone)
        assert all(hashlib.sha256((w/"data"/n).read_bytes()).hexdigest()==digest for n in set(targets.values()))
        rec["checks"]["synthetic_bytes_preserved"] = True
        rec["result"] = "PASS"
    except Exception as e:
        rec["failure"] = {"phase": phase, "category": type(e).__name__}
        if isinstance(e,SMBResponseException): rec["failure"]["nt_status"]=f"0x{int(e.status):08x}"
        if isinstance(e,AssertionError) and str(e) in {"file identity mismatch","fixture inode at unexpected path","unexpected open identity on fixture","session/tree identity mismatch","no independently full encryption","orphan or mismatched held open","bounded observation not established","duplicate observation key","user filter escaped scope","text and scoped open observations disagree","aggregate observation inconsistent","open on wrong role target","unknown textual lock row","unexpected textual lock UID","text lock path mismatch","unexpected server process","server PID reuse","FD observation changed","server identity changed during FD census","ambiguous fixture session census","initial server process binding absent","initial server process absent","server process binding changed","live session on absent process","native positive contradicts kernel census","text positive contradicts kernel census","clients share one server process; unqualified","foreign server session","server executable observation absent","unexpected executable identity"}: rec["failure"]["reason"]=str(e)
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
        if shared_conn is not None:
            try: shared_conn.disconnect(False)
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
    receipt["result"] = "OBSERVED" if len(receipt["repetitions"]) == 2 and all(r["result"] == "PASS" and r["cleanup"] for r in receipt["repetitions"]) else "FAIL"
finally:
    OUT.write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n")
    OUT.chmod(0o644)
    print(json.dumps(receipt,sort_keys=True))
sys.exit(0 if receipt.get("result") == "OBSERVED" else 1)

import errno,fcntl,hashlib,json,os,pathlib,socket,socketserver,subprocess,sys,threading,time
from telemetry import snap,emit
action,role,mode,nic,dev,work=sys.argv[1:7]
w=pathlib.Path(work);root=w/"data"
def say(x):print("FDY_MULTI PASS "+x,flush=True)
def request(msg,timeout=5):
    with socket.create_connection(("192.0.2.1",8081),timeout=timeout) as c:
        c.sendall((msg+"\n").encode());c.shutdown(socket.SHUT_WR)
        return c.recv(32).decode().strip()
def mark(key):assert request("MARK "+key)=="OK"
def wait(key,limit=120):
    for _ in range(limit):
        try:
            if request("HAS "+key)=="YES":return
        except OSError:pass
        time.sleep(1)
    raise RuntimeError("barrier expired")
def ping():
    for _ in range(240):
        try:
            if request("PING")=="OK":return
        except OSError:pass
        time.sleep(1)
    raise RuntimeError("server unavailable")
lock_only=os.environ.get("FDY_LOCK_ONLY")=="1"
scenarios=() if lock_only else ("single-1","parallel-1","parallel-2","parallel-4")
lock_stages={"lock-held":1,"lock-conflict":1,"lock-released":0,"lock-acquired":1,"lock-final-released":0}
def lock_census(data):
    # Missing/malformed sections are unknown, never zero. Count exact lock
    # records (not files) for the owned synthetic fixture only.
    locks=data["byte_range_locks"]
    if not isinstance(locks,dict):raise ValueError("invalid locks section")
    wanted=(root/"shared/lock.bin").resolve()
    count=0; matching=0
    for entry in locks.values():
        if not isinstance(entry,dict):raise ValueError("invalid lock entry")
        path=(pathlib.Path(entry["share_path"])/entry["file_name"]).resolve()
        records=entry["locks"]
        if not isinstance(records,list):raise ValueError("invalid lock records")
        if path!=wanted:continue
        for record in records:
            if not isinstance(record,dict):raise ValueError("invalid lock record")
            count+=1
            if record["type"]=="W" and int(record["start"])==0 and int(record["size"])==1:matching+=1
    return count,matching
def server():
    guard=threading.Lock();seen={};completed=set();end=threading.Event()
    members={s:("a",) if s=="single-1" else ("a","b") for s in scenarios}
    allowed={"attached","retired"}|set(lock_stages)|{f"{p}-{s}" for p in ("ready","started","done") for s in scenarios}
    def record(who,key):
        if key not in allowed or (who,key) in seen:raise ValueError("invalid mark")
        seen[(who,key)]=time.monotonic_ns()
        if mode=="smb" and key in lock_stages:
            # Independent server census. No filenames, principals or raw status are emitted.
            try:
                p=subprocess.run(["smbstatus","--json","--byterange","--configfile="+str(w/"smb.conf")],capture_output=True,timeout=4,check=True)
                count,matching=lock_census(json.loads(p.stdout))
                emit("EVENT",{"kind":"server-lock-census","stage":key,"role":who,"status_rc":p.returncode,"count":count,"matching_range":matching})
            except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
                emit("EVENT",{"kind":"server-lock-census","stage":key,"role":who,"count":None,"matching_range":None})
        for s in scenarios:
            people=members[s]
            if key=="ready-"+s and all((p,key) in seen for p in people):snap("server",mode,nic,dev.split(","),work,s,"before")
            if key=="done-"+s and all((p,key) in seen for p in people):
                start=[seen[(p,"started-"+s)] for p in people];stop=[seen[(p,"done-"+s)] for p in people]
                assert max(start)<min(stop)
                snap("server",mode,nic,dev.split(","),work,s,"after");completed.add(s)
                if len(people)==2:say("client-overlap-"+s.rsplit("-",1)[1])
                emit("EVENT",{"scenario":s,"overlap_ns":min(stop)-max(start),"clients":len(people)})
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(8)
            who={"192.0.2.2":"a","192.0.2.3":"b"}.get(self.client_address[0])
            if not who:return
            msg=self.rfile.readline(100).decode().strip()
            with guard:
                if msg=="PING":reply="OK"
                elif msg.startswith("MARK "):record(who,msg[5:]);reply="OK"
                elif msg.startswith("HAS "):
                    k=msg[4:];p,k=k.split(":",1)
                    if p not in ("a","b"):raise ValueError("invalid peer")
                    reply="YES" if (p,k) in seen else "NO"
                else:raise ValueError("invalid request")
                self.wfile.write((reply+"\n").encode());self.wfile.flush()
                if all((p,"retired") in seen for p in ("a","b")):end.set()
    class S(socketserver.ThreadingTCPServer):allow_reuse_address=True;daemon_threads=True
    with S(("192.0.2.1",8081),Handler) as s:
        th=threading.Thread(target=s.serve_forever,daemon=True);th.start()
        print("FDY_MULTI READY server-control",flush=True)
        assert end.wait(650)
        s.shutdown();th.join()
    assert completed==set(scenarios)
    if mode!="iscsi":assert all((p,k) in seen for p,k in (("a","lock-held"),("b","lock-conflict"),("a","lock-released"),("b","lock-acquired"),("b","lock-final-released")))
def lock():
    p=root/"shared/lock.bin"
    stage="preflight"
    def note(name,**kwargs):
        emit("EVENT",{"kind":"lock-observation","role":role,"stage":name,**kwargs})
    try:
        # Keep the identities, permissions and locking semantics unchanged.
        note(stage,euid=os.geteuid(),egid=os.getegid())
        stage="stat"
        st=p.stat()
        note(stage,mode=st.st_mode&0o7777,uid=st.st_uid,gid=st.st_gid)
        if role=="a":
            stage="open"
            with p.open("r+b") as f:
                note(stage)
                stage="acquire"
                fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB,1)
                note(stage)
                stage="mark-held";mark("lock-held")
                stage="await-conflict";wait("b:lock-conflict")
                stage="unlock";fcntl.lockf(f,fcntl.LOCK_UN,1)
                note(stage)
                stage="mark-released";mark("lock-released")
                stage="await-acquired";wait("b:lock-acquired")
        else:
            stage="await-held";wait("a:lock-held")
            stage="open"
            with p.open("r+b") as f:
                note(stage)
                stage="conflict"
                try:fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB,1)
                except OSError as e:
                    note(stage,errno=e.errno)
                    if e.errno not in (errno.EACCES,errno.EAGAIN):raise
                else:
                    fcntl.lockf(f,fcntl.LOCK_UN,1)
                    raise RuntimeError("conflicting byte lock incorrectly granted")
                stage="mark-conflict";mark("lock-conflict")
                stage="await-release";wait("a:lock-released")
                stage="reacquire"
                fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB,1)
                note(stage)
                stage="mark-acquired";mark("lock-acquired")
                stage="unlock";fcntl.lockf(f,fcntl.LOCK_UN,1)
                stage="mark-final-released";mark("lock-final-released")
        note("completed")
        say("lock-tested")
    except Exception as e:
        note(stage,classification="failed",error_class=type(e).__name__,errno=getattr(e,"errno",None))
        raise
def data_for(r):return hashlib.shake_256(("synthetic multi-host "+r).encode()).digest(16*1024*1024)
def payload(path,r,write):
    expected=hashlib.sha256(data_for(r)).digest()
    if write:
        with path.open("wb") as f:f.write(data_for(r));f.flush();os.fsync(f.fileno())
    assert hashlib.sha256(path.read_bytes()).digest()==expected
def runner():
    uid="20001" if role=="a" else "20002"
    group=["setpriv","--reuid="+uid,"--regid=20000","--clear-groups"] if mode=="nfs" else []
    if mode!="iscsi":
        try:
            subprocess.run(group+[sys.executable,__file__,"lock",role,mode,nic,dev,work],stderr=subprocess.PIPE,check=True,timeout=300)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired,OSError) as e:
            err=getattr(e,"stderr",None) or b""
            if isinstance(err,str):err=err.encode()
            categories=[name for name,needle in (("module-import",b"ModuleNotFoundError"),("permission",b"PermissionError"),("cannot-open-script",b"can't open file"),("runtime",b"RuntimeError")) if needle in err]
            emit("EVENT",{"kind":"lock-child-failure","role":role,"error_class":type(e).__name__,"returncode":getattr(e,"returncode",None),"errno":getattr(e,"errno",None),"stderr_bytes":len(err),"categories":categories})
            raise
    mark("attached");wait("a:attached");wait("b:attached")
    dest=root if mode=="iscsi" else root/("private-"+role)
    for s in scenarios:
        if s=="single-1" and role=="b":wait("a:done-"+s);continue
        n=int(s.rsplit("-",1)[1])
        mark("ready-"+s);wait("a:ready-"+s)
        if s!="single-1":wait("b:ready-"+s)
        snap(role,mode,nic,[dev],work,s,"before")
        mark("started-"+s)
        cmd=["fio","--name=fixture","--directory="+str(dest),"--filename_format=stress.$jobnum","--size=24m","--numjobs="+str(n),"--ioengine=psync","--iodepth=1","--direct=0","--time_based=1","--runtime=8","--ramp_time=1","--group_reporting=1","--output-format=json","--end_fsync=1","--rw=randrw","--rwmixread=70","--bs=4k","--fsync=32"]
        stop=threading.Event()
        def sample():
            while not stop.wait(2):snap(role,mode,nic,[dev],work,s,"during")
        th=threading.Thread(target=sample,daemon=True);th.start()
        try:p=subprocess.run(group+cmd,capture_output=True,timeout=60,check=True)
        finally:stop.set();th.join()
        result=json.loads(p.stdout)["jobs"][0];assert result["error"]==0
        stats={}
        for op in ("read","write"):
            x=result[op];stats[op]={"io_bytes":x["io_bytes"],"bw_bytes":x["bw_bytes"],"iops":x["iops"],"clat_ns":{k:x.get("clat_ns",{}).get("percentile",{}).get(k) for k in ("50.000000","95.000000","99.000000")}}
        emit("EVENT",{"scenario":s,"fio":stats})
        snap(role,mode,nic,[dev],work,s,"after");mark("done-"+s);wait("a:done-"+s)
        if s!="single-1":wait("b:done-"+s)
    subprocess.run(group+[sys.executable,__file__,"payload",role,mode,nic,dev,work],check=True,timeout=60)
    say("client-integrity")
if action=="server":server()
elif action=="ping":ping()
elif action=="client":runner()
elif action=="lock":lock()
elif action=="payload":payload((root if mode=="iscsi" else root/("private-"+role))/"integrity.bin",role,True)
elif action=="verify":payload((root if mode=="iscsi" else root/("private-"+role))/"integrity.bin",role,False)
elif action=="retired":mark("retired")
else:raise SystemExit(2)

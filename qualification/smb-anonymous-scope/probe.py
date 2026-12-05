#!/usr/bin/env python3
"""Public synthetic Samba guest policy contrasts, no external listener."""
import hashlib,json,os,pathlib,re,secrets,shutil,signal,socket,subprocess as sp,sys,tempfile,time
os.umask(0o077)
os.environ["LC_ALL"]="C.UTF-8"
ARM,OUT=sys.argv[1:];OUT=pathlib.Path(OUT)
assert ARM in ("disabled","read-only","scratch-rw","required-encryption")
assert os.geteuid()==0
r={"schema":1,"arm":ARM,"scope":"synthetic loopback SMB guest policy only; no client policy weakening, real data or gateway integration","source":os.environ["FIXTURE_SOURCE_SHA"],"repetitions":[]}
def cmd(*a,data=None,check=True,timeout=15):
    p=sp.run(a,input=data,text=True,capture_output=True,timeout=timeout)
    if check and p.returncode:raise RuntimeError("command failed: "+a[0])
    return p
def need(ok,msg):
    if not ok:raise ValueError(msg)
def trial(i):
    w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-guest-",dir="/run"))
    rec={"repeat":i,"checks":{},"cleanup":False,"result":"FAIL","observations":{}}
    r["repetitions"].append(rec);users=[];p=None;log=None;phase="prepare"
    try:
        w.chmod(0o755)
        for d in ("private","state","cache","lock","pid","rpc","public","protected"):
            (w/d).mkdir(mode=0o700)
        guest="fg"+secrets.token_hex(5);member="fm"+secrets.token_hex(5)
        for u in (guest,member):
            need(cmd("getent","passwd",u,check=False).returncode==2,"preexisting user")
            cmd("useradd","-U","-M","-s","/usr/sbin/nologin",u);users.append(u)
        import pwd
        gu=pwd.getpwnam(guest);mu=pwd.getpwnam(member)
        for d,ident in (("public",gu),("protected",mu)):
            os.chown(w/d,ident.pw_uid,ident.pw_gid)
        pub=b"public synthetic guest payload\n";priv=b"protected synthetic member payload\n";upload=secrets.token_bytes(128)
        for d,data,ident in (("public",pub,gu),("protected",priv,mu)):
            f=w/d/"marker";f.write_bytes(data);os.chown(f,ident.pw_uid,ident.pw_gid)
        (w/"upload").write_bytes(upload)
        cfg=w/"smb.conf"
        enabled=ARM!="disabled";rw=ARM=="scratch-rw";strict=ARM=="required-encryption"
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
server smb encrypt = {"required" if strict else "if_required"}
server signing = default
map to guest = {"Bad User" if enabled else "Never"}
guest account = {guest}
load printers = no
disable spoolss = yes
usershare max shares = 0
smb2 leases = no
[public]
path = {w}/public
guest ok = {"yes" if enabled else "no"}
guest only = {"yes" if enabled else "no"}
read only = {"no" if rw else "yes"}
durable handles = no
oplocks = no
[protected]
path = {w}/protected
guest ok = no
valid users = {member}
server smb encrypt = required
read only = yes
durable handles = no
oplocks = no
""")
        cmd("testparm","-s",str(cfg))
        pw=secrets.token_hex(24)
        cmd("smbpasswd","-s","-c",str(cfg),"-a",member,data=pw+"\n"+pw+"\n")
        (w/"member.auth").write_text(f"username = {member}\npassword = {pw}\n");del pw
        (w/"bad.auth").write_text(f"username = {member}\npassword = {secrets.token_hex(24)}\n")
        def client(share,who,op,protection=None):
            args=["smbclient","//127.0.0.1/"+share,"-s",str(cfg),"-I","127.0.0.1","-p","1445","-t","5","-m","SMB3","--client-protection="+(protection or ("encrypt" if who=="member" else "off"))]
            if who in ("member","bad"):args+=["-A",str(w/(who+".auth"))]
            elif who=="null":args+=["-N","-U","%"]
            else:args+=["-N","-U","fdy-unregistered%"]
            return cmd(*args,"-c",op,check=False)
        def observation(label,q):
            statuses=sorted(set(re.findall(r"NT_STATUS_[A-Z0-9_]+",q.stdout+q.stderr)))[:12]
            rec["observations"][label]={"exit":q.returncode,"nt_status":statuses}
            return statuses
        def read(label,share,who,expected,protection=None):
            dest=w/(label+".read")
            q=client(share,who,f"get marker {dest}",protection)
            observation(label,q)
            return q.returncode==0 and dest.is_file() and dest.read_bytes()==expected
        phase="listener"
        log=(w/"daemon.log").open("w")
        p=sp.Popen(["smbd","-F","--no-process-group","-s",str(cfg)],stdout=log,stderr=log,start_new_session=True)
        for _ in range(80):
            need(p.poll() is None,"server exited")
            with socket.socket() as sock:
                sock.settimeout(.2)
                if sock.connect_ex(("127.0.0.1",1445))==0:break
            time.sleep(.15)
        else:raise TimeoutError("listener absent")
        phase="member_private_baseline"
        need(read("member_private","protected","member",priv),"authenticated encrypted read")
        rec["checks"]["authenticated_private_encrypted_read"]=True
        phase="anonymous_and_unregistered_scope"
        expected=enabled and not strict
        for who in ("null","unknown"):
            ok=read("public_"+who,"public",who,pub)
            need(ok==expected,"guest read admission mismatch "+who)
            if not expected:need(not (w/("public_"+who+".read")).exists(),"denied read created output")
            need(not read("private_"+who,"protected",who,priv),"anonymous protected read admitted")
        rec["checks"]["anonymous_read_matches_policy"]=True
        rec["checks"]["anonymous_protected_read_denied"]=True
        phase="bad_password_no_fallback"
        need(not read("bad_password_public","public","bad",pub),"known wrong password mapped to guest")
        need(not read("bad_password_private","protected","bad",priv),"wrong password admitted")
        rec["checks"]["known_wrong_password_denied"]=True
        phase="anonymous_write_scope"
        q=client("public","unknown",f"put {w/'upload'} submitted")
        observation("public_put",q)
        f=w/"public"/"submitted"
        need((f.is_file() and f.read_bytes()==upload)==(rw and expected),"anonymous write effect mismatch")
        if rw:
            need(q.returncode==0,"scratch upload not acknowledged")
            q=client("public","unknown","del submitted");observation("public_delete_scratch",q)
            need(q.returncode==0 and not f.exists(),"scratch delete effect mismatch")
        else:need(not f.exists(),"denied upload created file")
        q=client("protected","unknown",f"put {w/'upload'} denied");observation("private_put",q)
        need(not (w/"protected"/"denied").exists(),"anonymous protected write effect")
        rec["checks"]["anonymous_write_matches_policy"]=True
        rec["checks"]["protected_write_absent"]=True
        phase="encrypted_guest_boundary"
        need(not read("guest_encryption","public","unknown",pub,"encrypt"),"guest unexpectedly admitted with mandatory encryption")
        rec["checks"]["guest_encryption_not_admitted"]=True
        phase="integrity"
        need((w/"public"/"marker").read_bytes()==pub and (w/"protected"/"marker").read_bytes()==priv,"original bytes changed")
        need(read("member_after","protected","member",priv),"member lost private access")
        rec["checks"]["original_bytes_and_member_preserved"]=True
        rec["result"]="PASS"
    except Exception as e:
        rec["failure"]={"phase":phase,"category":type(e).__name__}
        if type(e) is ValueError:rec["failure"]["label"]=str(e)[:120]
    finally:
        clean=True
        if p is not None:
            try:os.killpg(p.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:p.wait(timeout=8)
            except sp.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=5);clean=False
            end=time.monotonic()+6
            while time.monotonic()<end:
                try:os.killpg(p.pid,0)
                except ProcessLookupError:break
                time.sleep(.1)
            else:
                clean=False
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
        if log:log.close()
        for u in users:
            if cmd("userdel",u,check=False).returncode:clean=False
            if cmd("getent","group",u,check=False).returncode==0:
                clean=cmd("groupdel",u,check=False).returncode==0 and clean
            clean=clean and cmd("getent","passwd",u,check=False).returncode==2 and cmd("getent","group",u,check=False).returncode==2
        shutil.rmtree(w)
        rec["cleanup"]=clean and not w.exists()
        if not rec["cleanup"]:rec["result"]="FAIL"
try:
    cmd("ip","link","set","lo","up")
    need([x["ifname"] for x in json.loads(cmd("ip","-j","link","show").stdout)]==["lo"],"not isolated")
    r["samba_version"]=cmd("smbd","--version").stdout.strip()
    for i in (1,2):trial(i)
    r["result"]="PASS" if len(r["repetitions"])==2 and all(x["result"]=="PASS" and x["cleanup"] for x in r["repetitions"]) else "FAIL"
finally:
    OUT.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");OUT.chmod(0o644)
    print(json.dumps(r,sort_keys=True),flush=True)
sys.exit(0 if r.get("result")=="PASS" else 1)

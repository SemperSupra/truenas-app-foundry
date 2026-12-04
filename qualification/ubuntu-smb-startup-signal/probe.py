#!/usr/bin/env python3
"""Public disposable Ubuntu runner only; isolate the smbd startup SIGTERM mechanism."""
import hashlib,json,os,pathlib,re,shutil,signal,socket,stat,subprocess as sp,sys,tempfile,time
os.umask(0o077)
os.environ["LC_ALL"]="C.UTF-8"
profile,trace_mode,out=sys.argv[1:]
assert profile in ("net","net-pid") and trace_mode in ("untraced","signal-trace")
assert os.geteuid()==0
assert os.environ.get("GITHUB_ACTIONS")=="true"
assert os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry"
assert (os.getpid()==1)==(profile=="net-pid")
out=pathlib.Path(out)
def run(*a,check=True,data=None):
    p=sp.run(a,input=data,text=True,capture_output=True,timeout=12)
    if check and p.returncode:raise RuntimeError("command failed")
    return p
def wait(fn,seconds=12):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        v=fn()
        if v:return v
        time.sleep(.15)
    return False
def signal_classes(path):
    if not path.exists():return []
    rows=[]
    for line in path.read_text(errors="replace").splitlines()[:4096]:
        m=re.match(r"(\d+)\s+--- SIGTERM \{.*si_code=(\w+)(?:, si_pid=(\d+))?",line)
        if not m:continue
        target,code,sender=m.groups()
        sender_type="kernel-or-unknown"
        if sender:
            if sender==target:sender_type="self"
            elif int(sender)==os.getpid():sender_type="observer"
            else:
                try:
                    c=pathlib.Path("/proc",sender,"comm").read_text().strip()
                    sender_type=c if c in ("smbd","samba-dcerpcd","samba-bgqd","systemd","strace") else "other-visible"
                except OSError:sender_type="other-not-visible"
        rows.append({"signal":"SIGTERM","code":code if code in ("SI_USER","SI_TKILL","SI_KERNEL","SI_QUEUE") else "OTHER","sender_class":sender_type})
    return rows[:20]
def trial(i):
    w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-smb-start-",dir="/run"))
    r={"repeat":i,"listener":False,"encrypted_exact_read":False,"cleanup":False,"phase":"prepare"}
    p=None; user=None
    try:
        w.chmod(0o755)
        for n in ("private","state","cache","lock","pid","rpc","data"):
            (w/n).mkdir(mode=0o700)
        (w/"data").chmod(0o755)
        marker=b"public synthetic smb startup marker\n"
        (w/"data"/"marker").write_bytes(marker);(w/"data"/"marker").chmod(0o644)
        import secrets
        n="fdy"+secrets.token_hex(5)
        assert run("getent","passwd",n,check=False).returncode==2
        run("useradd","-U","-M","-s","/usr/sbin/nologin",n);user=n
        cfg=w/"smb.conf"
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
valid users = {n}
read only = yes
durable handles = no
""")
        run("testparm","-s",str(cfg))
        pw=secrets.token_hex(24)
        run("smbpasswd","-s","-c",str(cfg),"-a",n,data=pw+"\n"+pw+"\n")
        auth=w/"auth"
        auth.write_text(f"username = {n}\npassword = {pw}\n");del pw
        assert stat.S_IMODE(auth.stat().st_mode)==0o600
        q=run("runuser","-u",n,"--","sha256sum",str(w/"data"/"marker"))
        assert q.stdout.split()[0]==hashlib.sha256(marker).hexdigest()
        r["phase"]="startup"
        cmd=["smbd","-F","--no-process-group","-s",str(cfg)]
        if trace_mode=="signal-trace":
            cmd=["strace","-f","-e","trace=kill,tgkill,tkill","-e","signal=SIGTERM","-o",str(w/"trace"),*cmd]
        with (w/"server.log").open("w") as log:
            p=sp.Popen(cmd,stdout=log,stderr=log,start_new_session=True)
            def listener():
                if p.poll() is not None:raise RuntimeError("startup exit")
                with socket.socket() as sock:
                    sock.settimeout(.3)
                    return sock.connect_ex(("127.0.0.1",1445))==0
            r["listener"]=bool(wait(listener))
            if r["listener"]:
                r["phase"]="encrypted_read"
                q=run("smbclient","//127.0.0.1/fixture","-s",str(cfg),"-I","127.0.0.1","-p","1445","-t","4","-A",str(auth),"--client-protection=encrypt","-m","SMB3","-c",f"get marker {w/'readback'}",check=False)
                r["client_exit"]=q.returncode
                r["client_status"]=sorted(set(re.findall(r"NT_STATUS_[A-Z0-9_]+",q.stdout+q.stderr)))[:8]
                r["encrypted_exact_read"]=q.returncode==0 and (w/"readback").is_file() and (w/"readback").read_bytes()==marker
                r["phase"]="observed"
    except Exception as e:
        r["error_category"]=type(e).__name__
    finally:
        r["exit_before_cleanup"]=p.poll() if p is not None else None
        r["signals_before_cleanup"]=signal_classes(w/"trace") if trace_mode=="signal-trace" else None
        if p is not None:
            try:os.killpg(p.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:p.wait(timeout=5)
            except sp.TimeoutExpired:
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                p.wait(timeout=5)
        clean=True
        if p is not None:
            def group_gone():
                try:os.killpg(p.pid,0);return False
                except ProcessLookupError:return True
            if not wait(group_gone,5):
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                r["forced_group_cleanup"]=True
                clean=bool(wait(group_gone,5))
            else:
                r["forced_group_cleanup"]=False
        if user:
            clean=run("userdel",user,check=False).returncode==0 and clean
            if run("getent","group",user,check=False).returncode==0:
                clean=run("groupdel",user,check=False).returncode==0 and clean
            clean=run("getent","passwd",user,check=False).returncode==2 and run("getent","group",user,check=False).returncode==2 and clean
        shutil.rmtree(w)
        r["cleanup"]=clean and not w.exists()
    return r
run("ip","link","set","lo","up")
assert [x["ifname"] for x in json.loads(run("ip","-j","link","show").stdout)]==["lo"]
r={"schema":1,"scope":"disposable Ubuntu stock smbd startup DOE only","profile":profile,"trace":trace_mode,"source":os.environ["FIXTURE_SOURCE_SHA"],"samba_version":run("smbd","--version").stdout.strip(),"kernel":run("uname","-r").stdout.strip(),"repetitions":[trial(i) for i in (1,2)]}
r["result"]="OBSERVED" if all(x["cleanup"] for x in r["repetitions"]) else "CLEANUP_FAILURE"
out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644);print(json.dumps(r,sort_keys=True))
sys.exit(0 if r["result"]=="OBSERVED" else 1)

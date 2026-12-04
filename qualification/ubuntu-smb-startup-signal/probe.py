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
RUNTIME=os.environ["RUNTIME_PROFILE"]
assert RUNTIME in ("absent-control","package-init")
assert profile=="net-pid" and trace_mode=="signal-trace"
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
def startup_diagnostics(w):
    # Raw logs and traces exist only in the run-owned directory and are never uploaded.
    # Retain exact error classes, operation names and fixture/system path roles.
    text=""
    for log in (w/"server.log",w/"smb.log"):
        if log.is_file():
            with log.open("rb") as f:
                f.seek(max(0,log.stat().st_size-262144))
                text+=f.read(262144).decode("utf-8","replace")
    patterns={
        "INTERFACE":r"no network interfaces|no interfaces|no sockets available|failed to open.*socket",
        "BIND":r"bind failed|address already in use|failed to bind",
        "PASSDB":r"failed to (?:initialize|init|open).*passdb|pdb backend.*failed|secrets\.tdb.*(?:failed|denied)|can not open secrets",
        "MESSAGING":r"messaging.*(?:failed|denied)|(?:failed|denied).*messaging|msg\.sock.*(?:failed|denied)",
        "LOCK_DB":r"(?:tdb|lock|state directory).*(?:permission denied|failed to open|not a directory)",
        "PERMISSION":r"permission denied|access denied|operation not permitted",
        "RPC":r"(?:rpc|rpcd|dcerpc).*(?:failed|error|denied)",
        "PID":r"(?:pidfile|pid file).*(?:failed|error|already|denied)",
        "CONFIG":r"(?:config|parameter).*(?:failed|unknown|invalid)",
        "FATAL_EXIT":r"exit_daemon|exit_server|fatal|panic|server exit",
        "STARTUP_COMPLETED":r"waiting for connections|daemon_ready",
    }
    categories={k:len(re.findall(p,text,re.I)) for k,p in patterns.items()}
    errors={}
    trace=w/"trace"
    if trace.is_file():
        with trace.open("rb") as f:
            f.seek(max(0,trace.stat().st_size-524288))
            lines=f.read(524288).decode("utf-8","replace").splitlines()
        for line in lines:
            m=re.search(r"\b(openat|openat2|mkdir|mkdirat|bind|listen|socket|connect|access|faccessat|faccessat2|stat|newfstatat)\(.*=\s*-1\s+(EACCES|EPERM|EADDRINUSE|EADDRNOTAVAIL|ENOTDIR|ENOSPC|EROFS|ENOENT)\b",line)
            if not m:continue
            call,err=m.groups()
            # ENOENT on optional system files is routine; count only fixture and Samba runtime paths.
            area=next((k for k,p in (("fixture",str(w)),("samba-runtime","/run/samba"),("samba-cache","/var/cache/samba"),("samba-state","/var/lib/samba"),("samba-config","/etc/samba")) if p in line),"other")
            if err=="ENOENT" and area=="other":continue
            key=f"{call}:{err}:{area}"
            errors[key]=errors.get(key,0)+1
    return {"log_categories":{k:v for k,v in categories.items() if v},"syscall_error_classes":errors}
def guard_private_run():
    assert os.getpid()==1,"not private PID namespace init"
    assert os.readlink("/proc/self/ns/mnt")!=os.environ["FDY_PARENT_MOUNT_NS"],"mount namespace not isolated"
    dev=os.stat("/run").st_dev
    assert dev!=int(os.environ["FDY_PARENT_RUN_DEV"]),"not newly mounted run filesystem"
    expected=f"{os.major(dev)}:{os.minor(dev)}"
    found=[]
    for line in pathlib.Path("/proc/self/mountinfo").read_text().splitlines():
        left,right=line.split(" - ",1)
        fields=left.split();kind=right.split()[0]
        if fields[4]=="/run" and fields[2]==expected:
            found.append((fields[3],kind,fields[6:]))
    assert len(found)==1 and found[0][0:2]==("/", "tmpfs"),"private run tmpfs identity not established"
    assert not any(x.startswith("shared:") for x in found[0][2]),"run mount propagation not private"
guard_private_run()
print("PRIVATE_RUN_MOUNT_ADMISSION_PASS",flush=True)
def runtime_contract():
    # The outer workflow mounts a private tmpfs over /run. Never remove a real
    # package runtime directory; both profiles must be in this identical mount.
    guard_private_run()
    p=pathlib.Path("/run/samba")
    if p.exists():
        assert p.is_dir() and not p.is_symlink()
        shutil.rmtree(p)
    packages=run("dpkg-query","-L","samba","samba-common-bin").stdout.splitlines()
    units=[]; tmpfiles=[]
    for f in packages:
        if f.endswith("/smbd.service") and "/systemd/system/" in f:
            q=pathlib.Path(f)
            if q.is_file() and not q.is_symlink():units.append(q)
        if "/tmpfiles.d/" in f and f.endswith(".conf"):
            q=pathlib.Path(f)
            if q.is_file() and not q.is_symlink():tmpfiles.append(q)
    modes=[]
    for unit in units:
        t=unit.read_text()
        if any("samba" in row.split("=",1)[1].split() for row in t.splitlines() if row.strip().startswith("RuntimeDirectory=")):
            m=re.findall(r"^RuntimeDirectoryMode=(0?[0-7]{3})\s*$",t,re.M)
            modes.append(int(m[-1],8) if m else 0o755)
    declarations=[]
    for q in tmpfiles:
        for line in q.read_text().splitlines():
            tokens=line.strip().split()
            if len(tokens)>=4 and tokens[0] in ("d","D","v") and tokens[1] in ("/run/samba","/var/run/samba") and re.fullmatch(r"0?[0-7]{3}",tokens[2]) and tokens[3] in ("root","-","0"):
                declarations.append(int(tokens[2],8))
    # A missing package declaration is UNKNOWN, not permission to invent one.
    candidates=modes+declarations
    result={"unit_runtime_declared":bool(modes),"tmpfiles_runtime_declared":bool(declarations),"admitted":bool(candidates) and len(set(candidates))==1}
    if not result["admitted"]:
        return result
    mode=candidates[0];result["declared_mode"]=format(mode,"04o")
    if RUNTIME=="package-init":
        p.mkdir(mode=mode)
        p.chmod(mode)
        assert p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==mode
    result["runtime_present_before_setup"]=p.is_dir()
    return result
def trial(i):
    w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-smb-start-",dir="/run"))
    r={"repeat":i,"listener":False,"encrypted_exact_read":False,"cleanup":False,"phase":"prepare"}
    p=None; user=None
    try:
        r["runtime_contract"]=runtime_contract()
        assert r["runtime_contract"]["admitted"],"runtime contract unavailable"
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
        r["runtime_present_before_start"]=pathlib.Path("/run/samba").is_dir()
        cmd=["smbd","-F","--no-process-group","-d","3","--debug-stdout","-s",str(cfg)]
        if trace_mode=="signal-trace":
            cmd=["strace","-f","-e","trace=kill,tgkill,tkill,openat,openat2,mkdir,mkdirat,bind,listen,socket,connect,access,faccessat,faccessat2,newfstatat","-e","signal=SIGTERM","-o",str(w/"trace"),*cmd]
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
        r["startup_diagnostics"]=startup_diagnostics(w)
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
                # Only namespace init may have adopted orphaned helper children.
                # Reap them after direct child wait, never treat a zombie as live residue.
                if os.getpid()==1:
                    while True:
                        try: pid,_=os.waitpid(-1,os.WNOHANG)
                        except ChildProcessError:break
                        if pid==0:break
                        r["adopted_children_reaped"]=r.get("adopted_children_reaped",0)+1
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
        pth=pathlib.Path("/run/samba")
        if pth.exists():
            guard_private_run()
            assert pth.is_dir() and not pth.is_symlink()
            shutil.rmtree(pth)
        r["cleanup"]=clean and not w.exists() and not pth.exists()
    return r
run("ip","link","set","lo","up")
assert [x["ifname"] for x in json.loads(run("ip","-j","link","show").stdout)]==["lo"]
r={"schema":1,"scope":"disposable Ubuntu stock smbd runtime-directory DOE only","profile":profile,"runtime":RUNTIME,"trace":trace_mode,"source":os.environ["FIXTURE_SOURCE_SHA"],"samba_version":run("smbd","--version").stdout.strip(),"kernel":run("uname","-r").stdout.strip(),"repetitions":[trial(i) for i in (1,2)]}
r["result"]="OBSERVED" if all(x["cleanup"] and x.get("runtime_contract",{}).get("admitted") for x in r["repetitions"]) else "UNQUALIFIED"
out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644);print(json.dumps(r,sort_keys=True))
sys.exit(0 if r["result"]=="OBSERVED" else 1)

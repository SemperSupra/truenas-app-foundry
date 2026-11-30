#!/usr/bin/env python3
"""Public synthetic OS supervision donor. No production service or data."""
import json, os, pathlib, pwd, re, resource, signal, socket, subprocess, sys, tempfile, time
SCRIPT=pathlib.Path(__file__).resolve()
def require(ok, label):
    if not ok: raise ValueError(label)
def put(path, value):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value))
    os.replace(tmp,path)
def read(path):
    return json.loads(path.read_text())
def until(fn, seconds, label):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        result=fn()
        if result:return result
        time.sleep(.05)
    raise TimeoutError(label)
def worker(path, mode):
    child=subprocess.Popen([sys.executable,str(SCRIPT),"task",str(path),mode])
    put(path/"ready.json",True)
    rc=child.wait(timeout=20)
    put(path/"exit.json",rc)
    until(lambda:(path/"release").exists(),10,"release timeout")
def task(path,mode):
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    if mode=="oom":
        pathlib.Path("/proc/self/oom_score_adj").write_text("500")
    seq=0
    def beat(progress):
        nonlocal seq
        seq+=1
        put(path/"beat.json",{"sequence":seq,"time_ns":time.monotonic_ns(),"progress":progress})
    beat(1)
    if mode=="oom":
        until(lambda:(path/"go").exists(),8,"allocation admission")
        blocks=[]
        for _ in range(64):
            blocks.append(bytearray(4*1024*1024))
            beat(len(blocks)+1)
            time.sleep(.025)
        raise ValueError("memory cap failed")
    if mode=="hung":
        time.sleep(12)
        return
    for i in range(1,13):
        time.sleep(.25)
        beat(i+1 if mode=="healthy" else 1)
def gate(path):
    # Separate actual UNIX-socket endpoint. This is a cooperative fixture,
    # not an isolation boundary against a hostile same-UID process.
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.bind(str(path/"gate.sock"));s.listen(4);s.settimeout(.2)
        while not (path/"gate-stop").exists():
            try:c,_=s.accept()
            except TimeoutError:continue
            with c:
                c.settimeout(.5)
                try:
                    request=c.recv(8)
                    allowed=request==b"B" or (request==b"A" and not (path/"fence").exists())
                    c.sendall(b"ALLOW" if allowed else b"DENY")
                except OSError:pass
def query(path, which):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(1);s.connect(str(path/"gate.sock"));s.sendall(which)
        return s.recv(16).decode()
def cmd(*args,check=True):
    return subprocess.run(args,capture_output=True,text=True,timeout=12,check=check)
def prop(unit,key):
    return cmd("systemctl","show",unit,"-p",key,"--value",check=False).stdout.strip()
def events(cg):
    return {k:int(v) for k,v in (line.split() for line in (cg/"memory.events").read_text().splitlines())}
def observation(path, prior):
    try:v=read(path/"beat.json")
    except FileNotFoundError:return prior
    require(type(v["sequence"]) is int and type(v["progress"]) is int and type(v["time_ns"]) is int,"heartbeat type")
    require(v["time_ns"]<=time.monotonic_ns(),"future heartbeat")
    if prior:require(v["sequence"]>=prior["sequence"] and v["progress"]>=prior["progress"],"regression")
    return v
def scenario(root,mode,run):
    path=root/mode;path.mkdir(mode=0o700)
    unit=f"fdy-supervise-{run}-{mode}.service";desc=f"FDY synthetic supervision {run} {mode}"
    require(prop(unit,"LoadState") in ("","not-found"),"unit exists")
    server=subprocess.Popen([sys.executable,str(SCRIPT),"gate",str(path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    cg=None; dispatched=False
    rec={"mode":mode,"classification":"FAILED","cleanup":False}
    try:
        until(lambda:(path/"gate.sock").exists(),3,"gate ready")
        require(query(path,b"A")==query(path,b"B")=="ALLOW","positive controls")
        # No worker or allocator is allowed outside this run-owned bounded unit.
        dispatched=True
        cmd("sudo","-n","systemd-run","--quiet","--unit="+unit,"--description="+desc,
            "--service-type=exec","--uid="+pwd.getpwuid(os.getuid()).pw_name,
            "--property=MemoryMax=67108864","--property=MemorySwapMax=0",
            "--property=TasksMax=16","--property=CPUQuota=50%","--property=RuntimeMaxSec=35s",
            "--property=OOMPolicy=continue",
            "--property=KillMode=control-group","--property=NoNewPrivileges=yes",
            sys.executable,str(SCRIPT),"worker",str(path),mode)
        require(prop(unit,"Description")==desc,"unit identity")
        until(lambda:(path/"ready.json").exists(),5,"worker ready")
        rel=prop(unit,"ControlGroup")
        require(rel=="/system.slice/"+unit,"cgroup identity")
        cg=pathlib.Path("/sys/fs/cgroup")/rel.lstrip("/")
        require((cg/"memory.max").read_text().strip()=="67108864","memory cap")
        require((cg/"memory.swap.max").read_text().strip()=="0","swap cap")
        require((cg/"pids.max").read_text().strip()=="16","pid cap")
        require((cg/"memory.oom.group").read_text().strip()=="0","oom group")
        before=events(cg)
        require(before.get("oom_kill")==0,"dirty event baseline")
        first=until(lambda:observation(path,None),4,"first heartbeat")
        require(query(path,b"A")=="ALLOW","pre-fault access")
        if mode=="oom":(path/"go").touch()
        last=first;progress_at=time.monotonic_ns();start=time.monotonic()
        observed=None
        while time.monotonic()-start<10:
            b=observation(path,last)
            if b["progress"]>last["progress"]:progress_at=time.monotonic_ns()
            last=b
            current=events(cg);now=time.monotonic_ns()
            if mode=="oom" and current["oom_kill"]>before["oom_kill"]:
                observed="KERNEL_OOM_KILL";break
            if mode=="hung" and now-b["time_ns"]>1_500_000_000:
                observed="HEARTBEAT_STALE";break
            if mode=="stalled" and now-progress_at>1_500_000_000 and now-b["time_ns"]<800_000_000 and b["sequence"]>first["sequence"]:
                observed="PROGRESS_STALE_HEARTBEAT_FRESH";break
            if mode=="healthy" and b["progress"]>=6 and b["sequence"]>=6:
                observed="HEALTHY_PROGRESS";break
            time.sleep(.05)
        expected={"oom":"KERNEL_OOM_KILL","hung":"HEARTBEAT_STALE","stalled":"PROGRESS_STALE_HEARTBEAT_FRESH","healthy":"HEALTHY_PROGRESS"}[mode]
        require(observed==expected,"expected independent observation")
        rec.update(observation=observed,first_sequence=first["sequence"],last_sequence=last["sequence"],
                   first_progress=first["progress"],last_progress=last["progress"],oom_kill_delta=current["oom_kill"]-before["oom_kill"])
        if mode=="oom":
            until(lambda:(path/"exit.json").exists(),4,"worker exit observed")
            require(read(path/"exit.json")==-signal.SIGKILL,"kernel kill status")
            rec["child_sigkill"]=True
        else:require(rec["oom_kill_delta"]==0,"unexpected oom")
        if mode!="healthy":
            (path/"fence").touch()
            require(query(path,b"A")=="DENY" and query(path,b"B")=="ALLOW","targeted fence contrast")
            rec["alpha_denied"]=True
        else:
            require(query(path,b"A")=="ALLOW","healthy control not fenced")
            rec["alpha_denied"]=False
        require(query(path,b"B")=="ALLOW","unaffected sibling")
        rec["sibling_available"]=True
        rec["classification"]="EXECUTED_PASSED"
    except Exception as e:
        rec["failure_class"]=type(e).__name__
        if isinstance(e,subprocess.CalledProcessError):
            # Preserve a bounded, typed failure category, never arbitrary command
            # arguments, environment, paths, or raw command output.
            err=(e.stderr or "").lower()
            rec["command_returncode"]=e.returncode
            categories={"unknown_property":("unknown property","unknown assignment","cannot set property"),
                        "permission":("permission denied","access denied","authentication"),
                        "unit_exists":("already exists","already loaded"),
                        "exec":("failed to execute","failed at step exec","executable"),
                        "resource":("resource temporarily unavailable","no space left"),
                        "manager":("failed to connect to bus","connection refused")}
            rec["command_error_categories"]=[k for k,terms in categories.items() if any(t in err for t in terms)] or ["unclassified"]
            names=("MemoryMax","MemorySwapMax","TasksMax","CPUQuota","RuntimeMaxSec","OOMPolicy","KillMode","NoNewPrivileges")
            rec["known_property_mentions"]=[k for k in names if k.lower() in err]
        if isinstance(e,(ValueError,TimeoutError)):rec["failure_label"]=str(e)
    finally:
        owned=prop(unit,"Description")==desc
        if dispatched and owned:
            (path/"release").touch()
            stop=cmd("sudo","-n","systemctl","stop",unit,check=False)
            rec["unit_stop_rc"]=stop.returncode
            if prop(unit,"ActiveState")=="failed":cmd("sudo","-n","systemctl","reset-failed",unit,check=False)
        (path/"gate-stop").touch()
        try:server.wait(timeout=2)
        except subprocess.TimeoutExpired:server.kill();server.wait(timeout=2)
        rec["cleanup"]=prop(unit,"ActiveState") in ("","inactive") and (cg is None or not cg.exists()) and server.returncode==0
        if dispatched and not owned and prop(unit,"LoadState") not in ("","not-found"):rec["cleanup"]=False
    return rec
def main():
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry","public CI only")
    require(os.getuid()!=0 and pathlib.Path("/sys/fs/cgroup/cgroup.controllers").is_file(),"nonroot cgroup v2 runner")
    run=os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"]
    require(re.fullmatch(r"[0-9]+-[0-9]+",run),"run identity")
    out=pathlib.Path(sys.argv[1]);out.mkdir(parents=True,exist_ok=True)
    records=[]
    # Short /tmp path is required by AF_UNIX; mkdtemp owns a fresh private directory.
    with tempfile.TemporaryDirectory(prefix="fdy-supervise-",dir="/tmp") as name:
        for mode in ("healthy","stalled","hung","oom"):
            rec=scenario(pathlib.Path(name),mode,run)
            records.append(rec)
            put(out/"receipt.json",{"scope":"generic bounded Linux worker/observer/UNIX gate donor, not product or hostile isolation","scenarios":records})
            print(json.dumps(rec,sort_keys=True),flush=True)
            require(rec["classification"]=="EXECUTED_PASSED" and rec["cleanup"],"scenario failed")
    require(len(records)==4,"all scenarios")
if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1] in ("worker","task","gate"):
        kind=sys.argv[1];p=pathlib.Path(sys.argv[2])
        if kind=="gate":gate(p)
        elif kind=="worker":worker(p,sys.argv[3])
        else:task(p,sys.argv[3])
    else:main()

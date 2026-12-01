import errno,hashlib,json,os,pathlib,socket,subprocess,sys,threading,time
ROLE,NIC,DEV,ROOT=sys.argv[1:5]
MODE=os.environ["FDY_MODE"];PORT={"iscsi":3260,"smb":445,"nfs":2049}[MODE]
ROOT=pathlib.Path(ROOT);WORK=ROOT.parent
SIZE=8*1024*1024
DATA=hashlib.shake_256(b"public synthetic acknowledged storage data").digest(SIZE)
PENDING=hashlib.shake_256(b"public synthetic interrupted storage data").digest(SIZE)
DRAIN=hashlib.shake_256(b"public synthetic drain data").digest(SIZE)
def emit(x):print("FDY_DRAIN METRIC "+json.dumps(x,separators=(",",":")),flush=True)
def say(x):print("FDY_DRAIN PASS "+x,flush=True)
def cmd(args,timeout=60,ok=True):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and p.returncode:raise RuntimeError("command failed "+pathlib.Path(args[0]).name+" rc="+str(p.returncode))
    return p
def verify(path,data):
    assert path.stat().st_size==len(data) and hashlib.sha256(path.read_bytes()).digest()==hashlib.sha256(data).digest()
def transfer(name,data,ok=True):
    src=WORK/(name+".source");src.write_bytes(data)
    return cmd(["dd","if="+str(src),"of="+str(ROOT/name),"bs=1M","oflag=direct","conv=fsync","status=none"],timeout=120,ok=ok)
def qstats():
    data=json.loads(cmd(["tc","-s","-j","qdisc","show","dev",NIC]).stdout)
    matches=[x for x in data if x.get("kind")=="netem" and x.get("root") is True]
    if not matches:return None
    assert len(matches)==1
    x=matches[0]
    return {"drops":int(x.get("drops",0)),"packets":int(x.get("packets",0))}
def clear():
    if qstats() is not None:cmd(["tc","qdisc","del","dev",NIC,"root"])
    assert qstats() is None
def request(msg,timeout=30):
    with socket.create_connection(("192.0.2.1",8081),timeout=timeout) as c:
        c.sendall((msg+"\n").encode());c.shutdown(socket.SHUT_WR)
        with c.makefile("rb") as f:assert f.readline(128)==b"OK\n"
def ping():
    for _ in range(120):
        try:request("PING",2);return
        except (OSError,AssertionError):time.sleep(2)
    raise RuntimeError("server unavailable")
def can_connect():
    try:
        with socket.create_connection(("192.0.2.1",PORT),timeout=3):return True
    except ConnectionRefusedError:return False
def counter():
    data=json.loads(cmd(["nft","-j","list","chain","inet","fdy_drain","input"]).stdout)
    counters=[x["counter"] for row in data["nftables"] for x in row.get("rule",{}).get("expr",[]) if "counter" in x]
    assert len(counters)==1
    return counters[0]["packets"]
def fence():
    assert not cmd(["nft","list","table","inet","fdy_drain"],ok=False).returncode==0
    assert pathlib.Path("/sys/class/net",NIC,"address").read_text().strip()=="52:54:00:12:34:01"
    cmd(["nft","add","table","inet","fdy_drain"])
    cmd(["nft","add","chain","inet","fdy_drain","input","{ type filter hook input priority 0; policy accept; }"])
    cmd(["nft","add","rule","inet","fdy_drain","input","iifname",NIC,"ip","saddr","192.0.2.2","tcp","dport",str(PORT),"ct","state","new","counter","reject","with","tcp","reset"])
    return counter()
def server():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind(("192.0.2.1",8081));listener.listen(2);listener.settimeout(360)
        print("FDY_DRAIN READY control",flush=True);stage=0;initial=0
        while True:
            c,peer=listener.accept()
            with c:
                c.settimeout(10);assert peer[0]=="192.0.2.2"
                msg=c.recv(128).decode().strip()
                if msg=="PING":pass
                elif msg=="BUSY":
                    assert stage==0 and DEV=="/dev/mapper/fdy-load"
                    count=int(cmd(["dmsetup","info","-c","--noheadings","-o","open",DEV]).stdout.strip())
                    assert count>0
                    p=cmd(["cryptsetup","close","fdy-load"],ok=False)
                    assert p.returncode!=0 and pathlib.Path(DEV).is_block_device()
                    emit({"scenario":"busy-close","open_count":count,"close_exit":p.returncode,"mapping_retained":True})
                    say("busy-close-refused");stage=1
                elif msg in ("OUTAGE_ACK","OUTAGE_UNKNOWN"):
                    assert stage==1
                    (WORK/"pending-status").write_text(msg)
                    stage=2
                elif msg=="FENCE":
                    assert stage==2;initial=fence();say("fence-observed");stage=3
                elif msg=="DENIED":
                    assert stage==3
                    delta=counter()-initial;assert delta>0
                    say("new-access-denied");emit({"scenario":"fence","new_connection_reject_packets":delta,"existing_connection_rule":"not rejected by this fence"});stage=4
                elif msg=="DONE":
                    assert stage==4;c.sendall(b"OK\n");break
                else:raise RuntimeError("invalid control message")
                c.sendall(b"OK\n")
def client():
    transfer("committed.bin",DATA);verify(ROOT/"committed.bin",DATA);say("baseline-committed")
    request("BUSY")
    clear()
    # Both installation and readback are restricted to the fixture NIC.
    assert pathlib.Path("/sys/class/net",NIC,"address").read_text().strip()=="52:54:00:12:34:02"
    cmd(["tc","qdisc","replace","dev",NIC,"root","netem","limit","20000","loss","100%"])
    assert qstats() is not None
    report={};errors=[]
    def restore():
        try:
            time.sleep(4);report.update(qstats() or {});clear();report["restored_ns"]=time.monotonic_ns()
        except Exception as e:errors.append(type(e).__name__)
    th=threading.Thread(target=restore);th.start()
    start=time.monotonic_ns()
    try:
        p=transfer("pending.bin",PENDING,ok=False)
        rc=p.returncode
        if rc==0:verify(ROOT/"pending.bin",PENDING)
    finally:
        th.join(timeout=15);clear()
    assert not th.is_alive() and not errors and report.get("drops",0)>0
    verify(ROOT/"committed.bin",DATA)
    emit({"scenario":"active-write-outage","first_write_exit":rc,"acknowledged":rc==0,"qdisc_drops":report["drops"],"elapsed_ns":time.monotonic_ns()-start,"restored":True,"previous_commit_verified":True})
    say("outage-observed");request("OUTAGE_ACK" if rc==0 else "OUTAGE_UNKNOWN")
    assert can_connect()
    request("FENCE")
    assert not can_connect()
    say("new-access-refused");request("DENIED")
    # Existing protocol attachment must remain usable; no new login or mount.
    t=time.monotonic_ns()
    transfer("drained.bin",DRAIN);verify(ROOT/"drained.bin",DRAIN)
    verify(ROOT/"committed.bin",DATA)
    emit({"scenario":"fenced-session-drain","write_fsync_verify_ns":time.monotonic_ns()-t,"existing_session_verified":True})
    say("existing-session-drained")
def verify_server():
    verify(ROOT/"committed.bin",DATA);verify(ROOT/"drained.bin",DRAIN)
    p=ROOT/"pending.bin"
    status=(WORK/"pending-status").read_text()
    if p.exists():
        data=p.read_bytes()
        outcome="complete" if data==PENDING else "partial-prefix" if data==PENDING[:len(data)] else "nonmatching"
        n=len(data)
    else:outcome="absent";n=0
    if status=="OUTAGE_ACK":assert outcome=="complete"
    else:assert status=="OUTAGE_UNKNOWN"
    emit({"scenario":"pending-write-reconciliation","client_status":status,"server_outcome":outcome,"observed_bytes":n,"previous_commit_verified":True,"drained_commit_verified":True})
if ROLE=="server":server()
elif ROLE=="client":client()
elif ROLE=="ping":ping()
elif ROLE=="done":request("DONE")
elif ROLE=="verify":verify_server()
else:raise SystemExit(2)

import hashlib,json,os,pathlib,socket,subprocess,sys,threading,time
ROLE,NIC,DEV,ROOT=sys.argv[1:5]
ROOT=pathlib.Path(ROOT);WORK=ROOT.parent
SIZE=8*1024*1024
DATA=hashlib.shake_256(b"public synthetic storage fault fixture").digest(SIZE)
DIGEST=hashlib.sha256(DATA).hexdigest()
SCENARIOS=("baseline","delay","loss","rate","outage")
def emit(d):print("FDY_FAULT METRIC "+json.dumps(d,separators=(",",":")),flush=True)
def cmd(args,timeout=60,ok=True):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and p.returncode:raise RuntimeError("command failed "+pathlib.Path(args[0]).name+" rc="+str(p.returncode))
    return p
def snap():
    p=pathlib.Path("/sys/class/net")/NIC/"statistics"
    net={k:int((p/k).read_text()) for k in ("rx_bytes","tx_bytes","rx_packets","tx_packets","rx_dropped","tx_dropped")}
    cpu=list(map(int,pathlib.Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    mem={}
    for l in pathlib.Path("/proc/meminfo").read_text().splitlines():
        p=l.split()
        if p[0] in ("MemTotal:","MemAvailable:","Dirty:","Writeback:"):mem[p[0][:-1]]=int(p[1])
    lines=pathlib.Path("/proc/net/snmp").read_text().splitlines()
    tcp={}
    for a,b in zip(lines,lines[1:]):
        if a.startswith("Tcp:") and b.startswith("Tcp:"):
            tcp=dict(zip(a.split()[1:],map(int,b.split()[1:])));break
    return {"t":time.monotonic_ns(),"cpu":cpu,"net":net,"mem":mem,"retrans":tcp.get("RetransSegs")}
def metric(name,b,a):
    return {"scenario":name,"elapsed_ns":a["t"]-b["t"],"cpu_ticks_delta":[y-x for x,y in zip(b["cpu"],a["cpu"])],"tick_hz":os.sysconf("SC_CLK_TCK"),"net_delta":{k:a["net"][k]-v for k,v in b["net"].items()},"mem_before_kib":b["mem"],"mem_after_kib":a["mem"],"tcp_retrans_delta":None if b["retrans"] is None or a["retrans"] is None else a["retrans"]-b["retrans"]}
def request(msg,timeout=10):
    with socket.create_connection(("192.0.2.1",8081),timeout=timeout) as c:
        c.sendall((msg+"\n").encode());c.shutdown(socket.SHUT_WR)
        assert c.recv(32)==b"OK\n"
def ping():
    for _ in range(120):
        try:request("PING",2);return
        except (OSError,AssertionError):time.sleep(2)
    raise RuntimeError("server unavailable")
def server():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind(("192.0.2.1",8081));listener.listen(2);listener.settimeout(550)
        print("FDY_FAULT READY control",flush=True);active=None;done=set()
        while True:
            c,peer=listener.accept()
            with c:
                c.settimeout(10);assert peer[0]=="192.0.2.2";msg=c.recv(128).decode().strip()
                if msg=="PING":pass
                elif msg.startswith("START "):
                    k=msg[6:];assert k in SCENARIOS and k not in done and active is None
                    active=(k,snap())
                elif msg.startswith("STOP "):
                    k=msg[5:];assert active and active[0]==k
                    emit(metric(k,active[1],snap()));active=None;done.add(k)
                elif msg=="DONE":
                    assert active is None and done==set(SCENARIOS)
                    c.sendall(b"OK\n");break
                else:raise RuntimeError("invalid command")
                c.sendall(b"OK\n")
def qstats():
    data=json.loads(cmd(["tc","-s","-j","qdisc","show","dev",NIC]).stdout)
    matches=[x for x in data if x.get("kind")=="netem" and x.get("root") is True]
    if not matches:return None
    assert len(matches)==1
    x=matches[0]
    return {"drops":int(x.get("drops",0)),"packets":int(x.get("packets",0)),"bytes":int(x.get("bytes",0))}
def clear():
    if qstats() is not None:cmd(["tc","qdisc","del","dev",NIC,"root"])
    assert qstats() is None
def inject(args):
    cmd(["tc","qdisc","replace","dev",NIC,"root","netem","limit","20000",*args])
    assert qstats() is not None
def verify(path):assert path.stat().st_size==SIZE and hashlib.sha256(path.read_bytes()).hexdigest()==DIGEST
def readremote(src,dst):
    return cmd(["dd","if="+str(src),"of="+str(dst),"bs=1M","iflag=direct","status=none"],timeout=120,ok=False)
def client():
    src=WORK/"source";src.write_bytes(DATA);dst=WORK/"received";profiles={"baseline":[],"delay":["delay","25ms","5ms"],"loss":["delay","5ms","loss","1%"],"rate":["rate","20mbit"]}
    for name,args in profiles.items():
        clear();request("START "+name);b=snap();observed=False;stats=None
        try:
            if args:inject(args);observed=True
            start=time.monotonic_ns()
            cmd(["dd","if="+str(src),"of="+str(ROOT/(name+".bin")),"bs=1M","oflag=direct","conv=fsync","status=none"],timeout=120)
            write_ns=time.monotonic_ns()-start
            start=time.monotonic_ns();p=readremote(ROOT/(name+".bin"),dst);read_ns=time.monotonic_ns()-start
            assert p.returncode==0;verify(dst)
            stats=qstats()
        finally:clear()
        a=snap();request("STOP "+name);emit({**metric(name,b,a),"write_ns":write_ns,"read_ns":read_ns,"logical_bytes":SIZE*2,"netem_observed":observed,"qdisc_drops":stats["drops"] if stats else 0,"qdisc_packets":stats["packets"] if stats else 0,"verified":True})
    # Deterministic short blackout during a real read, restored by a local timer independent of the link.
    request("START outage");b=snap();inject(["loss","100%"])
    report={};errors=[]
    def restore():
        try:
            time.sleep(4);report.update(qstats() or {});clear();report["restored_ns"]=time.monotonic_ns()
        except Exception as e:errors.append(type(e).__name__)
    th=threading.Thread(target=restore);th.start()
    start=time.monotonic_ns()
    try:
        p=readremote(ROOT/"baseline.bin",dst);first_rc=p.returncode
        if first_rc==0:verify(dst)
    finally:
        th.join(timeout=15);clear()
    assert not th.is_alive() and not errors and report.get("drops",0)>0
    # Recovery is a separate verified operation, not a silent retry of an acknowledged write.
    recovered_start=time.monotonic_ns();p=readremote(ROOT/"baseline.bin",dst);assert p.returncode==0;verify(dst)
    a=snap();request("STOP outage")
    emit({**metric("outage",b,a),"first_read_exit":first_rc,"first_read_elapsed_ns":recovered_start-start,"restore_to_verified_ns":a["t"]-report["restored_ns"],"qdisc_drops":report["drops"],"netem_observed":True,"verified":True})
    for name in profiles:verify(ROOT/(name+".bin"))
if ROLE=="server":server()
elif ROLE=="client":client()
elif ROLE=="ping":ping()
elif ROLE=="done":request("DONE")
elif ROLE=="verify":
    for name in ("baseline","delay","loss","rate"):verify(ROOT/(name+".bin"))
else:raise SystemExit(2)

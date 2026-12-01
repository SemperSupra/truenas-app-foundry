import hashlib,json,os,pathlib,socket,subprocess,sys,threading,time
ROLE,IFACE,DEV,ROOT=sys.argv[1:5]
def emit(d):
    print("FDY_LOAD METRIC "+json.dumps(d,separators=(",",":")),flush=True)
def snap():
    stat=list(map(int,pathlib.Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    mem={x.split(":")[0]:int(x.split()[1]) for x in pathlib.Path("/proc/meminfo").read_text().splitlines() if x.split(":")[0] in ("MemTotal","MemAvailable","SwapTotal","SwapFree")}
    p=pathlib.Path("/sys/class/net")/IFACE/"statistics"
    counters={k:int((p/k).read_text()) for k in ("rx_bytes","tx_bytes","rx_packets","tx_packets","rx_dropped","tx_dropped")}
    ds=None
    if DEV!="-":
        disk=pathlib.Path("/sys/class/block")/pathlib.Path(DEV).resolve().name/"stat"
        ds=list(map(int,disk.read_text().split()))
    return {"mono_ns":time.monotonic_ns(),"cpu":stat,"mem":mem,"net":counters,"diskstat":ds}
class Sample:
    def __init__(self):
        self.first=snap();self.peak=self.first["mem"]["MemTotal"]-self.first["mem"]["MemAvailable"];self.stop=threading.Event()
        self.thread=threading.Thread(target=self.sample,daemon=True);self.thread.start()
    def sample(self):
        while not self.stop.wait(.5):
            s=snap();self.peak=max(self.peak,s["mem"]["MemTotal"]-s["mem"]["MemAvailable"])
    def close(self):
        self.stop.set();self.thread.join()
        last=snap();self.peak=max(self.peak,last["mem"]["MemTotal"]-last["mem"]["MemAvailable"])
        return {"elapsed_ns":last["mono_ns"]-self.first["mono_ns"],"cpu_ticks_delta":[b-a for a,b in zip(self.first["cpu"],last["cpu"])],"cpu_tick_hz":os.sysconf("SC_CLK_TCK"),"logical_cpus":os.cpu_count(),"memory_used_peak_sampled_kib":self.peak,"memory_start_kib":self.first["mem"],"memory_end_kib":last["mem"],"net_delta":{k:last["net"][k]-v for k,v in self.first["net"].items()},"diskstat_delta":[b-a for a,b in zip(self.first["diskstat"],last["diskstat"])] if last["diskstat"] is not None else None}
scenarios={f"{k}-{n}" for k in ("seqwrite","seqread","randrw") for n in (1,2,4)}
def request(msg,timeout=5):
    with socket.create_connection(("192.0.2.1",8081),timeout=timeout) as c:
        c.sendall((msg+"\n").encode());c.shutdown(socket.SHUT_WR)
        assert c.recv(128)==b"OK\n"
def server():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        listener.bind(("192.0.2.1",8081));listener.listen(2);listener.settimeout(500)
        print("FDY_LOAD READY private-control",flush=True)
        active=None;done=set()
        while True:
            c,peer=listener.accept()
            with c:
                c.settimeout(3);assert peer[0]=="192.0.2.2"
                msg=c.recv(128).decode().strip()
                if msg=="PING": pass
                elif msg.startswith("START "):
                    k=msg[6:];assert k in scenarios and k not in done and active is None
                    active=(k,Sample())
                elif msg.startswith("STOP "):
                    k=msg[5:];assert active is not None and active[0]==k
                    emit({"scenario":k,**active[1].close()});done.add(k);active=None
                elif msg=="DONE":
                    assert active is None and done==scenarios
                    c.sendall(b"OK\n");break
                else: raise RuntimeError("unexpected control message")
                c.sendall(b"OK\n")
def client():
    for _ in range(120):
        try: request("PING",2);break
        except (OSError,AssertionError): time.sleep(2)
    else: raise RuntimeError("server unavailable")
    for kind in ("seqwrite","seqread","randrw"):
        for n in (1,2,4):
            name=f"{kind}-{n}"
            cmd=["fio","--name=fixture","--directory="+ROOT,"--filename_format=load.$jobnum","--size=128m","--numjobs="+str(n),"--ioengine=psync","--iodepth=1","--direct=0","--time_based=1","--runtime=10","--ramp_time=2","--group_reporting=1","--output-format=json","--end_fsync=1","--rw="+{"seqwrite":"write","seqread":"read","randrw":"randrw"}[kind],"--bs="+("4k" if kind=="randrw" else "1m")]
            if kind=="randrw": cmd+=["--rwmixread=70","--fsync=32"]
            request("START "+name);sample=Sample()
            result=subprocess.run(cmd,capture_output=True,text=True,timeout=60)
            m=sample.close();request("STOP "+name)
            if result.returncode!=0: raise RuntimeError(f"fio scenario {name} failed rc={result.returncode}")
            j=json.loads(result.stdout)["jobs"][0];assert j["error"]==0
            stats={}
            for op in ("read","write"):
                x=j[op];p=x.get("clat_ns",{}).get("percentile",{})
                stats[op]={"io_bytes":x["io_bytes"],"bw_bytes":x["bw_bytes"],"iops":x["iops"],"clat_ns":{k:p.get(k) for k in ("50.000000","95.000000","99.000000")}}
            emit({"scenario":name,**m,"fio":stats})
    data=hashlib.shake_256(b"public dual guest integrity").digest(16*1024*1024)
    p=pathlib.Path(ROOT)/"integrity.bin"
    with p.open("wb") as f: f.write(data);f.flush();os.fsync(f.fileno())
    assert hashlib.sha256(p.read_bytes()).digest()==hashlib.sha256(data).digest()
def verify():
    data=hashlib.shake_256(b"public dual guest integrity").digest(16*1024*1024)
    assert hashlib.sha256((pathlib.Path(ROOT)/"integrity.bin").read_bytes()).digest()==hashlib.sha256(data).digest()
if ROLE=="server": server()
elif ROLE=="client": client()
elif ROLE=="done": request("DONE")
elif ROLE=="ping":
    for _ in range(120):
        try: request("PING",2);break
        except (OSError,AssertionError): time.sleep(2)
    else: raise RuntimeError("server unavailable")
elif ROLE=="verify": verify()
else: raise SystemExit(2)

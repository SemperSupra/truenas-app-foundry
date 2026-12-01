import hashlib,json,os,pathlib,re,signal,socket,struct,subprocess,sys,time
ROLE,NIC,DEV,ROOT=sys.argv[1:5]
MODE=os.environ["FDY_MODE"];PROFILE=os.environ["FDY_PROFILE"];SERVER=os.environ["FDY_SERVER"];CLIENT=os.environ["FDY_CLIENT"]
ROOT=pathlib.Path(ROOT);WORK=ROOT.parent
ADDR=socket.inet_aton("192.0.2.1" if ROLE=="server" else "192.0.2.2")
SIZE=32*1024*1024
DATA=hashlib.shake_256(b"public fixed storage transport fixture").digest(SIZE)
DIGEST=hashlib.sha256(DATA).hexdigest()
SCENARIOS={"idle","write","read","metadata"}
def emit(x):print("FDY_WIRE METRIC "+json.dumps(x,separators=(",",":")),flush=True)
def counters():
    p=pathlib.Path("/sys/class/net")/NIC/"statistics"
    net={k:int((p/k).read_text()) for k in ("rx_bytes","tx_bytes","rx_packets","tx_packets","rx_dropped","tx_dropped")}
    cpu=list(map(int,pathlib.Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    mem={}
    for l in pathlib.Path("/proc/meminfo").read_text().splitlines():
        p=l.split()
        if p[0] in ("MemTotal:","MemAvailable:","Cached:","Dirty:","Writeback:"):mem[p[0][:-1]]=int(p[1])
    return {"mono_ns":time.monotonic_ns(),"cpu":cpu,"memory_kib":mem,"net":net}
def parse_capture(path,stderr):
    b=path.read_bytes(); magic=b[:4]
    endian="<" if magic in (b"\xd4\xc3\xb2\xa1",b"\x4d\x3c\xb2\xa1") else ">"
    if magic not in (b"\xd4\xc3\xb2\xa1",b"\xa1\xb2\xc3\xd4",b"\x4d\x3c\xb2\xa1",b"\xa1\xb2\x3c\x4d"):raise RuntimeError("unsupported pcap")
    scale=1e-9 if magic in (b"\x4d\x3c\xb2\xa1",b"\xa1\xb2\x3c\x4d") else 1e-6
    assert struct.unpack_from(endian+"I",b,20)[0]&0xffff==1
    pos=24; classes={}; directions={"tx":{"frames":0,"bytes":0},"rx":{"frames":0,"bytes":0},"other":{"frames":0,"bytes":0}}
    buckets={}; flags={}; last=None; gaps={"lt_1ms":0,"1_10ms":0,"10_100ms":0,"ge_100ms":0};ports={}
    while pos<len(b):
        sec,sub,cap,n=struct.unpack_from(endian+"IIII",b,pos);pos+=16
        frame=b[pos:pos+cap];pos+=cap
        assert len(frame)==cap
        t=sec+sub*scale
        if last is not None:
            dt=t-last;gaps["lt_1ms" if dt<.001 else "1_10ms" if dt<.01 else "10_100ms" if dt<.1 else "ge_100ms"]+=1
        last=t
        bucket="0-127" if n<128 else "128-511" if n<512 else "512-1023" if n<1024 else "1024-1518" if n<=1518 else "oversized"
        buckets[bucket]=buckets.get(bucket,0)+1
        cls="other";dr="other"
        if len(frame)>=34 and frame[12:14]==b"\x08\x00":
            src,dst=frame[26:30],frame[30:34];dr="tx" if src==ADDR else "rx" if dst==ADDR else "other"
            ipproto=frame[23];off=14+4*(frame[14]&15)
            if ipproto==50:cls="esp"
            elif ipproto in (6,17) and len(frame)>=off+4:
                p1,p2=struct.unpack_from("!HH",frame,off)
                if ipproto==17 and 51820 in (p1,p2):cls="wireguard_udp"
                elif ipproto==6:
                    svc=next((str(p) for p in (445,2049,3260,8081) if p in (p1,p2)),"other")
                    cls="storage_tcp" if svc in ("445","2049","3260") else "control_tcp" if svc=="8081" else "other_tcp"
                    ports[svc]=ports.get(svc,0)+1
                    if len(frame)>off+13:
                        flag=frame[off+13]
                        for name,bit in (("SYN",2),("FIN",1),("RST",4),("ACK",16),("PSH",8)):
                            if flag&bit:flags[name]=flags.get(name,0)+1
                else:cls="other_udp"
            else:cls="other_ip"
        elif len(frame)>=14 and frame[12:14]==b"\x08\x06":cls="arp"
        classes[cls]=classes.get(cls,0)+1
        directions[dr]["frames"]+=1;directions[dr]["bytes"]+=n
    m=re.search(r"(\d+) packets dropped by kernel",stderr)
    return {"classes":classes,"directions":directions,"frame_size_histogram":buckets,"interarrival_histogram":gaps,"tcp_flags":flags,"visible_service_ports":ports,"kernel_drops":int(m[1]) if m else None,"capture_scope":"outer IPv4 peer link, L2 captured length without FCS or physical overhead"}
class Sample:
    def __init__(self,name):
        self.name=name;self.path=WORK/(name+".pcap");self.err=WORK/(name+".capturelog")
        self.errf=self.err.open("wb")
        self.proc=subprocess.Popen(["tcpdump","-i",NIC,"-s","96","-B","8192","-U","-n","-w",str(self.path),"host","192.0.2.1","and","host","192.0.2.2"],stdout=subprocess.DEVNULL,stderr=self.errf)
        for _ in range(50):
            if self.proc.poll() is not None:raise RuntimeError("capture exited early")
            if b"listening on" in self.err.read_bytes():break
            time.sleep(.1)
        else:raise RuntimeError("capture not ready")
        self.before=counters()
    def close(self,extra=None):
        after=counters()
        self.proc.send_signal(signal.SIGINT);assert self.proc.wait(timeout=10)==0
        self.errf.close()
        cap=parse_capture(self.path,self.err.read_text(errors="replace"));self.path.unlink();self.err.unlink()
        r={"scenario":self.name,"elapsed_ns":after["mono_ns"]-self.before["mono_ns"],"cpu_ticks_delta":[b-a for a,b in zip(self.before["cpu"],after["cpu"])],"tick_hz":os.sysconf("SC_CLK_TCK"),"memory_before":self.before["memory_kib"],"memory_after":after["memory_kib"],"net_delta":{k:after["net"][k]-v for k,v in self.before["net"].items()},"capture":cap}
        if extra:r.update(extra)
        emit(r)
def request(msg,timeout=10):
    with socket.create_connection((SERVER,8081),timeout=timeout) as c:
        c.sendall((msg+"\n").encode());c.shutdown(socket.SHUT_WR)
        assert c.recv(128)==b"OK\n"
def ping():
    for _ in range(120):
        try:request("PING",2);return
        except (OSError,AssertionError):time.sleep(2)
    raise RuntimeError("server unavailable")
def server():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind((SERVER,8081));listener.listen(2);listener.settimeout(360)
        print("FDY_WIRE READY control",flush=True);active=None;done=set()
        while True:
            c,peer=listener.accept()
            with c:
                c.settimeout(10);assert peer[0]==CLIENT
                msg=c.recv(128).decode().strip()
                if msg=="PING":pass
                elif msg.startswith("START "):
                    name=msg[6:];assert name in SCENARIOS and name not in done and active is None
                    active=Sample(name)
                elif msg.startswith("STOP "):
                    name=msg[5:];assert active and name==active.name
                    active.close();active=None;done.add(name)
                elif msg=="DONE":
                    assert active is None and done==SCENARIOS
                    c.sendall(b"OK\n");break
                else:raise RuntimeError("invalid control message")
                c.sendall(b"OK\n")
def client():
    src=WORK/"source.bin";dst=WORK/"received.bin"
    src.write_bytes(DATA)
    for name in ("idle","write","read","metadata"):
        sample=Sample(name);request("START "+name);t=time.monotonic_ns();logical=0;ops=0
        if name=="idle":time.sleep(3)
        elif name=="write":
            subprocess.run(["dd","if="+str(src),"of="+str(ROOT/"integrity.bin"),"bs=1M","oflag=direct","conv=fsync","status=none"],check=True,timeout=90)
            logical=SIZE
        elif name=="read":
            subprocess.run(["dd","if="+str(ROOT/"integrity.bin"),"of="+str(dst),"bs=1M","iflag=direct","status=none"],check=True,timeout=90)
            logical=SIZE
        else:
            sub=ROOT/"meta";sub.mkdir()
            for n in range(64):
                p=sub/str(n)
                with p.open("wb") as f:f.write(b"public");f.flush();os.fsync(f.fileno())
                assert p.stat().st_size==6;p.rename(sub/(str(n)+".renamed"));(sub/(str(n)+".renamed")).unlink();ops+=4
            sub.rmdir()
        elapsed=time.monotonic_ns()-t
        request("STOP "+name);sample.close({"logical_bytes":logical,"metadata_operations":ops,"operation_ns":elapsed})
        if name=="read":assert dst.stat().st_size==SIZE and hashlib.sha256(dst.read_bytes()).hexdigest()==DIGEST
    assert hashlib.sha256((ROOT/"integrity.bin").read_bytes()).hexdigest()==DIGEST
if ROLE=="server":server()
elif ROLE=="client":client()
elif ROLE=="ping":ping()
elif ROLE=="done":request("DONE")
elif ROLE=="verify":assert hashlib.sha256((ROOT/"integrity.bin").read_bytes()).hexdigest()==DIGEST
else:raise SystemExit(2)

import errno,hashlib,json,os,pathlib,subprocess,sys,time
if len(sys.argv)>1 and sys.argv[1]=="worker":
    w=pathlib.Path(sys.argv[2])
    (w/"ready").write_text("ready")
    deadline=time.monotonic()+30
    while not (w/"go").exists() and time.monotonic()<deadline:time.sleep(.1)
    assert (w/"go").exists()
    # The bounded child is in the actual memory-limited service. It holds a
    # read-only file and touches allocated pages, so the kernel must account them.
    code="import os,sys,time; f=open(sys.argv[1],'rb'); open('/proc/self/oom_score_adj','w').write('500'); a=[]\nfor i in range(32):\n b=bytearray(4*1024*1024); b[::4096]=bytes([1])*1024; a.append(b)\ntime.sleep(3)"
    p=subprocess.Popen([sys.executable,"-c",code,str(w/"data/committed")],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    rc=p.wait(timeout=45)
    (w/"child-exit").write_text(str(rc))
    deadline=time.monotonic()+45
    while not (w/"stop").exists() and time.monotonic()<deadline:time.sleep(.1)
    sys.exit(0)
dev=sys.argv[1];w=pathlib.Path(sys.argv[2]);root=w/"data"
DATA=hashlib.shake_256(b"public synthetic committed resource data").digest(4*1024*1024)
DIGEST=hashlib.sha256(DATA).hexdigest()
def emit(x):print("FDY_RESOURCE METRIC "+json.dumps(x,separators=(",",":")),flush=True)
def cmd(args,timeout=60,ok=True):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and p.returncode:raise RuntimeError("command failed "+pathlib.Path(args[0]).name+" rc="+str(p.returncode))
    return p
def directread(path):
    t=time.monotonic_ns()
    p=cmd(["dd","if="+path,"of=/dev/null","bs=4096","count=1","iflag=direct","status=none"],timeout=20,ok=False)
    return p,time.monotonic_ns()-t
def verify():assert hashlib.sha256((root/"committed").read_bytes()).hexdigest()==DIGEST
assert dev=="/dev/mapper/fdy-resource" and w.name.startswith("fdy-resource.")
sectors=int(cmd(["blockdev","--getsz",dev]).stdout)
# Only owned scratch devices are mapped, and no filesystem exists yet.
p,baseline=directread(dev);assert p.returncode==0
name="fdy-resource-delay"
try:
    cmd(["dmsetup","create",name,"--table",f"0 {sectors} delay {dev} 0 100"])
    p,latency=directread("/dev/mapper/"+name);assert p.returncode==0 and latency>=90_000_000
    emit({"scenario":"disk-delay","configured_ms":100,"baseline_ns":baseline,"delayed_ns":latency,"verified":True})
finally:
    if pathlib.Path("/dev/mapper",name).exists():cmd(["dmsetup","remove",name])
name="fdy-resource-error"
try:
    cmd(["dmsetup","create",name,"--table",f"0 {sectors} flakey {dev} 0 1 60"])
    time.sleep(2)
    p,latency=directread("/dev/mapper/"+name)
    assert p.returncode!=0 and "Input/output error" in p.stderr
    emit({"scenario":"disk-error","error":"EIO","elapsed_ns":latency,"exit":p.returncode,"verified":True})
finally:
    if pathlib.Path("/dev/mapper",name).exists():cmd(["dmsetup","remove",name])
p,_=directread(dev);assert p.returncode==0
cmd(["mkfs.ext4","-q","-F","-m","0",dev]);cmd(["mount","-t","ext4",dev,str(root)])
with (root/"committed").open("xb") as f:f.write(DATA);f.flush();os.fsync(f.fileno())
fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd);verify()
filler=root/"fill";written=0;denied=False
try:
    with filler.open("xb",buffering=0) as f:
        try:
            while written<160*1024*1024:
                n=f.write(b"x"*1024*1024);assert n>0;written+=n
            os.fsync(f.fileno())
        except OSError as e:
            assert e.errno==errno.ENOSPC;denied=True
    assert denied;verify()
finally:
    if filler.exists():filler.unlink()
with (root/"recovery").open("xb") as f:f.write(b"recovered");f.flush();os.fsync(f.fileno())
assert (root/"recovery").read_bytes()==b"recovered";verify()
emit({"scenario":"disk-full","bytes_before_enospc":written,"denial":"ENOSPC","committed_hash_preserved":True,"write_after_free":True,"verified":True})
def waitfile(p,timeout=45):
    deadline=time.monotonic()+timeout
    while not p.exists() and time.monotonic()<deadline:time.sleep(.1)
    assert p.exists()
def events(cg):return dict((k,int(v)) for k,v in (line.split() for line in (cg/"memory.events").read_text().splitlines()))
unit="fdy-resource-oom.service"
cmd(["systemd-run","--unit="+unit,"--property=MemoryMax=64M","--property=MemorySwapMax=0","--property=OOMPolicy=continue","--property=RuntimeMaxSec=100s",sys.executable,__file__,"worker",str(w)])
try:
    waitfile(w/"ready")
    path=cmd(["systemctl","show",unit,"-p","ControlGroup","--value"]).stdout.strip()
    assert path.startswith("/system.slice/fdy-resource-oom")
    cg=pathlib.Path("/sys/fs/cgroup"+path)
    assert (cg/"memory.max").read_text().strip()==str(64*1024*1024)
    assert (cg/"memory.swap.max").read_text().strip()=="0"
    before=events(cg);start=time.monotonic_ns()
    (w/"go").touch()
    waitfile(w/"child-exit")
    after=events(cg);rc=int((w/"child-exit").read_text())
    assert rc==-9 and after["oom_kill"]>before["oom_kill"]
    verify()
    # Independent sibling write/read outside constrained group.
    with (root/"sibling").open("xb") as f:f.write(b"sibling");f.flush();os.fsync(f.fileno())
    assert (root/"sibling").read_bytes()==b"sibling"
    peak=(cg/"memory.peak").read_text().strip() if (cg/"memory.peak").exists() else None
    emit({"scenario":"cgroup-oom","memory_max_bytes":64*1024*1024,"child_exit":rc,"oom_kill_delta":after["oom_kill"]-before["oom_kill"],"memory_peak_bytes":int(peak) if peak else None,"elapsed_ns":time.monotonic_ns()-start,"sibling_io":True,"committed_hash_preserved":True,"verified":True})
finally:
    (w/"stop").touch();cmd(["systemctl","stop",unit],ok=False)
verify();print("FDY_RESOURCE PASS committed-hash",flush=True)

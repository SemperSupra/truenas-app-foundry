import hashlib,json,mmap,os,pathlib,random,re,stat,subprocess,sys,time
W=pathlib.Path(sys.argv[1]);MODE=sys.argv[2]
SIZE=64*1024*1024; BS=1024*1024; BLOCK=4096
DATA=hashlib.shake_256(b"public synthetic fixed storage cipher workload").digest(SIZE)
profiles=[
("raw",[]),("aes128-xts",[("aes-xts-plain64",256)]),("aes256-xts",[("aes-xts-plain64",512)]),
("serpent256-xts",[("serpent-xts-plain64",512)]),("twofish256-xts",[("twofish-xts-plain64",512)]),
("camellia256-xts",[("camellia-xts-plain64",512)]),("aes-twofish-cascade",[("twofish-xts-plain64",512),("aes-xts-plain64",512)])]
def emit(kind,x): print("FDY_CIPHER "+kind+" "+json.dumps(x,separators=(",",":")),flush=True)
def cmd(args,timeout=60,ok=True):
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if ok and p.returncode:raise RuntimeError("command failed "+pathlib.Path(args[0]).name+" rc="+str(p.returncode))
    return p
def cpu():
    flags=next((x.split(":",1)[1].split() for x in pathlib.Path("/proc/cpuinfo").read_text().splitlines() if x.startswith("flags")),[])
    return {k:k in flags for k in ("aes","vaes","pclmulqdq","vpclmulqdq","avx2")}
emit("EVENT",{"kind":"cpu",**cpu(),"profile":MODE})
if MODE=="no-aes":assert not cpu()["aes"]
def snap():
    c=list(map(int,pathlib.Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return time.monotonic_ns(),c
def perf(start,n):
    t,c=snap()
    return {"elapsed_ns":t-start[0],"bytes":n,"cpu_ticks_delta":[b-a for a,b in zip(start[1],c)],"tick_hz":os.sysconf("SC_CLK_TCK")}
def directwrite(dev,data,offset=0):
    assert len(data)%BLOCK==0 and offset%BLOCK==0
    fd=os.open(dev,os.O_WRONLY|os.O_DIRECT|os.O_CLOEXEC)
    buf=mmap.mmap(-1,BS)
    try:
        start=snap()
        for i in range(0,len(data),BS):
            n=min(BS,len(data)-i);buf[:n]=data[i:i+n]
            v=memoryview(buf)[:n]
            try:assert os.pwrite(fd,v,offset+i)==n
            finally:v.release()
        os.fsync(fd)
        return perf(start,len(data))
    finally:buf.close();os.close(fd)
def directread(dev,expected,offset=0):
    fd=os.open(dev,os.O_RDONLY|os.O_DIRECT|os.O_CLOEXEC)
    buf=mmap.mmap(-1,BS);h=hashlib.sha256()
    try:
        start=snap()
        for i in range(0,len(expected),BS):
            n=min(BS,len(expected)-i);v=memoryview(buf)[:n]
            try:
                assert os.preadv(fd,[v],offset+i)==n
                h.update(v)
            finally:v.release()
        m=perf(start,len(expected));assert h.digest()==hashlib.sha256(expected).digest()
        return m
    finally:buf.close();os.close(fd)
def randread(dev):
    rng=random.Random(3107);offs=[rng.randrange(SIZE//BLOCK)*BLOCK for _ in range(2048)]
    fd=os.open(dev,os.O_RDONLY|os.O_DIRECT|os.O_CLOEXEC);buf=mmap.mmap(-1,BLOCK);lat=[]
    try:
        start=snap()
        for off in offs:
            t=time.monotonic_ns();assert os.preadv(fd,[buf],off)==BLOCK;lat.append(time.monotonic_ns()-t)
            assert buf[:]==DATA[off:off+BLOCK]
        m=perf(start,len(offs)*BLOCK);lat.sort();m["latency_ns"]={p:lat[min(len(lat)-1,int(len(lat)*f))] for p,f in (("p50",.5),("p95",.95),("p99",.99))};return m
    finally:buf.close();os.close(fd)
def chunkhash(img):
    with img.open("rb") as f:return [hashlib.sha256(b).digest() for b in iter(lambda:f.read(BLOCK),b"")]
def different(a,b):assert len(a)==len(b);return sum(x!=y for x,y in zip(a,b))
def loop_for(img):
    assert img.parent==W and img.is_file() and not img.is_symlink()
    p=cmd(["losetup","--find","--show","--direct-io=on",str(img)]).stdout.strip()
    assert re.fullmatch(r"/dev/loop\d+",p)
    assert cmd(["losetup","-l","-n","-O","BACK-FILE",p]).stdout.strip()==str(img)
    assert cmd(["losetup","-l","-n","-O","DIO",p]).stdout.strip()=="1"
    return p
def retire(maps,loop):
    for name in reversed(maps):
        cmd(["cryptsetup","close",name]);assert not pathlib.Path("/dev/mapper",name).exists()
    if loop:
        cmd(["losetup","-d",loop])
def prepare(name,size):
    img=W/(name+".img")
    # Fully materialize identical non-sparse initial backing files.
    with img.open("xb") as f:
        for _ in range(size//BS):f.write(b"\x00"*BS)
        f.flush();os.fsync(f.fileno())
    return img
def memorybench(cipher,bits):
    p=cmd(["cryptsetup","benchmark","--cipher",cipher,"--key-size",str(bits)],timeout=120,ok=False)
    m=re.search(r"^\s*\S+\s+\d+b\s+([\d.]+)\s+MiB/s\s+([\d.]+)\s+MiB/s",p.stdout,re.M)
    return {"exit":p.returncode,"encrypt_mib_s":float(m[1]) if m else None,"decrypt_mib_s":float(m[2]) if m else None}
def run_cipher(name,layers):
    img=prepare(name,SIZE);loop=None;maps=[];keys=[]
    try:
        loop=loop_for(img);dev=loop
        for i,(cipher,bits) in enumerate(layers):
            key=W/(name+str(i)+".key");key.write_bytes(os.urandom(bits//8));keys.append(key)
            m="fdy-cipher-"+str(i)
            cmd(["cryptsetup","open","--type","plain","--cipher",cipher,"--key-size",str(bits),"--hash","plain","--key-file",str(key),dev,m])
            maps.append(m);dev="/dev/mapper/"+m
        assert stat.S_ISBLK(os.stat(dev).st_mode)
        assert int(cmd(["blockdev","--getsize64",dev]).stdout)==SIZE
        write=directwrite(dev,DATA);read=directread(dev,DATA);random_read=randread(dev)
        # Also exercise a deeper queue using the standard fio application.
        p=cmd(["fio","--name=fixture","--filename="+dev,"--rw=randread","--bs=4k","--size=64m","--io_size=16m","--ioengine=libaio","--iodepth=16","--direct=1","--readonly","--output-format=json"],timeout=90)
        j=json.loads(p.stdout)["jobs"][0];assert j["error"]==0 and j["read"]["io_bytes"]==16*1024*1024
        x=j["read"];qd16={"iops":x["iops"],"bw_bytes":x["bw_bytes"],"clat_ns":{k:x.get("clat_ns",{}).get("percentile",{}).get(k) for k in ("50.000000","95.000000","99.000000")}}
        # Differential ciphertext exposure, observed only on generated fixtures.
        before=chunkhash(img)
        off=8*BS
        directwrite(dev,DATA[off:off+BLOCK],off)
        same=chunkhash(img)
        replacement=hashlib.shake_256(b"public changed sector").digest(BLOCK)
        directwrite(dev,replacement,off);directread(dev,replacement,off)
        after=chunkhash(img)
        assert different(same,after)>0
        marker=DATA[0:64]
        marker_visible=marker in img.read_bytes()
        assert marker_visible==(not layers)
        # Remove mappings and reopen from identical in-memory fixture keys, proving persistence.
        for m in reversed(maps):cmd(["cryptsetup","close",m]);assert not pathlib.Path("/dev/mapper",m).exists()
        maps.clear();dev=loop
        for i,(cipher,bits) in enumerate(layers):
            m="fdy-cipher-"+str(i)
            cmd(["cryptsetup","open","--type","plain","--cipher",cipher,"--key-size",str(bits),"--hash","plain","--key-file",str(keys[i]),dev,m])
            maps.append(m);dev="/dev/mapper/"+m
        directread(dev,DATA[:off]+replacement+DATA[off+BLOCK:])
        emit("METRIC",{"kind":"cipher","profile":name,"layers":len(layers),"write_fsync":write,"read_hash":read,"random_read":random_read,"fio_qd16":qd16,"offline_observation":{"same_plaintext_changed_4k_blocks":different(before,same),"changed_plaintext_changed_4k_blocks":different(same,after),"plaintext_marker_visible":marker_visible},"memory_cipher_benchmarks":[{"cipher":c,"total_key_bits":b,**memorybench(c,b)} for c,b in layers],"reopen_integrity":True})
    finally:
        retire(maps,loop)
        for k in keys:k.unlink()
        img.unlink()
def run_kdf(name,args):
    img=prepare(name,32*1024*1024);loop=None;key=W/(name+".key");key.write_bytes(os.urandom(32))
    try:
        loop=loop_for(img)
        cmd(["cryptsetup","luksFormat","--type","luks2","--batch-mode","--cipher","aes-xts-plain64","--key-size","512","--key-file",str(key),*args,loop],timeout=150)
        info=json.loads(cmd(["cryptsetup","luksDump","--dump-json-metadata",loop]).stdout)
        slot=info["keyslots"]["0"];kdf={k:v for k,v in slot["kdf"].items() if k in ("type","hash","iterations","time","memory","cpus")}
        tfile=W/"time.txt"
        start=snap()
        cmd(["/usr/bin/time","-o",str(tfile),"-f","%e %M","cryptsetup","open","--test-passphrase","--key-file",str(key),loop],timeout=150)
        m=perf(start,0);vals=tfile.read_text().split();assert len(vals)==2
        emit("METRIC",{"kind":"kdf","profile":name,"public_luks2_header_magic":img.read_bytes()[:6]==b"LUKS\xba\xbe","public_header_kdf_parameters":kdf,"unlock_test":m,"max_rss_kib":int(vals[1]),"wall_seconds":float(vals[0]),"security_equivalence_claim":False})
        tfile.unlink()
    finally:retire([],loop);key.unlink();img.unlink()
failed=[]
for name,layers in profiles:
    try:run_cipher(name,layers)
    except Exception as e:emit("EVENT",{"kind":"profile-failure","profile":name,"error":type(e).__name__,"detail":str(e) if isinstance(e,RuntimeError) else None});failed.append(name)
for name,args in [
("pbkdf2-300k",["--pbkdf","pbkdf2","--pbkdf-force-iterations","300000"]),
("argon2id-64m",["--pbkdf","argon2id","--pbkdf-force-iterations","4","--pbkdf-memory","65536","--pbkdf-parallel","1"]),
("argon2id-256m",["--pbkdf","argon2id","--pbkdf-force-iterations","4","--pbkdf-memory","262144","--pbkdf-parallel","1"])]:
    try:run_kdf(name,args)
    except Exception as e:emit("EVENT",{"kind":"profile-failure","profile":name,"error":type(e).__name__,"detail":str(e) if isinstance(e,RuntimeError) else None});failed.append(name)
sys.exit(1 if failed else 0)

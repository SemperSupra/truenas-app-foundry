import json,os,pathlib,re,subprocess,time
def emit(kind,obj): print("FDY_MULTI "+kind+" "+json.dumps(obj,separators=(",",":"),sort_keys=True),flush=True)
def rows(p):
    try:
        d={}
        for l in pathlib.Path(p).read_text().splitlines():
            x=l.split()
            if len(x)>1 and re.fullmatch(r"[a-zA-Z0-9_]+",x[0]) and all(v.isdigit() for v in x[1:]):d[x[0]]=list(map(int,x[1:]))
        return d
    except (OSError,ValueError):return None
def processes():
    names={"smbd","nfsd","rpc.mountd","iscsid","iscsi_ttx","iscsi_trx","kcryptd","dmcrypt_write","fio","python3"}
    out={}
    for p in pathlib.Path("/proc").iterdir():
        if not p.name.isdigit():continue
        try:
            name=(p/"comm").read_text().strip()
            if name not in names:continue
            a=(p/"stat").read_text().rsplit(")",1)[1].split()
            x=out.setdefault(name,{"count":0,"cpu_ticks_lifetime":0,"rss_pages":0,"threads":0,"fd_count":0,"read_bytes_lifetime":0,"write_bytes_lifetime":0,"io_available":0})
            x["count"]+=1;x["cpu_ticks_lifetime"]+=int(a[11])+int(a[12]);x["rss_pages"]+=max(0,int(a[21]));x["threads"]+=int(a[17])
            try:x["fd_count"]+=len(list((p/"fd").iterdir()))
            except OSError:pass
            try:
                io=dict(l.split(":") for l in (p/"io").read_text().splitlines());x["read_bytes_lifetime"]+=int(io["read_bytes"]);x["write_bytes_lifetime"]+=int(io["write_bytes"]);x["io_available"]+=1
            except (OSError,KeyError,ValueError):pass
        except (OSError,ValueError,IndexError):continue
    return out
def snap(role,mode,nic,devs,work,scenario,point):
    d={"role":role,"scenario":scenario,"point":point,"mono_ns":time.monotonic_ns(),"cpu":rows("/proc/stat"),"mem_kib":{},"psi":{},"processes":processes(),"page_size":os.sysconf("SC_PAGE_SIZE"),"tick_hz":os.sysconf("SC_CLK_TCK")}
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        p=line.split()
        if p[0].rstrip(":") in {"MemTotal","MemAvailable","Cached","Dirty","Writeback","Slab","SwapFree","SwapTotal"}:d["mem_kib"][p[0].rstrip(":")]=int(p[1])
    for key in ("cpu","memory","io"):
        try:d["psi"][key]={l.split()[0]:{k:float(v) for k,v in (p.split("=") for p in l.split()[1:])} for l in pathlib.Path("/proc/pressure",key).read_text().splitlines()}
        except (OSError,ValueError):d["psi"][key]=None
    p=pathlib.Path("/sys/class/net")/nic/"statistics"
    d["net"]={k:int((p/k).read_text()) for k in ("rx_bytes","tx_bytes","rx_packets","tx_packets","rx_dropped","tx_dropped")}
    d["diskstat"]={}
    for device in devs:
        if device=="-":continue
        try:d["diskstat"][pathlib.Path(device).name]=[int(x) for x in (pathlib.Path("/sys/class/block")/pathlib.Path(device).resolve().name/"stat").read_text().split()]
        except OSError:pass
    if mode=="nfs":
        d["rpc"]=rows("/proc/net/rpc/"+("nfsd" if role=="server" else "nfs"))
        if role=="server":
            try:d["nfs_thread_pool"]=[[int(x) for x in l.split()] for l in pathlib.Path("/proc/fs/nfsd/pool_stats").read_text().splitlines() if l and not l.startswith("#")]
            except (OSError,ValueError):d["nfs_thread_pool"]=None
        else:
            d["mountstats"]={}
            try:
                active=False
                for l in pathlib.Path("/proc/self/mountstats").read_text().splitlines():
                    if l.startswith("device "):active=(" mounted on "+str(pathlib.Path(work)/"data")+" ") in l
                    if active:
                        p=l.strip().split()
                        if p and p[0].endswith(":") and p[0][:-1] in {"READ","WRITE","COMMIT","LOCK","OPEN","CLOSE","ACCESS","GETATTR","events","bytes"} and all(x.isdigit() for x in p[1:]):d["mountstats"][p[0][:-1]]=list(map(int,p[1:]))
            except OSError:pass
    elif mode=="smb":
        if role=="server":
            try:
                p=subprocess.run(["smbstatus","--json","--configfile="+str(pathlib.Path(work)/"smb.conf")],capture_output=True,timeout=4)
                x=json.loads(p.stdout);d["smb_status"]={k:len(x[k]) for k in ("sessions","tcons","open_files","byte_range_locks","notifies") if isinstance(x.get(k),(list,dict))}
            except (OSError,ValueError,subprocess.TimeoutExpired):d["smb_status"]=None
        else:
            try:d["cifs_counts"]={k:int(v) for k,v in re.findall(r"^([A-Za-z][A-Za-z0-9 _-]{0,40}):\s+([0-9]+)\s*$",pathlib.Path("/proc/fs/cifs/Stats").read_text(),re.M)}
            except OSError:d["cifs_counts"]=None
    else:
        if role=="server":
            d["lio_statistics"]={}
            for b in pathlib.Path("/sys/kernel/config/target/core").glob("iblock_*/fdy_multi_*/statistics"):
                for f in b.glob("*/*"):
                    if f.name not in {"num_cmds","read_mbytes","write_mbytes","resets","in_cmds","out_cmds","read_bytes","write_bytes"}:continue
                    try:d["lio_statistics"][b.parent.name+"/"+f.parent.name+"/"+f.name]=int(f.read_text().strip())
                    except (OSError,ValueError):pass
        else:
            try:
                p=subprocess.run(["iscsiadm","-m","session","--stats"],capture_output=True,text=True,timeout=5)
                d["iscsi_stats"]={"exit":p.returncode,"counts":{k:int(v) for k,v in re.findall(r"^\s*([a-zA-Z][a-zA-Z0-9_]{0,40}):\s*([0-9]+)\s*$",p.stdout,re.M)}}
            except (OSError,ValueError,subprocess.TimeoutExpired):d["iscsi_stats"]=None
    try:d["kernel_lock_count"]=len(pathlib.Path("/proc/locks").read_text().splitlines())
    except OSError:d["kernel_lock_count"]=None
    emit("METRIC",d)

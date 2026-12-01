import json,os,pathlib,re,subprocess,sys,time,threading,xml.etree.ElementTree as ET
mode,dev,work=sys.argv[1:]
w=pathlib.Path(work)
def emit(kind,obj): print("FDY_CONF "+kind+" "+json.dumps(obj,separators=(",",":"),sort_keys=True),flush=True)
def numeric_rows(p):
    try:
        d={}
        for l in pathlib.Path(p).read_text().splitlines():
            parts=l.split()
            if parts and re.fullmatch(r"[a-zA-Z0-9_]+",parts[0]) and all(x.isdigit() for x in parts[1:]) and len(parts)>1:
                d[parts[0]]=list(map(int,parts[1:]))
        return d
    except (OSError,ValueError): return None
def process_counts():
    groups={}
    allowed={"smbd","smbtorture","smbclient","nfsd","rpc.mountd","iscsi-test-cu","iscsid","iscsi_ttx","iscsi_trx","targetcli","kcryptd","dmcrypt_write","python3"}
    for p in pathlib.Path("/proc").iterdir():
        if not p.name.isdigit():continue
        try:
            name=(p/"comm").read_text().strip()
            if name not in allowed:continue
            raw=(p/"stat").read_text().rsplit(")",1)[1].split()
            x=groups.setdefault(name,{"processes":0,"cpu_ticks_lifetime":0,"rss_pages":0,"threads":0,"fd_count":0,"read_bytes_lifetime":0,"write_bytes_lifetime":0,"io_available_processes":0})
            x["processes"]+=1;x["cpu_ticks_lifetime"]+=int(raw[11])+int(raw[12]);x["rss_pages"]+=max(0,int(raw[21]));x["threads"]+=int(raw[17])
            try:x["fd_count"]+=len(list((p/"fd").iterdir()))
            except OSError:pass
            try:
                io=dict(l.split(":") for l in (p/"io").read_text().splitlines())
                x["read_bytes_lifetime"]+=int(io["read_bytes"]);x["write_bytes_lifetime"]+=int(io["write_bytes"]);x["io_available_processes"]+=1
            except (OSError,KeyError,ValueError):pass
        except (OSError,ValueError,IndexError):continue
    return groups
def snap(suite,point):
    d={"suite":suite,"point":point,"mono_ns":time.monotonic_ns(),"cpu":numeric_rows("/proc/stat"),"mem_kib":{},"psi":{},"processes":process_counts(),"page_size":os.sysconf("SC_PAGE_SIZE"),"tick_hz":os.sysconf("SC_CLK_TCK")}
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        p=line.split()
        if p[0].rstrip(":") in {"MemTotal","MemAvailable","Cached","Dirty","Writeback","Slab","SReclaimable","SwapFree","SwapTotal"}:d["mem_kib"][p[0].rstrip(":")]=int(p[1])
    for key in ("cpu","memory","io"):
        try:d["psi"][key]={l.split()[0]:{k:float(v) for k,v in (p.split("=") for p in l.split()[1:])} for l in pathlib.Path("/proc/pressure",key).read_text().splitlines()}
        except (OSError,ValueError):d["psi"][key]=None
    try:d["dm_diskstat"]=[int(x) for x in (pathlib.Path("/sys/class/block")/pathlib.Path(dev).resolve().name/"stat").read_text().split()]
    except OSError:d["dm_diskstat"]=None
    if mode=="nfs":
        d["rpc_server"]=numeric_rows("/proc/net/rpc/nfsd")
        d["rpc_client"]=numeric_rows("/proc/net/rpc/nfs")
        try:d["nfs_thread_pool"]=[[int(x) for x in l.split()] for l in pathlib.Path("/proc/fs/nfsd/pool_stats").read_text().splitlines() if l and not l.startswith("#")]
        except (OSError,ValueError):d["nfs_thread_pool"]=None
    elif mode=="smb":
        try:
            p=subprocess.run(["smbstatus","--json","--configfile="+str(w/"smb.conf")],capture_output=True,timeout=4)
            x=json.loads(p.stdout)
            d["smb_status"]={k:len(x[k]) for k in ("sessions","tcons","open_files","byte_range_locks","notifies") if isinstance(x.get(k),(list,dict))}
        except (OSError,ValueError,subprocess.TimeoutExpired):d["smb_status"]=None
        try:
            p=subprocess.run(["smbstatus","--profile","--configfile="+str(w/"smb.conf")],capture_output=True,text=True,timeout=4)
            d["smb_profile"]={"exit":p.returncode,"numeric":{k:int(v) for k,v in re.findall(r"^([a-zA-Z0-9_]+)\s*:\s*([0-9]+)\s*$",p.stdout,re.M)}}
        except (OSError,ValueError,subprocess.TimeoutExpired):d["smb_profile"]=None
    else:
        d["lio_statistics"]={}
        for b in pathlib.Path("/sys/kernel/config/target/core").glob("iblock_*/fdy_suite/statistics"):
            for f in b.glob("*/*"):
                if f.name not in {"num_cmds","read_mbytes","write_mbytes","resets","in_cmds","out_cmds","read_bytes","write_bytes"}:continue
                try:d["lio_statistics"][f.parent.name+"/"+f.name]=int(f.read_text().strip())
                except (OSError,ValueError):pass
    emit("METRIC",d)
def suite(name,cmd,env=None,parser=None,limit=150,cwd=None):
    snap(name,"before")
    stop=threading.Event()
    def sample():
        while not stop.wait(3):snap(name,"during")
    th=threading.Thread(target=sample,daemon=True);th.start()
    start=time.monotonic_ns();rc=None;summary={}
    try:
        p=subprocess.run(cmd,cwd=cwd if cwd is not None else w,env=env,capture_output=True,timeout=limit)
        rc=p.returncode
        summary=parser(p) if parser else {}
    except subprocess.TimeoutExpired:summary={"timeout":True}
    except (OSError,ValueError,KeyError,ET.ParseError) as e:summary={"error_class":type(e).__name__}
    finally:stop.set();th.join(timeout=10);snap(name,"after")
    ok=rc==0 and summary.get("passed",0)>0 and summary.get("failed",0)==0 and not summary.get("error_class") and not summary.get("timeout")
    emit("EVENT",{"kind":"suite","suite":name,"exit":rc,"elapsed_ns":time.monotonic_ns()-start,"classification":"EXECUTED_PASSED" if ok else "EXECUTED_FAILED_OR_UNCLASSIFIED",**summary})
    return ok
def smbparse(p):
    lines=p.stdout.decode(errors="replace").splitlines()
    # Subunit statuses are explicit; no credit for a zero-case command.
    c={k:sum(l.startswith(k+": ") for l in lines) for k in ("success","failure","error","skip","xfail","uxsuccess")}
    # Bounded upstream case names, no raw test output or credentials.
    cases=[]
    for l in lines:
        m=re.fullmatch(r"(failure|error|skip|uxsuccess): ([A-Za-z0-9_.-]{1,180})(?: \[)?",l)
        if m and len(cases)<128:cases.append({"status":m[1],"case":m[2]})
    return {"passed":c["success"],"failed":c["failure"]+c["error"]+c["uxsuccess"],"skipped":c["skip"],"expected_failures":c["xfail"],"format":"subunit","nonpassing_case_names":cases}
def nfsparse(p):
    # The upstream launcher writes JSON only after execution; report missing
    # output separately from launch errors, retaining subprocess exit status.
    lines=p.stdout.decode(errors="replace").splitlines()
    report=w/"pynfs.json"
    if not report.is_file():
        diag=p.stderr.decode(errors="replace")+"\n"+"\n".join(lines)
        labels={"module-not-found":"ModuleNotFoundError","import-error":"ImportError","unknown-code-or-flag":"Unknown code or flag","initialization-failed":"Initialization failed","permission-denied":"Permission denied","connection-refused":"Connection refused","traceback":"Traceback (most recent call last)"}
        return {"error_class":"MissingSuiteReport","diagnostic_classes":[k for k,v in labels.items() if v in diag],"failed":0,"passed":0}
    data=json.loads(report.read_text())
    # Exact upstream terminal aggregate, not a count of arbitrary PASS words.
    matches=[re.fullmatch(r"Of those: (\d+) Skipped, (\d+) Failed, (\d+) Warned, (\d+) Passed",l.strip()) for l in lines]
    matches=[m for m in matches if m]
    if len(matches)!=1:
        return {"error_class":"MissingOrAmbiguousSummary","passed":0,"failed":0}
    skipped,failures,warned,passed=map(int,matches[0].groups())
    if failures!=int(data["failures"]):
        return {"error_class":"ReportSummaryMismatch","passed":0,"failed":failures,"suite_reported_failures":int(data["failures"])}
    # Explicit case codes from the pinned v4.1 suite: there is no "lock" flag.
    # Require each selected case to actually pass, not just dependencies.
    required={"OPEN1","OPEN2","CSID1","CSID2"}
    seen={code:[] for code in required}
    # Upstream verbose execution emits each result as well as printresults().
    # Only the terminal block, delimited by the last two 50-star separators
    # before the unique aggregate, is the authoritative per-code summary.
    summary_index=next(i for i,line in enumerate(lines) if re.fullmatch(r"Of those: (\d+) Skipped, (\d+) Failed, (\d+) Warned, (\d+) Passed",line.strip()))
    bounds=[i for i,line in enumerate(lines[:summary_index]) if line.strip()=="*"*50]
    if len(bounds)<2:
        return {"error_class":"MissingTerminalCaseBlock","passed":0,"failed":failures}
    for line in lines[bounds[-2]+1:bounds[-1]]:
        m=re.fullmatch(r"(OPEN1|OPEN2|CSID1|CSID2)\s+.+?\s+:\s+(PASS|FAIL|WARN|NOTSUPP|SKIP|OMIT|NOTRUN)\s*",line)
        if m:seen[m.group(1)].append(m.group(2))
    selected_ok=all(status==["PASS"] for status in seen.values())
    cleanup_warning=any("WARNING: could not clean testdir" in line for line in lines)
    interrupted=any("Tests interrupted!" in line for line in lines)
    if not selected_ok or cleanup_warning or interrupted:
        return {"error_class":"SelectedCaseOrCleanupUnproven","passed":passed,"failed":failures,"warned":warned,"skipped":skipped,"selected_cases":seen,"cleanup_warning":cleanup_warning,"interrupted":interrupted}
    bad=[t["code"] for t in data.get("testcase",[]) if "failure" in t and isinstance(t.get("code"),str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",t["code"])][:128]
    return {"passed":passed,"failed":failures,"warned":warned,"skipped":skipped,"suite_reported_tests":data["tests"],"suite_reported_skips":data["skipped"],"nonpassing_case_names":bad,"selected_cases":seen,"format":"pynfs-json-plus-terminal-summary",**({"error_class":"SuiteWarningsRequireReview"} if warned else {})}
def iscparse(p):
    x=ET.parse(w/"CUnitAutomated-Results.xml").getroot()
    passed=len(x.findall(".//CUNIT_RUN_TEST_SUCCESS"));failed=len(x.findall(".//CUNIT_RUN_TEST_FAILURE"))
    return {"passed":passed,"failed":failed,"format":"cunit-xml"}
results=[]
if mode=="smb":
    for name in ("smb2.lock","smb2.lease","smb2.durable-open"):
        results.append(suite(name,["smbtorture","//127.0.0.1/fixture","-U","fixture%fixture-public-pass","--option=client smb encrypt=required","--format=subunit",name],parser=smbparse,limit=160))
elif mode=="nfs":
    # Upstream test client, AUTH_SYS in isolated fixture only.
    results.append(suite("pynfs-v4.1-lock-open",[sys.executable,str(w/"pynfs/nfs4.1/testserver.py"),"127.0.0.1:/","--minorversion=1","--maketree","--rundeps","--showpass","--jsonout="+str(w/"pynfs.json"),"OPEN1","OPEN2","CSID1","CSID2"],parser=nfsparse,limit=360,cwd=w/"pynfs/nfs4.1"))
else:
    env=dict(os.environ,LIBISCSI_CHAP_USERNAME="fixture",LIBISCSI_CHAP_PASSWORD="fixture-public-pass")
    for name in ("SCSI.Inquiry","SCSI.ReadCapacity10","SCSI.Read10"):
        f=w/"CUnitAutomated-Results.xml"
        if f.exists():f.unlink()
        results.append(suite(name,["iscsi-test-cu","--xml","--initiator-name=iqn.2026-01.example.fixture:client","--initiator-name-2=iqn.2026-01.example.fixture:client2","--test="+name,"iscsi://127.0.0.1/iqn.2026-01.example.fixture:suite/0"],env=env,parser=iscparse,limit=120))
sys.exit(0 if results and all(results) else 1)

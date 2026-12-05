#!/usr/bin/env python3
"""Public synthetic LUKS2 metadata visibility and detached-header recovery contrast.
Never operates on preexisting media. No hidden-volume or deniability claim.
"""
import hashlib,json,os,pathlib,re,shutil,subprocess as sp,sys,tempfile
os.umask(0o077)
def need(ok,msg):
    if not ok:raise ValueError(msg)
def cmd(*a,check=True,timeout=60):
    p=sp.run(a,text=True,capture_output=True,timeout=timeout)
    if check and p.returncode:raise RuntimeError("command refused: "+a[0]+" "+(a[1] if len(a)>1 else ""))
    return p
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
arm=sys.argv[1];out=pathlib.Path(sys.argv[2]).resolve();rt=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
need(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","disposable runner only")
run=os.environ["GITHUB_RUN_ID"];need(re.fullmatch(r"[0-9]+",run),"run identity")
need(arm in ("attached","detached") and out.parent==rt and out.name=="privacy-luks.json" and not out.exists(),"fixture scope")
r={"schema":1,"arm":arm,"scope":"synthetic LUKS2 data/header visibility; not hidden volume, forensic deniability or physical media",
   "cryptsetup":cmd("cryptsetup","--version").stdout.strip(),"source":os.environ["FIXTURE_SOURCE_SHA"],"repetitions":[]}
def trial(i):
    w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-privacy-luks-",dir=rt))
    data=w/"source.raw";header=w/"header.bin";key=w/"key";wrong=w/"wrong"
    mapper="fdy-privacy-"+run+"-"+str(i);mp=pathlib.Path("/dev/mapper",mapper)
    rec={"repeat":i,"checks":{},"cleanup":False,"result":"FAIL"}
    r["repetitions"].append(rec)
    loop=None;opened=False;phase="prepare"
    try:
        with data.open("xb") as f:f.truncate(64*1024**2)
        key.write_bytes(os.urandom(32));wrong.write_bytes(os.urandom(32))
        need(not mp.exists(),"preexisting mapper")
        def attach(ro=False):
            args=["losetup","--find","--show"]
            if ro:args.append("--read-only")
            p=cmd(*args,str(data)).stdout.strip()
            need(re.fullmatch(r"/dev/loop[0-9]+",p),"owned loop")
            need(cmd("losetup","--noheadings","--output","BACK-FILE",p).stdout.strip()==str(data),"loop binding")
            return p
        loop=attach()
        hargs=["--header",str(header)] if arm=="detached" else []
        phase="initialize_only_fresh_fixture"
        # Fixture-only KDF parameters and high-entropy random synthetic key;
        # not a password-strength or product KDF recommendation.
        cmd("cryptsetup","luksFormat","--type","luks2","--batch-mode","--pbkdf","pbkdf2","--pbkdf-force-iterations","10000","--label","fixture-public-test",*hargs,"--key-file",str(key),loop)
        uuid=cmd("cryptsetup","luksUUID",*hargs,loop).stdout.strip()
        need(re.fullmatch(r"[a-f0-9-]{36}",uuid),"format identity")
        cmd("cryptsetup","open","--type","luks2",*hargs,"--key-file",str(key),loop,mapper);opened=True
        payload=b"public synthetic metadata privacy witness"+b"\x00"*4057
        with mp.open("r+b",buffering=0) as f:
            f.write(payload);os.fsync(f.fileno())
        cmd("cryptsetup","close",mapper);opened=False
        cmd("losetup","-d",loop);loop=None
        before=sha(data);header_before=sha(header) if arm=="detached" else None
        phase="unauthenticated_metadata_observation"
        # Only record visibility, not identifiers or raw header content.
        typ=cmd("blkid","-p","-s","TYPE","-o","value",str(data),check=False)
        recognizable=cmd("cryptsetup","isLuks",str(data),check=False).returncode==0
        dump=cmd("cryptsetup","luksDump",str(data),check=False)
        rec["data_only"]={"is_luks":recognizable,"blkid_crypto_luks":typ.returncode==0 and typ.stdout.strip()=="crypto_LUKS",
                          "metadata_readable":dump.returncode==0,"uuid_visible":uuid in dump.stdout,"label_visible":"fixture-public-test" in dump.stdout}
        if arm=="attached":
            need(all(rec["data_only"].values()),"attached metadata contrast")
        else:
            need(not any(rec["data_only"].values()),"detached data-only metadata contrast")
            h=cmd("cryptsetup","luksDump",str(header))
            need(uuid in h.stdout and "fixture-public-test" in h.stdout,"detached header metadata visibility")
            rec["header_only"]={"metadata_readable":True,"uuid_visible":True,"label_visible":True}
        rec["checks"]["metadata_observation_without_key"]=True
        loop=attach(ro=True)
        need(cmd("blockdev","--getro",loop).stdout.strip()=="1","readonly input")
        phase="key_and_header_admission"
        if arm=="detached":
            denied=cmd("cryptsetup","open","--readonly","--type","luks2","--key-file",str(key),loop,mapper,check=False)
            need(denied.returncode!=0 and not mp.exists(),"missing header not refused")
            rec["checks"]["missing_header_refused"]=True
        denied=cmd("cryptsetup","open","--readonly","--type","luks2",*hargs,"--key-file",str(wrong),loop,mapper,check=False)
        need(denied.returncode!=0 and not mp.exists(),"wrong key not refused")
        rec["checks"]["wrong_key_refused"]=True
        cmd("cryptsetup","open","--readonly","--type","luks2",*hargs,"--key-file",str(key),loop,mapper);opened=True
        need(cmd("blockdev","--getro",str(mp)).stdout.strip()=="1","readonly mapping")
        with mp.open("rb",buffering=0) as f:need(f.read(len(payload))==payload,"exact payload")
        rec["checks"]["correct_readonly_recovery_exact_payload"]=True
        cmd("cryptsetup","close",mapper);opened=False
        cmd("losetup","-d",loop);loop=None
        need(sha(data)==before and (arm=="attached" or sha(header)==header_before),"original bytes changed")
        rec["checks"]["data_and_header_bytes_preserved"]=True
        rec["result"]="PASS"
    except Exception as e:
        rec["failure"]={"phase":phase,"category":type(e).__name__}
        if type(e) is ValueError:rec["failure"]["label"]=str(e)[:120]
    finally:
        clean=True
        if opened:
            clean=cmd("cryptsetup","close",mapper,check=False).returncode==0 and clean
        if loop is not None:
            clean=cmd("losetup","-d",loop,check=False).returncode==0 and clean
        clean=clean and not mp.exists() and not cmd("losetup","-j",str(data)).stdout.strip()
        if clean:shutil.rmtree(w)
        rec["cleanup"]=bool(clean and not w.exists())
        if not rec["cleanup"]:rec["result"]="FAIL"
try:
    for i in (1,2):trial(i)
    r["result"]="PASS" if len(r["repetitions"])==2 and all(x["result"]=="PASS" and x["cleanup"] for x in r["repetitions"]) else "FAIL"
finally:
    out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644)
    print(json.dumps(r,sort_keys=True),flush=True)
sys.exit(0 if r.get("result")=="PASS" else 1)

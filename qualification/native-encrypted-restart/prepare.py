#!/usr/bin/env python3
"""Derive a run-owned public fixture from the already verified GHCR SYSTEM."""
import hashlib,json,os,pathlib,re,shutil,subprocess,sys,tempfile
def need(v,label):
    if not v: raise RuntimeError(label)
def run(*a,**kw): return subprocess.run(a,check=True,**kw)
def out(*a): return subprocess.check_output(a,text=True).strip()
def sha(p):
    with p.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
here=pathlib.Path(__file__).resolve().parent
src,d=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:])
nonce="fdy"+os.environ["GITHUB_RUN_ID"]
need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and re.fullmatch(r"fdy[0-9]+",nonce),"public runner")
need(src.parent==d.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve() and not d.exists(),"run-owned directories")
d.mkdir(mode=0o700)
base=src/"v1/system.qcow2"
base_sha="dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b"
need(sha(base)==base_sha,"base pin")
spec=json.loads((src/"fixture-retained.json").read_text())
for name in ("config","datab"):
    shutil.copyfile(src/(name+".raw"),d/(name+".raw"))
    need(sha(d/(name+".raw"))==spec[name]["sha256"],"sentinel identity")
with tempfile.TemporaryDirectory(prefix="native-crypto-",dir=d.parent) as tmp:
    w=pathlib.Path(tmp)
    raw=d/"dataa.raw"
    with raw.open("xb") as f: f.truncate(64*1024*1024)
    key=w/"key"
    key.write_bytes(hashlib.sha256(("public-fixture-key:"+nonce).encode()).hexdigest().encode())
    key.chmod(0o600)
    payload=w/"payload"; payload.mkdir()
    (payload/"payload.txt").write_bytes(b"public synthetic native retained storage\n")
    loop=out("sudo","losetup","--find","--show",str(raw))
    need(re.fullmatch(r"/dev/loop[0-9]+",loop),"owned loop")
    mapper="fdy-native-"+os.environ["GITHUB_RUN_ID"]
    opened=False
    try:
        need(not pathlib.Path("/dev/mapper",mapper).exists(),"foreign mapper")
        run("sudo","cryptsetup","luksFormat","--type","luks2","--batch-mode","--pbkdf","pbkdf2","--pbkdf-force-iterations","10000","--key-file",str(key),loop)
        uuid=out("sudo","cryptsetup","luksUUID",loop)
        need(re.fullmatch(r"[a-f0-9-]{36}",uuid),"LUKS UUID")
        run("sudo","cryptsetup","open","--type","luks2","--key-file",str(key),loop,mapper)
        opened=True
        run("sudo","mkfs.ext4","-q","-F","-d",str(payload),"/dev/mapper/"+mapper)
        run("sync")
    finally:
        try:
            if opened: run("sudo","cryptsetup","close",mapper)
        finally:
            run("sudo","losetup","-d",loop)
            key.unlink(missing_ok=True)
    spec["dataa"]={"size":raw.stat().st_size,"sha256":sha(raw)}
    (d/"fixture-retained.json").write_text(json.dumps(spec,sort_keys=True)+"\n")
    (d/"fixture-nonce").write_text(nonce+"\n")
    (d/"base.sha256").write_text(base_sha+"\n")
    shutil.copyfile(src/"v1/packages.tsv",d/"package-versions.txt")
    (w/"retained.tsv").write_text("".join(f"{n} {v['size']} {v['sha256']}\n" for n,v in spec.items()))
    (w/"nonce").write_text(nonce+"\n")
    (w/"uuid").write_text(uuid+"\n")
    guest=w/"guest.raw"; root=w/"root.ext4"
    run("qemu-img","convert","-f","qcow2","-O","raw",str(base),str(guest))
    p=json.loads(out("sfdisk","--json",str(guest)))["partitiontable"]
    need(p["label"]=="gpt" and p["sectorsize"]==512 and len(p["partitions"])==2 and p["partitions"][1]["start"]==133120 and p["partitions"][1]["size"]==3145728,"pinned partition layout")
    run("dd","if="+str(guest),"of="+str(root),"bs=1M","skip=65","count=1536","iflag=fullblock","conv=sparse","status=none")
    def put(local,remote,mode):
        # Paths are fixed/runner-owned; independent debugfs readback proves each replacement.
        run("debugfs","-w","-R","rm "+remote,str(root),stdout=subprocess.DEVNULL)
        run("debugfs","-w","-R","write "+str(local)+" "+remote,str(root),stdout=subprocess.DEVNULL)
        run("debugfs","-w","-R","set_inode_field "+remote+" mode "+mode,str(root),stdout=subprocess.DEVNULL)
        readback=subprocess.check_output(["debugfs","-R","cat "+remote,str(root)])
        need(readback==local.read_bytes(),"offline content readback")
    put(here/"guest.sh","/usr/local/sbin/fdy-observe","0100755")
    put(w/"retained.tsv","/etc/fdy-fixture-retained.tsv","0100644")
    put(w/"nonce","/etc/fdy-fixture-nonce","0100644")
    # New path: no prior file to remove.
    run("debugfs","-w","-R","write "+str(w/"uuid")+" /etc/fdy-fixture-luks-uuid",str(root),stdout=subprocess.DEVNULL)
    need(subprocess.check_output(["debugfs","-R","cat /etc/fdy-fixture-luks-uuid",str(root)])==(w/"uuid").read_bytes(),"UUID readback")
    run("e2fsck","-fn",str(root))
    run("dd","if="+str(root),"of="+str(guest),"bs=1M","seek=65","iflag=fullblock","conv=notrunc","status=none")
    run("qemu-img","convert","-f","raw","-O","qcow2",str(guest),str(d/"system.qcow2"))
    run("qemu-img","check",str(d/"system.qcow2"))
    info=json.loads(out("qemu-img","info","--output=json",str(d/"system.qcow2")))
    need(info["format"]=="qcow2" and info["virtual-size"]==6*1024**3 and not info.get("backing-filename"),"standalone derived system")
need(sha(base)==base_sha,"original SYSTEM unchanged")
derived=sha(d/"system.qcow2")
(d/"system.sha256").write_text(derived+"\n")
(d/"derivation.json").write_text(json.dumps({"scope":"public synthetic LUKS2 retained zvol, not product","base_sha256":base_sha,"derived_system_sha256":derived,"guest_observer_sha256":sha(here/"guest.sh"),"retained":spec,"original_unchanged":True},indent=2)+"\n")

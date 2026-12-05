#!/usr/bin/python3
"""Runs only on the newly installed disposable Proxmox guest; all disks synthetic."""
import hashlib,json,os,pathlib,re,socket,subprocess as sp,time
nonce=pathlib.Path("/etc/hostname").read_text().strip()
assert re.fullmatch(r"fdy-pve-[0-9]+",nonce)
serial=open("/dev/ttyS0","w",buffering=1)
r={"schema":1,"scope":"disposable vendor-installed PVE with synthetic OCI disk import; no independent persistent DATA lifecycle or physical guard","checks":[],"slots":{},"cleanup":False,"result":"FAIL"}
phase="initial";created=False;mount=None;node=None;vmid="100";name=nonce+"-guest"
def mark(p):
    global phase
    phase=p
    print("FDY_PVE_PHASE "+nonce+" "+p,file=serial,flush=True)
def need(ok,label):
    if not ok:raise ValueError(label)
def cmd(*a,timeout=60,check=True):
    p=sp.run(a,text=True,capture_output=True,timeout=timeout)
    if check and p.returncode:raise RuntimeError("native command refused: "+a[0]+" "+(a[1] if len(a)>1 else ""))
    return p.stdout.strip() if check else p.returncode
def pve(*a):
    return json.loads(cmd("pvesh","get",*a,"--output-format","json"))
def wait(fn,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        x=fn()
        if x:return x
        time.sleep(2)
    raise TimeoutError("bounded observation unavailable")
def sha(p):
    with open(p,"rb") as f:return "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()
def inventory():return pve("/nodes/"+node+"/qemu")
def config():return pve("/nodes/"+node+"/qemu/"+vmid+"/config")
def exact():
    c=config()
    need(c.get("name")==name,"owned VM binding")
    return c
def stopped():return pve("/nodes/"+node+"/qemu/"+vmid+"/status/current").get("status")=="stopped"
def retire(force=False):
    if not any(str(x["vmid"])==vmid for x in inventory()):return
    exact()
    if not stopped():
        need(force,"unretired VM")
        cmd("qm","stop",vmid,timeout=120)
    need(stopped(),"stop readback")
    cmd("qm","destroy",vmid,"--purge","1",timeout=120)
    need(not inventory(),"native inventory residue")
def compare(k,path,fmt,vol):
    dst=cmd("pvesm","path",vol)
    need(dst.startswith("/dev/") or dst.startswith("/var/lib/vz/"),"owned volume path")
    data=json.loads(cmd("qemu-img","info","-f","raw","--output=json",dst))
    need(data["virtual-size"]==spec[k]["size"],"native disk size")
    cmd("qemu-img","compare","-f",fmt,"-F","raw",str(path),dst,timeout=180)
try:
    mark("pve_management_admission")
    need(os.geteuid()==0,"root only")
    node=cmd("hostname","-s")
    need(node==nonce,"exact installed node")
    for service in ("pve-cluster","pvedaemon","pveproxy"):
        wait(lambda:cmd("systemctl","is-active","--quiet",service,check=False)==0,120)
    version=pve("/version")
    need(str(version.get("version","")).startswith("9.3"),"exact 9.3 vendor train")
    nodes=pve("/nodes")
    need(len(nodes)==1 and nodes[0]["node"]==node,"single disposable node")
    need(not inventory(),"empty native VM inventory")
    r["version"]=version
    r["nested_kvm"]=pathlib.Path("/dev/kvm").is_char_device() and os.access("/dev/kvm",os.R_OK|os.W_OK)
    r["checks"].append("actual_pve_management_and_empty_inventory")
    mark("payload_admission")
    dev=cmd("blkid","-L","FDYPAYLOAD")
    need(re.fullmatch(r"/dev/sr[0-9]+",dev),"exact optical payload")
    need(cmd("blockdev","--getro",dev)=="1","read-only optical input")
    mount=pathlib.Path("/run/fdy-portable-payload");mount.mkdir(mode=0o700,exist_ok=False)
    cmd("mount","-o","ro,nosuid,nodev,noexec",dev,str(mount))
    manifest=json.loads((mount/"payload.json").read_text())
    need(manifest["registry_manifest"]=="sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4" and manifest["source_revision"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb","exact published release")
    spec=manifest["slots"]
    need(set(spec)=={"system","config","dataa","datab"},"slot set")
    need(spec["system"]["sha256"]=="sha256:dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b","pinned SYSTEM")
    need([spec[k]["size"] for k in ("system","config","dataa","datab")]==[6442450944,16777216,33554432,50331648],"exact slot sizes")
    for k in spec:
        p=mount/spec[k]["name"]
        need(p.parent==mount and p.is_file() and sha(p)==spec[k]["sha256"],"payload digest")
    r["checks"].append("immutable_ghcr_payload_and_retained_sentinels")
    mark("native_create")
    storage=[x for x in pve("/nodes/"+node+"/storage") if x.get("storage")=="local-lvm"]
    need(len(storage)==1 and storage[0].get("active")==1,"native local-lvm available")
    need(not pve("/nodes/"+node+"/storage/local-lvm/content"),"empty owned image storage")
    # Use one new VM in the isolated installer-created node only.
    created=True
    cmd("qm","create",vmid,"--name",name,"--machine","q35","--bios","ovmf","--memory","1536","--cores","2","--scsihw","virtio-scsi-pci","--serial0","socket","--vga","serial0","--onboot","0")
    c=exact();need(c.get("bios")=="ovmf" and c.get("scsihw")=="virtio-scsi-pci" and not any(re.fullmatch(r"net\d+",x) for x in c),"native profile")
    mark("native_import_and_binding")
    vols={}
    for i,k in enumerate(("system","config","dataa","datab")):
        path=mount/spec[k]["name"];fmt="qcow2" if k=="system" else "raw"
        cmd("qm","importdisk",vmid,str(path),"local-lvm","--format","raw",timeout=240)
        c=exact();unused=[x for x in c if re.fullmatch(r"unused\d+",x)]
        need(len(unused)==1,"one newly imported disk")
        vol=c[unused[0]].split(",")[0]
        need(re.fullmatch(r"local-lvm:vm-100-disk-[0-9]+",vol) and vol not in vols.values(),"owned imported volume")
        vols[k]=vol
        compare(k,path,fmt,vol)
        target="scsi"+str(i)
        cmd("qm","set",vmid,"--"+target,vol+(",ro=1" if k!="system" else ""))
        c=exact();need(c[target].split(",")[0]==vol and (("ro=1" in c[target].split(","))==(k!="system")),"exact native disk policy")
        need(not any(re.fullmatch(r"unused\d+",x) for x in c),"imported binding consumed")
        r["slots"][k]={"virtual_size":spec[k]["size"],"import_byte_parity":True,"readonly":k!="system"}
    cmd("qm","set",vmid,"--efidisk0","local-lvm:0,efitype=4m,pre-enrolled-keys=0","--boot","order=scsi0")
    c=exact();need(c.get("boot")=="order=scsi0" and "pre-enrolled-keys=0" in c.get("efidisk0",""),"explicit unsigned fixture boot profile")
    r["checks"].append("native_import_four_exact_disks_and_uefi_config")
    if r["nested_kvm"]:
        mark("native_start")
        cmd("qm","start",vmid,timeout=120)
        wait(lambda:pve("/nodes/"+node+"/qemu/"+vmid+"/status/current").get("status")=="running",30)
        mark("guest_locked_retained_oracle")
        s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.settimeout(4)
        s.connect("/run/qemu-server/"+vmid+".serial0")
        end=time.monotonic()+240;tail=b"";boot=None
        pattern=re.compile(rb"FDY_OCI fdy46445267839\.1 0\.0\.1-rdte\.46445267839\.1 ([a-f0-9-]{36}) RETAINED LOCKED")
        try:
            while time.monotonic()<end:
                try:b=s.recv(8192)
                except socket.timeout:continue
                if not b:break
                tail=(tail+b)[-262144:]
                m=pattern.search(tail)
                if m:boot=m[1].decode();break
        finally:s.close()
        need(boot,"guest oracle absent")
        r["boot_id"]=boot;r["checks"].append("actual_locked_retained_guest_boot")
        mark("native_graceful_stop")
        cmd("qm","shutdown",vmid,"--timeout","120","--forceStop","0",timeout=150)
        wait(stopped,30)
        r["checks"].append("native_graceful_stop")
    else:
        r["classification"]="NESTED_KVM_UNAVAILABLE_NO_BOOT"
    mark("retained_readback")
    for k in ("config","dataa","datab"):
        compare(k,mount/spec[k]["name"],"raw",vols[k]);r["slots"][k]["after_byte_parity"]=True
    need(all(sha(mount/spec[k]["name"])==spec[k]["sha256"] for k in spec),"immutable optical bytes")
    r["checks"].append("retained_bytes_and_original_payload_preserved")
    mark("native_retire")
    retire();created=False
    need(not pve("/nodes/"+node+"/storage/local-lvm/content"),"owned storage residue")
    r["checks"].append("all_owned_vm_and_imported_disks_retired")
    r["result"]="PASS" if r["nested_kvm"] else "OBSERVED_UNQUALIFIED"
except Exception as exc:
    r["failure"]={"phase":phase,"category":type(exc).__name__}
    if type(exc) is ValueError:r["failure"]["label"]=str(exc)[:160]
finally:
    clean=True
    if created:
        try:retire(force=True)
        except Exception:clean=False
    if mount is not None:
        try:cmd("umount",str(mount));mount.rmdir()
        except Exception:clean=False
    r["cleanup"]=clean
    if not clean:r["result"]="FAIL"
    print("FDY_PVE_RECEIPT "+nonce+" "+json.dumps(r,sort_keys=True),file=serial,flush=True)
    time.sleep(2)
    # Retire only the newly installed disposable outer VM.
    sp.run(["systemctl","poweroff","--no-block"],capture_output=True,timeout=20)

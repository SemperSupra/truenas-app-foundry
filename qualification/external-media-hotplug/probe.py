#!/usr/bin/env python3
"""Stock libvirt, public run-owned media only; offline fixture derivation + live attach."""
import hashlib,json,os,pathlib,re,shutil,subprocess as sp,sys,tempfile,time,uuid,xml.etree.ElementTree as E

def need(ok,msg):
    if not ok:raise ValueError(msg)
def cmd(*a,timeout=240):
    p=sp.run(a,text=True,capture_output=True,timeout=timeout)
    if p.returncode:raise RuntimeError("command refused: "+a[0]+" "+(a[3] if a[0]=="virsh" and len(a)>3 else ""))
    return p.stdout.strip()
def v(*a,timeout=60):return cmd("virsh","--connect","qemu:///system",*a,timeout=timeout)
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def wait(fn,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        x=fn()
        if x:return x
        time.sleep(1)
    raise TimeoutError("bounded observation absent")
def create_luks(p,key,payload,mapper,w):
    with p.open("xb") as f:f.truncate(64*1024**2)
    loop=cmd("losetup","--find","--show",str(p));need(re.fullmatch(r"/dev/loop[0-9]+",loop),"owned loop")
    opened=False
    try:
        need(not pathlib.Path("/dev/mapper",mapper).exists(),"preexisting mapper")
        cmd("cryptsetup","luksFormat","--type","luks2","--batch-mode","--pbkdf","pbkdf2","--pbkdf-force-iterations","10000","--key-file",str(key),loop)
        luks=cmd("cryptsetup","luksUUID",loop)
        cmd("cryptsetup","open","--type","luks2","--key-file",str(key),loop,mapper);opened=True
        d=w/(mapper+"-content");d.mkdir();(d/"payload").write_text(payload+"\n")
        cmd("mkfs.ext4","-q","-F","-d",str(d),"/dev/mapper/"+mapper)
        cmd("sync")
        return luks
    finally:
        try:
            if opened:cmd("cryptsetup","close",mapper)
        finally:cmd("losetup","-d",loop)
def put(root,local,remote,mode,replace=False):
    if replace:cmd("debugfs","-w","-R","rm "+remote,str(root))
    cmd("debugfs","-w","-R","write "+str(local)+" "+remote,str(root))
    cmd("debugfs","-w","-R","set_inode_field "+remote+" mode "+mode,str(root))
    need(sp.check_output(["debugfs","-R","cat "+remote,str(root)],stderr=sp.DEVNULL)==local.read_bytes(),"offline content readback")
def elem(p,t,text=None,**a):
    e=E.SubElement(p,t,a);e.text=text;return e
def disk(parent,p,dev,fmt,serial,ro,unit,boot=False):
    d=elem(parent,"disk",type="file",device="disk")
    elem(d,"driver",name="qemu",type=fmt)
    elem(d,"source",file=str(p));elem(d,"target",dev=dev,bus="scsi");elem(d,"serial",serial)
    if ro:elem(d,"readonly")
    if boot:elem(d,"boot",order="1")
    elem(d,"address",type="drive",controller="0",bus="0",target="0",unit=str(unit))
    return d
def main():
    src=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve();rt=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
    need(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","disposable runner only")
    run=os.environ["GITHUB_RUN_ID"];need(re.fullmatch(r"[0-9]+",run),"run identity")
    need(src.parent==out.parent==rt and src.name=="native-image" and out.name=="external-attach.json" and not out.exists(),"owned paths")
    registry=json.loads((src/"registry-replay.json").read_text())
    need(registry["versions"][0]["digest"]=="sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4","registry pin")
    base=src/"v1/system.qcow2";base_sha="dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b"
    need(sha(base)==base_sha,"base pin")
    w=pathlib.Path(tempfile.mkdtemp(prefix="fdy-attach-"+run+"-",dir="/var/lib/libvirt/images"));w.chmod(0o755)
    name="fdy-attach-"+run;ident=str(uuid.uuid5(uuid.NAMESPACE_URL,"public-attachment:"+name))
    nvram=pathlib.Path("/var/lib/libvirt/qemu/nvram")/(name+"_VARS.fd")
    r={"schema":1,"scope":"synthetic external LUKS2 partition and container file hotplug on stock libvirt; no real media, guest product, physical guard or native TrueNAS hotplug claim","source_manifest":registry["versions"][0]["digest"],"checks":[],"markers":[],"cleanup":False,"result":"FAIL"}
    serial=w/"serial.log";created=False;phase="prepare"
    try:
        need(not v("list","--all","--uuid").strip() and not nvram.exists(),"empty disposable inventory")
        key=w/"key";key.write_text("public-attachment-vector:fdy"+run);key.chmod(0o600)
        part_payload=w/"partition.luks";file_payload=w/"file.luks"
        luks_a=create_luks(part_payload,key,"public encrypted partition","fdy-pa-"+run,w)
        luks_b=create_luks(file_payload,key,"public encrypted file","fdy-fi-"+run,w)
        key.unlink()
        partuuid=str(uuid.uuid4());fsuuid=str(uuid.uuid4())
        a=w/"a.raw";b=w/"b.raw";dup=w/"duplicate.raw"
        for p in (a,b):
            with p.open("xb") as f:f.truncate(128*1024**2)
        cmd("sgdisk","--clear","--new=1:2048:+64M","--typecode=1:8300","--partition-guid=1:"+partuuid,str(a))
        cmd("dd","if="+str(part_payload),"of="+str(a),"bs=1M","seek=1","conv=notrunc","status=none")
        table=json.loads(cmd("sfdisk","--json",str(a)))["partitiontable"]
        need(table["label"]=="gpt" and table["sectorsize"]==512 and len(table["partitions"])==1 and table["partitions"][0]["start"]==2048 and table["partitions"][0]["size"]==131072 and table["partitions"][0]["uuid"].lower()==partuuid,"exact partition shape")
        tree=w/"outer";(tree/"containers").mkdir(parents=True)
        shutil.copyfile(file_payload,tree/"containers/volume.luks")
        os.symlink("volume.luks",tree/"containers/alias.luks")
        cmd("mkfs.ext4","-q","-F","-U",fsuuid,"-d",str(tree),str(b))
        shutil.copyfile(a,dup)
        sources={p:sha(p) for p in (a,b,dup)}
        for p in sources:p.chmod(0o644)
        spec=w/"spec";spec.write_text(" ".join((partuuid,luks_a,fsuuid,luks_b,sha(file_payload)))+"\n")
        nonce=w/"nonce";nonce.write_text("fdy"+run+"\n")
        phase="offline_system_derivation"
        guest=w/"guest.raw";root=w/"root.ext4";system=w/"system.qcow2";runtime=w/"runtime.qcow2"
        cmd("qemu-img","convert","-f","qcow2","-O","raw",str(base),str(guest))
        tab=json.loads(cmd("sfdisk","--json",str(guest)))["partitiontable"]
        need(tab["label"]=="gpt" and tab["sectorsize"]==512 and len(tab["partitions"])==2 and tab["partitions"][1]["start"]==133120 and tab["partitions"][1]["size"]==3145728,"pinned boot layout")
        cmd("dd","if="+str(guest),"of="+str(root),"bs=1M","skip=65","count=1536","iflag=fullblock","conv=sparse","status=none")
        put(root,pathlib.Path(__file__).with_name("guest.sh"),"/usr/local/sbin/fdy-observe","0100755",True)
        put(root,nonce,"/etc/fdy-fixture-nonce","0100644",True)
        put(root,spec,"/etc/fdy-attachment-spec","0100644")
        cmd("e2fsck","-fn",str(root))
        cmd("dd","if="+str(root),"of="+str(guest),"bs=1M","seek=65","iflag=fullblock","conv=notrunc","status=none")
        cmd("qemu-img","convert","-f","raw","-O","qcow2",str(guest),str(system));cmd("qemu-img","check",str(system))
        derived=sha(system);shutil.copyfile(system,runtime);runtime.chmod(0o644)
        guest.unlink();root.unlink()
        r["checks"].append("original_system_and_owned_external_sources_prepared")
        phase="native_define_start"
        d=E.Element("domain",type="kvm");elem(d,"name",name);elem(d,"uuid",ident);elem(d,"memory","1536",unit="MiB");elem(d,"vcpu","2")
        o=elem(d,"os");elem(o,"type","hvm",arch="x86_64",machine="q35")
        elem(o,"loader","/usr/share/OVMF/OVMF_CODE_4M.fd",readonly="yes",secure="no",type="pflash")
        elem(o,"nvram",str(nvram),template="/usr/share/OVMF/OVMF_VARS_4M.fd")
        elem(elem(d,"features"),"acpi")
        elem(d,"on_poweroff","destroy");elem(d,"on_reboot","destroy");elem(d,"on_crash","destroy")
        dev=elem(d,"devices");elem(dev,"emulator","/usr/bin/qemu-system-x86_64");elem(dev,"controller",type="scsi",model="virtio-scsi",index="0")
        disk(dev,runtime,"sda","qcow2","FDYSYSTEM",False,0,True)
        se=elem(dev,"serial",type="file");elem(se,"source",path=str(serial));elem(se,"target",type="isa-serial",port="0")
        elem(elem(dev,"video"),"model",type="none")
        x=w/"domain.xml";x.write_text(E.tostring(d,encoding="unicode"))
        created=True;v("define",str(x));need(v("domuuid",name)==ident,"owned domain");v("start",ident)
        k=json.loads(v("qemu-monitor-command",ident,'{"execute":"query-kvm"}'))["return"];need(k["present"] and k["enabled"],"actual KVM")
        r["checks"].append("native_kvm_started")
        prefix="FDY_ATTACH fdy"+run+" "
        def observe(label):
            def witness():
                if not serial.exists():return False
                lines=serial.read_text(errors="replace").splitlines()
                fail=[x for x in lines if x.startswith(prefix+"FAIL_")]
                if fail:raise ValueError("guest observer failed "+fail[-1].removeprefix(prefix))
                return any(x.strip()==prefix+label for x in lines)
            wait(witness,150);r["markers"].append(label)
            print("OBSERVED "+label,flush=True)
        def native_disks():
            root=E.fromstring(v("dumpxml",ident))
            need(not root.findall("devices/interface"),"guest has network")
            return {i.find("target").get("dev"):(i.find("source").get("file"),i.findtext("serial"),i.find("readonly") is not None) for i in root.findall("devices/disk")}
        expected={"sda":(str(runtime),"FDYSYSTEM",False)}
        def attached(p,dev,serialname,unit):
            el=disk(E.Element("devices"),p,dev,"raw",serialname,True,unit)
            path=w/(dev+".xml");path.write_text(E.tostring(el,encoding="unicode"))
            v("attach-device",ident,str(path),"--live")
            expected[dev]=(str(p),serialname,True)
            wait(lambda:native_disks()==expected,30)
        def detached(dev):
            path=w/(dev+".xml")
            v("detach-device",ident,str(path),"--live")
            expected.pop(dev)
            wait(lambda:native_disks()==expected,30)
        phase="first_live_attach"
        observe("READY_ABSENT_LOCKED")
        attached(a,"sdb","FDYEXTA",1);attached(b,"sdc","FDYEXTB",2)
        observe("DISCOVERED_LOCKED_FIRST");observe("EXACT_PAYLOAD_RELOCKED_FIRST")
        phase="duplicate_identity"
        attached(dup,"sdd","FDYEXTA",3)
        observe("DUPLICATE_REFUSED_LOCKED")
        phase="detach_all"
        for dev in ("sdd","sdc","sdb"):detached(dev)
        observe("ABSENT_LOCKED")
        need(all(sha(p)==h for p,h in sources.items()),"external bytes after first detach")
        phase="reordered_attach"
        attached(b,"sdb","FDYEXTB",1);attached(a,"sdc","FDYEXTA",2)
        observe("DISCOVERED_LOCKED_SECOND");observe("REORDERED_PATHS_IDENTITY_MATCH");observe("EXACT_PAYLOAD_RELOCKED_SECOND")
        phase="final_detach"
        detached("sdc");detached("sdb");observe("FINAL_ABSENT_LOCKED");observe("PASS")
        wait(lambda:v("domstate",ident)=="shut off",120)
        v("undefine",ident,"--nvram");created=False
        need(not v("list","--all","--uuid").strip() and not nvram.exists(),"native cleanup")
        need(sha(base)==base_sha and sha(system)==derived and all(sha(p)==h for p,h in sources.items()),"all immutable source bytes")
        r["checks"]+=["native_readonly_attachment","partition_and_file_readonly_payloads","duplicate_refusal","detach_and_reorder","all_external_bytes_preserved","guest_shutdown_and_domain_retirement"]
        r["result"]="PASS"
    except Exception as exc:
        r["failure"]={"phase":phase,"category":type(exc).__name__}
        if type(exc) is ValueError:r["failure"]["label"]=str(exc)[:160]
    finally:
        clean=True
        try:
            if created and ident in v("list","--all","--uuid").splitlines():
                need(v("domname",ident)==name,"owned domain cleanup")
                if v("domstate",ident)!="shut off":v("destroy",ident)
                v("undefine",ident,"--nvram")
            clean=not v("list","--all","--uuid").strip() and not nvram.exists()
        except Exception:clean=False
        if clean:shutil.rmtree(w)
        r["cleanup"]=bool(clean and not w.exists())
        if not r["cleanup"]:r["result"]="FAIL"
        out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644)
        print(json.dumps(r,sort_keys=True),flush=True)
    return 0 if r["result"]=="PASS" else 1
if __name__=="__main__":raise SystemExit(main())

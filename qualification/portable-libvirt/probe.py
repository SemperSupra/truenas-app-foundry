#!/usr/bin/env python3
"""Actual stock libvirt lifecycle of exact public GHCR VM pair; no host policy changes."""
import hashlib,json,os,pathlib,re,shutil,subprocess as sp,sys,tempfile,time,uuid,xml.etree.ElementTree as E

def need(ok,label):
    if not ok:raise ValueError(label)
def cmd(*a,timeout=240):
    p=sp.run(a,text=True,capture_output=True,timeout=timeout)
    if p.returncode:raise RuntimeError("native command refused: "+a[0]+" "+(a[3] if a[0]=="virsh" and len(a)>3 else ""))
    return p.stdout.strip()
def v(*a,timeout=60):return cmd("virsh","--connect","qemu:///system",*a,timeout=timeout)
def sha(p):
    with p.open("rb") as f:return "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()
def wait(fn,seconds):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        x=fn()
        if x:return x
        time.sleep(2)
    raise TimeoutError("bounded observation unavailable")
def xml(name,ident,runtime,retained,serial,nvram):
    root=E.Element("domain",type="kvm")
    def add(p,t,val=None,**a):
        x=E.SubElement(p,t,a);x.text=val;return x
    add(root,"name",name);add(root,"uuid",ident);add(root,"memory","1536",unit="MiB");add(root,"vcpu","2")
    osnode=add(root,"os");add(osnode,"type","hvm",arch="x86_64",machine="q35")
    add(osnode,"loader","/usr/share/OVMF/OVMF_CODE_4M.fd",readonly="yes",secure="no",type="pflash")
    add(osnode,"nvram",str(nvram),template="/usr/share/OVMF/OVMF_VARS_4M.fd")
    add(root,"features");add(root.find("features"),"acpi")
    add(root,"on_poweroff","destroy");add(root,"on_reboot","destroy");add(root,"on_crash","destroy")
    dev=add(root,"devices");add(dev,"emulator","/usr/bin/qemu-system-x86_64")
    add(dev,"controller",type="scsi",model="virtio-scsi",index="0")
    for i,(p,fmt,ro) in enumerate([(runtime,"qcow2",False)]+[(p,"raw",True) for p in retained.values()]):
        di=add(dev,"disk",type="file",device="disk")
        add(di,"driver",name="qemu",type=fmt);add(di,"source",file=str(p));add(di,"target",dev="sd"+chr(97+i),bus="scsi")
        if ro:add(di,"readonly")
        else:add(di,"boot",order="1")
    se=add(dev,"serial",type="file");add(se,"source",path=str(serial));add(se,"target",type="isa-serial",port="0")
    video=add(dev,"video");add(video,"model",type="none")
    return E.tostring(root,encoding="unicode")
def main():
    source=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve();rt=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
    need(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","disposable public only")
    run=os.environ["GITHUB_RUN_ID"];need(re.fullmatch(r"[0-9]+",run),"run identity")
    need(source.parent==out.parent==rt and source.name=="native-image" and out.name=="native-libvirt.json" and not out.exists(),"owned paths")
    registry=json.loads((source/"registry-replay.json").read_text())
    need(registry["source_sha"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb" and registry["repository"]=="ghcr.io/sempersupra/foundry-native-vm-fixture","producer")
    pins=["sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4","sha256:e06147721fb7fb11ebf7f7e46b0fb6946685b121018ef1171e184d90cc872303"]
    need([x["digest"] for x in registry["versions"]]==pins,"registry pair")
    spec=json.loads((source/"fixture-retained.json").read_text())
    work=pathlib.Path(tempfile.mkdtemp(prefix="fdy-portable-"+run+"-",dir="/var/lib/libvirt/images"));work.chmod(0o755)
    retained={k:work/(k+".raw") for k in ("config","dataa","datab")}
    r={"schema":1,"scope":"actual stock libvirt KVM synthetic VM lifecycle; not physical media or product","checks":[],"boots":[],"result":"FAIL","cleanup":False}
    phase="preflight";owned={};attempted=[]
    def preserved():
        return all(p.stat().st_size==spec[k]["size"] and sha(p)=="sha256:"+spec[k]["sha256"] for k,p in retained.items())
    def retire(ident,name,force=False):
        rows=v("list","--all","--uuid").splitlines()
        if ident not in rows:return
        need(v("domname",ident)==name,"exact owned domain identity")
        if v("domstate",ident)!="shut off":
            need(force,"domain not shut down");v("destroy",ident)
        v("undefine",ident,"--nvram")
        need(ident not in v("list","--all","--uuid").splitlines(),"native domain absent")
    try:
        need(not v("list","--all","--uuid").strip(),"empty disposable domain inventory")
        r["libvirt_version"]=v("version");r["qemu_version"]=cmd("qemu-system-x86_64","--version").splitlines()[0]
        for k,p in retained.items():
            shutil.copyfile(source/(k+".raw"),p);p.chmod(0o644)
        need(preserved(),"initial retained bytes")
        r["checks"].append("isolated_libvirt_and_exact_retained_bytes")
        for idx,label in ((0,"install"),(1,"upgrade"),(0,"rollback")):
            phase="define_"+label
            ver=registry["versions"][idx];original=source/("v"+str(idx+1))/"system.qcow2"
            need(sha(original)==ver["system_sha256"],"source digest")
            name="fdy-portable-"+run+"-"+label
            ident=str(uuid.uuid5(uuid.NAMESPACE_URL,"public-libvirt-fixture:"+name))
            runtime=work/(label+".qcow2");serial=work/(label+".serial")
            nvram=pathlib.Path("/var/lib/libvirt/qemu/nvram")/(name+"_VARS.fd")
            need(not nvram.exists() and name not in v("list","--all","--name").splitlines(),"preexisting native resource")
            cmd("qemu-img","convert","-f","qcow2","-O","qcow2",str(original),str(runtime))
            cmd("qemu-img","compare","-f","qcow2","-F","qcow2",str(original),str(runtime))
            runtime.chmod(0o644)
            x=work/(label+".xml");x.write_text(xml(name,ident,runtime,retained,serial,nvram))
            owned[ident]=name;attempted.append(nvram)
            v("define",str(x));need(v("domuuid",name)==ident,"defined identity")
            phase="start_"+label;v("start",ident)
            phase="guest_oracle_"+label
            tag=ver["tag"];nonce="fdy"+tag.split("-rdte.")[1]
            pattern=re.compile(r"FDY_OCI "+re.escape(nonce+" "+tag)+r" ([a-f0-9-]{36}) RETAINED LOCKED")
            def witness():
                need(v("domstate",ident)=="running","guest not running")
                if not serial.exists():return None
                with serial.open("rb") as f:
                    f.seek(max(0,serial.stat().st_size-262144));matches=pattern.findall(f.read().decode("utf-8","replace"))
                return matches[-1] if matches else None
            boot=wait(witness,240)
            phase="independent_binding_"+label
            d=E.fromstring(v("dumpxml",ident));need(d.attrib["type"]=="kvm" and d.findtext("uuid")==ident,"actual identity")
            need(not d.findall("devices/interface"),"no network")
            disks=d.findall("devices/disk");need(len(disks)==4,"four disks")
            actual={a.find("source").get("file"):(a.find("target").get("bus"),a.find("readonly") is not None) for a in disks}
            need(actual=={str(runtime):("scsi",False),**{str(p):("scsi",True) for p in retained.values()}},"native slot mapping")
            k=json.loads(v("qemu-monitor-command",ident,'{"execute":"query-kvm"}'))["return"];need(k["present"] and k["enabled"],"actual KVM")
            pid=int(pathlib.Path("/run/libvirt/qemu",name+".pid").read_text())
            need(os.path.samefile("/proc/"+str(pid)+"/exe","/usr/bin/qemu-system-x86_64"),"stock emulator")
            need(pathlib.Path("/proc",str(pid),"attr/current").read_text().strip()=="libvirt-"+ident+" (enforce)","stock domain confinement")
            if label=="upgrade":
                # Observe repeated native state without dispatching a mutation;
                # no-op planning is not a general lifecycle actuator test.
                need(v("domstate",ident)=="running" and witness()==boot,"same admitted observation")
                r["checks"].append("same_generation_read_only_observation")
            phase="graceful_stop_"+label;v("shutdown",ident,"--mode","acpi")
            wait(lambda:v("domstate",ident)=="shut off",120)
            phase="retire_"+label;retire(ident,name);owned.pop(ident)
            need(not nvram.exists() and preserved() and sha(original)==ver["system_sha256"],"retained/immutable/firmware cleanup")
            runtime.unlink()
            r["boots"].append({"phase":label,"manifest":ver["digest"],"boot_id":boot,"locked":True,"retained":True,"native_binding":True,"kvm":True,"confinement":True,"graceful_shutdown":True,"domain_retired":True})
        need(len({x["boot_id"] for x in r["boots"]})==3,"distinct boots")
        need([x["manifest"] for x in r["boots"]]==[pins[0],pins[1],pins[0]],"version sequence")
        need(not v("list","--all","--uuid").strip(),"final empty native inventory")
        r["checks"]+=["native_v1_v2_v1","all_retained_full_bytes","original_system_immutable","native_domain_retirement"]
        r["result"]="PASS"
    except Exception as exc:
        r["failure"]={"phase":phase,"category":type(exc).__name__}
        if type(exc) is ValueError:r["failure"]["label"]=str(exc)[:160]
    finally:
        clean=True
        for ident,name in owned.items():
            try:retire(ident,name,force=True)
            except Exception:clean=False
        try:
            clean=clean and not v("list","--all","--uuid").strip() and all(not n.exists() for n in attempted)
        except Exception:clean=False
        if clean:shutil.rmtree(work)
        r["cleanup"]=bool(clean and not work.exists())
        if not r["cleanup"]:r["result"]="FAIL"
        out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644)
        print(json.dumps(r,sort_keys=True),flush=True)
    return 0 if r["result"]=="PASS" else 1
if __name__=="__main__":raise SystemExit(main())

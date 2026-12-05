#!/usr/bin/env python3
"""Boot only the owned installer VM and classify its bounded serial witness."""
import json,os,pathlib,re,shutil,subprocess as sp,sys,time

def need(ok,msg):
    if not ok:raise ValueError(msg)
def main():
    w=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve();rt=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
    need(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","disposable public only")
    run=os.environ["GITHUB_RUN_ID"];need(re.fullmatch(r"[0-9]+",run),"run identity")
    need(w.parent==out.parent==rt and w.name=="proxmox-fixture" and out.name=="native-proxmox.json" and not out.exists(),"owned paths")
    need(w.is_dir() and not w.is_symlink() and (w/"auto.iso").is_file() and (w/"payload.iso").is_file(),"prepared inputs")
    p=None
    r={"schema":1,"scope":"official PVE 9.3-1 synthetic disposable nested install/import; no product","installer_iso_sha256":"cc4fc97b9ac3a5712ad5b665195753571923a18e11f5c2ebb113fdc29a50bd36","outer_cleanup":False,"result":"FAIL"}
    serial=w/"serial.log";disk=w/"pve.qcow2";last=None
    try:
        need(pathlib.Path("/dev/kvm").is_char_device() and os.access("/dev/kvm",os.R_OK|os.W_OK),"outer KVM unavailable")
        avail=int(re.search(r"^MemAvailable:\s+(\d+)",pathlib.Path("/proc/meminfo").read_text(),re.M)[1])
        need(avail>7*1024*1024,"bounded outer RAM unavailable")
        need(shutil.disk_usage(w).free>=8*1024**3,"bounded outer scratch capacity")
        sp.run(["qemu-img","create","-f","qcow2",str(disk),"32G"],check=True,timeout=30,stdout=sp.DEVNULL)
        args=["qemu-system-x86_64","-machine","pc","-enable-kvm","-cpu","host","-smp","4","-m","6144",
              "-drive",f"file={disk},format=qcow2,if=virtio",
              "-drive",f"file={w/'auto.iso'},format=raw,if=ide,index=2,media=cdrom,readonly=on",
              "-drive",f"file={w/'payload.iso'},format=raw,if=ide,index=3,media=cdrom,readonly=on",
              "-boot","order=c,once=d,menu=off","-netdev","user,id=net0,restrict=on","-device","virtio-net-pci,netdev=net0",
              "-display","none","-monitor","none","-serial",f"file:{serial}"]
        with (w/"outer.stderr").open("wb") as err:
            p=sp.Popen(args,stdout=err,stderr=err)
            deadline=time.monotonic()+2100
            found=None
            while time.monotonic()<deadline:
                if serial.exists():
                    with serial.open("rb") as f:
                        f.seek(max(0,serial.stat().st_size-524288));s=f.read().decode("utf-8","replace")
                    marks=re.findall(r"FDY_PVE_PHASE fdy-pve-"+run+r" ([a-z0-9_]+)",s)
                    if marks and marks[-1]!=last:
                        last=marks[-1];print("PVE_OBSERVED_PHASE "+last,flush=True)
                    matches=re.findall(r"FDY_PVE_RECEIPT fdy-pve-"+run+r" (\{[^\r\n]+\})",s)
                    if matches:
                        try:found=json.loads(matches[-1])
                        except ValueError:pass
                        if found is not None:break
                if p.poll() is not None:break
                time.sleep(2)
            r["last_guest_phase"]=last
            need(found is not None,"installed native guest receipt absent")
            r["native"]=found
            r["outer_exit"]=p.wait(timeout=120)
            need(r["outer_exit"]==0,"outer natural shutdown")
            r["result"]=found["result"] if found.get("cleanup") else "FAIL"
    except Exception as exc:
        r["failure"]={"category":type(exc).__name__}
        if type(exc) is ValueError:r["failure"]["label"]=str(exc)[:160]
    finally:
        if p is not None and p.poll() is None:
            p.terminate()
            try:p.wait(timeout=10)
            except sp.TimeoutExpired:p.kill();p.wait(timeout=10)
            r["forced_outer_cleanup"]=True
        shutil.rmtree(w)
        r["outer_cleanup"]=not w.exists()
        if not r["outer_cleanup"]:r["result"]="FAIL"
        out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644)
        print(json.dumps(r,sort_keys=True),flush=True)
    return 0 if r["result"]=="PASS" else 1
if __name__=="__main__":raise SystemExit(main())

#!/usr/bin/env python3
"""Public fixture: consume pinned OCI SYSTEM pair; convert and compare offline.

Only run-owned synthetic media. No host paths, live source, or real data.
"""
import copy, hashlib, json, os, pathlib, re, shutil, socket, subprocess, sys, tempfile, time
from tools.foundry_vm_release import inspect_release, project_target
from tools.foundry_retained_state import inspect_layout
from tools.foundry_workload_artifact import WorkloadContractError, canonical_digest

def need(ok,msg):
    if not ok: raise ValueError(msg)
def cmd(*a,timeout=240):
    return subprocess.check_output(a,text=True,timeout=timeout,stderr=subprocess.STDOUT).strip()
def sha(p):
    with p.open("rb") as f:return "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()
def info(p,fmt):
    x=json.loads(cmd("qemu-img","info","-f",fmt,"--output=json",str(p)))
    need(x["format"]==fmt and not x.get("backing-filename"),"standalone format")
    return x
def refused(fn):
    try:fn()
    except WorkloadContractError:return
    raise AssertionError("invalid input admitted")
def profile(adapter,platform,fmt,bus,version):
    return {"schema":"foundry-vm-target-profile/v1","adapter":adapter,"platform":platform,
            "version":version,"architecture":"amd64","firmware":"uefi","secure_boot":"unqualified",
            "disk_format":fmt,"disk_bus":bus}
def main():
    source=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve();fmt=sys.argv[3]
    rt=pathlib.Path(os.environ["RUNNER_TEMP"]).resolve()
    need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry","disposable public runner only")
    need(source.parent==out.parent==rt and source.name=="native-image" and out.name=="portable-receipt.json","owned inputs/output")
    need(fmt in ("raw","vhdx") and not out.exists(),"format or output")
    versions=json.loads((source/"registry-replay.json").read_text())
    need(versions["source_sha"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb" and versions["repository"]=="ghcr.io/sempersupra/foundry-native-vm-fixture" and len(versions["versions"])==2,"exact producer")
    spec=json.loads((source/"fixture-retained.json").read_text())
    retained={k:source/(k+".raw") for k in ("config","dataa","datab")}
    def preserved():
        return all(p.stat().st_size==spec[k]["size"] and sha(p)=="sha256:"+spec[k]["sha256"] for k,p in retained.items())
    r={"schema":1,"scope":"public synthetic OCI target lowering; no native Hyper-V/Proxmox/libvirt realization",
       "format":fmt,"source":versions["source_sha"],"qemu_img_version":cmd("qemu-img","--version").splitlines()[0],
       "checks":[],"versions":[],"boots":[],"cleanup":False,"result":"FAIL"}
    work=pathlib.Path(tempfile.mkdtemp(prefix="portable-vm-",dir=rt))
    p=None
    phase="verified_registry_input"
    try:
        need(preserved(),"initial retained bytes")
        projections=[]
        release_ids=[]
        for i,v in enumerate(versions["versions"],1):
            phase="verify_and_convert_v"+str(i)
            d=source/("v"+str(i));s=d/"system.qcow2";legacy=json.loads((d/"release.json").read_text())
            e=legacy["envelope"];layout=legacy["retained_layout"]
            need(legacy["scope"]=="synthetic-only" and legacy["version"]==v["tag"] and legacy["source_sha"]==versions["source_sha"],"release binding")
            need(sha(s)==v["system_sha256"]==e["artifact"]["sha256"],"source disk digest")
            need(sha(d/"packages.tsv")=="sha256:"+legacy["packages_sha256"],"packages digest")
            need(inspect_layout(e,layout)["materialization_identity"]==legacy["materialization_identity"],"legacy target envelope")
            size=legacy["virtual_bytes"]
            need(info(s,"qcow2")["virtual-size"]==size==6*1024**3,"source virtual size")
            release={"schema":"foundry-portable-vm-release/v1","product_id":e["product_id"],"build_sha256":e["build_sha256"],
                     "source_revision":legacy["source_sha"],"registry_ref":versions["repository"]+"@"+v["digest"],
                     "architecture":"amd64","firmware":"uefi","secure_boot":"unqualified","locked_start":True,
                     "system":{"format":"qcow2","sha256":v["system_sha256"],"virtual_bytes":size,"packages_sha256":sha(d/"packages.tsv")},
                     "data":e["data"]}
            ri=inspect_release(release,layout);release_ids.append(ri["release_identity"])
            target=work/("v"+str(i)+"."+fmt)
            cmd("qemu-img","convert","-f","qcow2","-O",fmt,str(s),str(target))
            need(info(target,fmt)["virtual-size"]==size,"converted size")
            cmd("qemu-img","compare","-f","qcow2","-F",fmt,str(s),str(target))
            converted=sha(target)
            need(sha(s)==v["system_sha256"] and preserved(),"immutable source and retained data")
            # Exercise all target envelope families using explicitly synthetic
            # profile versions. They are schema tests, not native target claims.
            rows=[
                ("truenas-native-vm","truenas","qcow2","virtio"),
                ("qemu-vm","qemu","raw","virtio-scsi"),
                ("libvirt-vm","libvirt","qcow2","virtio-scsi"),
                ("proxmox-vm","proxmox","qcow2","virtio-scsi"),
                ("hyperv-vm","hyperv","vhdx","scsi"),
            ]
            candidate=[]
            for adapter,platform,shape,bus in rows:
                disk={"format":shape,"sha256":converted if shape==fmt else v["system_sha256"] if shape=="qcow2" else canonical_digest({"synthetic":shape}),"virtual_bytes":size}
                q=project_target(release,layout,profile(adapter,platform,shape,bus,"synthetic-profile-1"),disk)
                need(q["build_identity"]==ri["build_identity"] and q["release_identity"]==ri["release_identity"] and not q["apply_authorized"] and not q["runtime_qualified"] and not q["storage_delete_authorized"],"projection invariants")
                candidate.append(q["materialization_identity"])
            need(len(set(candidate))==5,"target identities must differ")
            bad=copy.deepcopy(release);bad["registry_ref"]=versions["repository"]+":latest";refused(lambda:inspect_release(bad,layout))
            bad=copy.deepcopy(release);bad["data"]["policy"]="delete-data";refused(lambda:inspect_release(bad,layout))
            bad=profile("hyperv-vm","hyperv","vhdx","scsi","latest")
            disk={"format":"vhdx","sha256":converted,"virtual_bytes":size}
            refused(lambda:project_target(release,layout,bad,disk))
            bad=profile("hyperv-vm","hyperv","vhdx","virtio","synthetic-profile-1")
            refused(lambda:project_target(release,layout,bad,disk))
            bad=profile("hyperv-vm","hyperv","vhdx","scsi","synthetic-profile-1");bad["architecture"]="arm64"
            refused(lambda:project_target(release,layout,bad,disk))
            bad=profile("hyperv-vm","hyperv","vhdx","scsi","synthetic-profile-1");bad["secure_boot"]="required"
            refused(lambda:project_target(release,layout,bad,disk))
            r["versions"].append({"tag":v["tag"],"registry_manifest":v["digest"],"source_system":v["system_sha256"],
                "portable_release_identity":ri["release_identity"],"common_build_identity":ri["build_identity"],
                "converted_system":converted,"virtual_bytes":size,"byte_comparison_equal":True,
                "retained_contract":e["data"]["contract_sha256"],"target_identity_examples":5,"negative_controls":6})
            projections.append((target,release,layout))
        need(len(set(release_ids))==2 and r["versions"][0]["retained_contract"]==r["versions"][1]["retained_contract"],"distinct releases same retained contract")
        r["checks"]+=["exact_registry_and_inner_system_identity","two_native_disk_shapes_content_compared",
                      "common_release_target_projection","negative_contract_controls","retained_bytes_preserved"]
        if fmt=="raw":
            # QEMU native UEFI boot of RAW on virtio-SCSI, NOT a claim about
            # Proxmox or Hyper-V APIs. Fresh disposable SYSTEM copy each phase.
            need(os.path.exists("/dev/kvm") and os.access("/dev/kvm",os.R_OK|os.W_OK),"KVM admission")
            qver=cmd("qemu-system-x86_64","--version").splitlines()[0]
            m=re.search(r"version ([0-9]+(?:\.[0-9]+)+)",qver);need(m,"QEMU version")
            r["qemu_version"]=qver
            for index,label in ((0,"install"),(1,"upgrade"),(0,"rollback")):
                phase="qemu_raw_scsi_"+label
                target,release,layout=projections[index]
                runtime=work/(label+".raw");var=work/(label+".fd");serial=work/(label+".serial");qmp=work/(label+".sock")
                cmd("qemu-img","convert","-f","raw","-O","raw",str(target),str(runtime))
                cmd("qemu-img","compare","-f","raw","-F","raw",str(target),str(runtime))
                shutil.copyfile("/usr/share/OVMF/OVMF_VARS_4M.fd",var)
                args=["qemu-system-x86_64","-machine","q35","-enable-kvm","-cpu","host","-smp","2","-m","1536",
                    "-drive","if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
                    "-drive",f"if=pflash,format=raw,file={var}","-device","virtio-scsi-pci,id=fixture-scsi",
                    "-drive",f"if=none,id=sysdisk,format=raw,file={runtime}","-device","scsi-hd,drive=sysdisk,bus=fixture-scsi.0,bootindex=1",
                    "-nic","none","-display","none","-monitor","none","-qmp",f"unix:{qmp},server=on,wait=off","-serial",f"file:{serial}"]
                for k,raw in retained.items():
                    args+=["-drive",f"if=none,id={k},format=raw,file={raw},readonly=on","-device",f"scsi-hd,drive={k},bus=fixture-scsi.0"]
                with (work/(label+".stderr")).open("wb") as err:
                    p=subprocess.Popen(args,stdout=err,stderr=err)
                    until=time.monotonic()+240;boot=None
                    tag=versions["versions"][index]["tag"];nonce="fdy"+tag.split("-rdte.")[1]
                    oracle=re.compile(r"FDY_OCI "+re.escape(nonce+" "+tag)+r" ([a-f0-9-]{36}) RETAINED LOCKED")
                    while time.monotonic()<until and p.poll() is None:
                        if serial.exists():
                            matches=oracle.findall(serial.read_text(errors="replace")[-262144:])
                            if matches:boot=matches[-1];break
                        time.sleep(2)
                    need(boot,"guest locked retained oracle absent")
                    with socket.socket(socket.AF_UNIX) as sock:
                        sock.settimeout(8);sock.connect(str(qmp))
                        stream=sock.makefile("rwb")
                        need("QMP" in json.loads(stream.readline()),"QMP handshake")
                        def request(name):
                            stream.write((json.dumps({"execute":name,"id":name})+"\r\n").encode());stream.flush()
                            while True:
                                x=json.loads(stream.readline())
                                if x.get("id")==name:
                                    need("return" in x,"QMP refusal");return x["return"]
                        request("qmp_capabilities");request("system_powerdown")
                        stream.close()
                    need(p.wait(timeout=120)==0,"guest ACPI exit")
                    p=None
                need(preserved() and sha(target)==r["versions"][index]["converted_system"],"retained/converted bytes after boot")
                projection=project_target(release,layout,profile("qemu-vm","qemu","raw","virtio-scsi",m[1]),
                    {"format":"raw","sha256":r["versions"][index]["converted_system"],"virtual_bytes":release["system"]["virtual_bytes"]})
                r["boots"].append({"phase":label,"boot_id":boot,"tag":tag,"locked":True,"retained":True,"acpi_exit":0,"target_projection":projection})
                runtime.unlink();var.unlink()
            need(len({b["boot_id"] for b in r["boots"]})==3,"distinct boots")
            r["checks"]+=["qemu_raw_uefi_virtio_scsi_install_upgrade_rollback","same_retained_bytes_all_boots","distinct_guest_boots","graceful_guest_shutdown"]
        else:
            r["checks"].append("vhdx_format_and_virtual_byte_parity_only")
        r["result"]="PASS"
    except Exception as exc:
        r["failure"]={"phase":phase,"category":type(exc).__name__}
        if type(exc) is ValueError:r["failure"]["label"]=str(exc)[:160]
    finally:
        if p is not None and p.poll() is None:
            p.terminate()
            try:p.wait(timeout=8)
            except subprocess.TimeoutExpired:p.kill();p.wait(timeout=8)
        shutil.rmtree(work)
        r["cleanup"]=not work.exists()
        out.write_text(json.dumps(r,sort_keys=True,indent=2)+"\n");out.chmod(0o644)
        print(json.dumps(r,sort_keys=True),flush=True)
    return 0 if r["result"]=="PASS" and r["cleanup"] else 1
if __name__=="__main__":raise SystemExit(main())

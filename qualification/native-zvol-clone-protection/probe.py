#!/usr/bin/env python3
"""Native clone protection experiment, distinct from lifecycle acceptance."""
import argparse, importlib.util, json, os, pathlib, re, time
here=pathlib.Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location("substrate",here.parent/"native-vm-storage/native-probe.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
m.READ_ONLY=m.READ_ONLY|{"pool.snapshot.query"}
check=m.check
def exact_clone_origin(row,snapshot):
    # TrueNAS 25.10.7 pool.dataset.query normalizes string-property display
    # value to uppercase. ZFS identifiers are case-sensitive; use both exact
    # rawvalue and parsed representations, never a case-folded identity.
    prop=row.get("origin")
    check(isinstance(prop,dict),"clone origin shape")
    raw=prop.get("rawvalue");parsed=prop.get("parsed");display=prop.get("value")
    check(isinstance(raw,str) and isinstance(parsed,str),"clone origin type")
    check(raw==snapshot and parsed==snapshot,"clone origin exact raw and parsed identity")
    check(display in (snapshot,snapshot.upper()),"clone origin display consistency")
    return {"raw_exact":True,"parsed_exact":True,"display_normalized":display!=snapshot}
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--host",required=True);p.add_argument("--port",type=int,required=True)
    p.add_argument("--tls",action="store_true");p.add_argument("--password-file",type=pathlib.Path,required=True)
    p.add_argument("--pool",required=True);p.add_argument("--artifact-dir",type=pathlib.Path,required=True)
    p.add_argument("--out",type=pathlib.Path,required=True)
    a=p.parse_args();d=a.artifact_dir
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and a.host=="127.0.0.1" and a.pool=="rdtepool","disposable public lab only")
    run="fdy"+os.environ["GITHUB_RUN_ID"];check(re.fullmatch(r"fdy[0-9]+",run),"run identity")
    stage=a.pool+"/"+run+"stage";source=a.pool+"/"+run+"dataa";system=a.pool+"/"+run+"system"
    clones={k:a.pool+"/"+run+k for k in ("cloneprotect","clonewrite","cloneverify")}
    snaps=[source+"@"+k for k in ("before","after")]
    image=d/"system1.qcow2";raw=d/"dataa.raw";spec=json.loads((d/"fixture-retained.json").read_text())["dataa"]
    derivative=json.loads((d/"clone-derivative.json").read_text())
    check(derivative["base_sha256"]=="dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b","exact base")
    check(m.sha(image)=="sha256:"+derivative["derivative_sha256"] and m.sha(raw)=="sha256:"+spec["sha256"] and spec["size"]==33554432,"exact derivative and fixture")
    r={"scope":"synthetic native TrueNAS zvol snapshot-clone custody experiment; no physical media or product","classification":"ORACLE_FAILURE","oracleSatisfied":False,"target":"25.10.7","derivative":derivative,"source_initial_sha256":spec["sha256"],"trials":[],"checks":[],"clone_origin_observations":[],"native_cleanup":False}
    c=None
    try:
        c=m.Native(a,a.password_file.read_text().strip())
        methods=c.call("core.get_methods",[])
        for name in ("pool.dataset.create","pool.dataset.update","pool.dataset.delete","pool.snapshot.create","pool.snapshot.query","pool.snapshot.clone","pool.snapshot.delete","vm.create","vm.device.create","vm.device.query","vm.device.disk_choices","vm.start","vm.stop","vm.delete"):
            check(name in methods,"missing native method "+name)
        def ds(path):
            rows=c.dataset(path);check(len(rows)==1 and rows[0]["id"]==path,"exact dataset")
            return rows[0]
        def snap(path):
            rows=c.call("pool.snapshot.query",[[["id","=",path]]])
            check(len(rows)==1 and rows[0]["id"]==path and rows[0]["dataset"]==source,"snapshot identity")
            return rows[0]
        def prop(row,name):
            value=row[name]["value"]
            check(isinstance(value,str),"property type")
            return value
        def ro(path,want):
            row=ds(path);check(row["type"]=="VOLUME" and prop(row,"readonly").lower()==want,"effective readonly mismatch")
            return row
        def owned_vm(vm):
            rows=c.vm_rows(run);check(len(rows)==1 and rows[0]["id"]==vm,"exact VM identity")
        check(not c.vm_rows(run),"preexisting VM")
        for path in (stage,source,system,*clones.values()):check(not c.dataset(path),"preexisting dataset")
        c.phase="seed_source"
        c.call("pool.dataset.create",[{"name":stage,"type":"FILESYSTEM","exec":"OFF","share_type":"GENERIC"}])
        remote="/mnt/"+stage+"/"
        c.upload(raw,remote+"dataa.raw");c.call("pool.dataset.create",[{"name":source,"type":"VOLUME","volsize":spec["size"],"sparse":True}])
        c.convert_owned(remote+"dataa.raw",source,raw.stat().st_size,spec["size"])
        c.call("pool.dataset.update",[source,{"readonly":"ON"}]);ro(source,"on")
        c.phase="source_before_snapshot"
        c.call("pool.snapshot.create",[{"dataset":source,"name":"before","recursive":False}])
        baseline=snap(snaps[0])["createtxg"];r["source_snapshot_createtxg"]=baseline
        r["checks"].append("original_source_readonly_and_snapshot_observed")
        c.phase="seed_system"
        c.upload(image,remote+"system1.qcow2")
        c.call("pool.dataset.create",[{"name":system,"type":"VOLUME","volsize":6*1024**3,"sparse":True}])
        c.convert_owned(remote+"system1.qcow2",system,image.stat().st_size,6*1024**3)
        def clone(key,snapshot,expected):
            path=clones[key]
            check(not c.dataset(path),"clone already exists")
            check(c.call("pool.snapshot.clone",[{"snapshot":snapshot,"dataset_dst":path,"dataset_properties":{"readonly":expected}}]) is True,"clone create result")
            row=ro(path,expected)
            evidence=exact_clone_origin(row,snapshot)
            r["clone_origin_observations"].append({"key":key,**evidence})
            check(row["volsize"]["parsed"]==spec["size"],"clone size")
            return path
        def trial(key,snapshot,expected):
            c.phase=key+"_clone"
            path=clone(key,snapshot,expected)
            target="/dev/zvol/"+path
            o={"key":key,"expected_readonly":expected,"origin":snapshot,"classification":"PENDING","source_ever_attached":False,"start_dispatches":0}
            r["trials"].append(o)
            for i in range(20):
                choices=c.call("vm.device.disk_choices",[])
                check(isinstance(choices,dict),"disk choice shape")
                if target in choices:break
                time.sleep(1)
            o["clone_in_disk_choices"]=target in choices
            if expected=="off":check(choices.get(target)==path,"writable clone device readiness")
            c.phase=key+"_create_vm"
            check(not c.vm_rows(run),"stale VM")
            vm=c.call("vm.create",[{"name":run,"description":"Disposable native ZFS clone probe","vcpus":1,"cores":1,"threads":1,"memory":1536,"cpu_mode":"HOST-MODEL","autostart":False,"ensure_display_device":False,"time":"UTC","bootloader":"UEFI","enable_secure_boot":False,"suspend_on_snapshot":False,"shutdown_timeout":45}])["id"]
            owned_vm(vm)
            c.call("vm.device.create",[{"vm":vm,"attributes":{"dtype":"DISK","type":"VIRTIO","path":"/dev/zvol/"+system,"create_zvol":False},"order":100}])
            def bindings():
                devices=c.call("vm.device.query",[[["vm","=",vm]]])
                return sorted(x["attributes"]["path"] for x in devices if x["attributes"]["dtype"]=="DISK")
            def explicit_ro_refusal(e):
                if expected!="on":return False
                detail=str(e)
                if re.search(r"read.only|EROFS",detail,re.I):
                    o["refusal_category"]="EXPLICIT_READONLY";return True
                if target in detail and re.search(r"permission denied|EACCES",detail,re.I):
                    o["refusal_category"]="EXACT_CLONE_ACCESS_DENIED";return True
                return False
            c.phase=key+"_attach"
            try:
                c.call("vm.device.create",[{"vm":vm,"attributes":{"dtype":"DISK","type":"VIRTIO","path":target,"create_zvol":False},"order":200}])
            except RuntimeError as e:
                if not explicit_ro_refusal(e):raise
                check(bindings()==["/dev/zvol/"+system] and c.status(vm)=="STOPPED","ambiguous attach refusal")
                o["classification"]="READONLY_ATTACH_REFUSED"
            if o["classification"]=="PENDING":
                check(bindings()==sorted(["/dev/zvol/"+system,target]) and "/dev/zvol/"+source not in bindings(),"exact clone-only native binding")
                check(c.status(vm)=="STOPPED","unexpected initial state")
                c.phase=key+"_start";o["start_dispatches"]=1
                try:c.call("vm.start",[vm,{"overcommit":False}])
                except RuntimeError as e:
                    if not explicit_ro_refusal(e):raise
                    check(c.status(vm)=="STOPPED","ambiguous start refusal")
                    o["classification"]="READONLY_START_REFUSED"
                if o["classification"]=="PENDING":
                    c.wait_state(vm,"RUNNING");c.phase=key+"_console"
                    mode="RO" if expected=="on" else "RW"
                    o["boot_id"]=c.console(vm,"fdy46445267839.1",mode)
                    c.refresh("after-clone-console")
                    owned_vm(vm);check(c.status(vm)=="RUNNING" and bindings()==sorted(["/dev/zvol/"+system,target]),"repeat clone binding")
                    o["classification"]="GUEST_ROOT_WRITES_DENIED_AND_BYTES_PRESERVED" if mode=="RO" else "GUEST_WRITABLE_POSITIVE_AND_BYTES_RESTORED"
                    c.phase=key+"_stop"
                    c.call("vm.stop",[vm,{"force":False,"force_after_timeout":False}]);c.wait_state(vm,"STOPPED")
            c.phase=key+"_retire"
            owned_vm(vm);check(c.status(vm)=="STOPPED","retire requires stopped")
            c.call("vm.delete",[vm,{"zvols":False,"force":False}]);check(not c.vm_rows(run),"VM removal readback")
            ro(source,"on");exact_clone_origin(ro(path,expected),snapshot);check(snap(snaps[0])["createtxg"]==baseline,"source snapshot drift")
            c.call("pool.dataset.delete",[path,{"recursive":False,"force":False}]);check(not c.dataset(path),"clone residue")
            o["cleanup"]=True
        trial("cloneprotect",snaps[0],"on")
        trial("clonewrite",snaps[0],"off")
        c.phase="fresh_source_snapshot"
        c.call("pool.snapshot.create",[{"dataset":source,"name":"after","recursive":False}])
        r["source_after_snapshot_createtxg"]=snap(snaps[1])["createtxg"]
        trial("cloneverify",snaps[1],"off")
        boots=[x["boot_id"] for x in r["trials"] if "boot_id" in x]
        check(len(boots)==len(set(boots)) and len(boots)>=2,"fresh boot oracles")
        check(all(x["classification"]=="GUEST_WRITABLE_POSITIVE_AND_BYTES_RESTORED" for x in r["trials"][1:]),"positive controls")
        check(all(x["cleanup"] for x in r["trials"]),"clone cleanup")
        r["checks"].append("source_never_attached_and_fresh_source_snapshot_clone_full_bytes_verified")
        r["native_guest_readonly_barrier"]=r["trials"][0]["classification"]=="GUEST_ROOT_WRITES_DENIED_AND_BYTES_PRESERVED"
        r["clone_custody_isolation"]=True
        c.phase="owned_cleanup"
        for path in reversed(snaps):
            check(c.call("pool.snapshot.delete",[path,{"recursive":False,"defer":False}]) is True,"snapshot delete")
            check(not c.call("pool.snapshot.query",[[["id","=",path]]]),"snapshot residue")
        for path in (system,source,stage):
            c.call("pool.dataset.delete",[path,{"recursive":False,"force":False}])
        check(not c.vm_rows(run) and not any(c.dataset(path) for path in (stage,source,system,*clones.values())),"native residue")
        r.update(classification="SUPPORTED",oracleSatisfied=True,native_cleanup=True)
    except Exception as e:
        r["failure"]={"class":type(e).__name__,"method":c.method if c else "connect","phase":c.phase if c else "connect"}
        if type(e) in (ValueError,TimeoutError):r["failure"]["label"]=str(e)[:160]
    finally:
        if c:
            r["ambiguous_mutation"]=c.ambiguous_method;r["conversion_observations"]=c.conversion_observations;r["console_observations"]=c.console_observations
            try:
                if c.ws is not None:c.ws.close()
            except Exception:pass
        a.out.write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
    return 0 if r["oracleSatisfied"] else 1
if __name__=="__main__":raise SystemExit(main())

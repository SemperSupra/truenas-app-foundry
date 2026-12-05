#!/usr/bin/env python3
"""Public synthetic stock TrueNAS iSCSI read-only LUN experiment."""
import argparse,hashlib,importlib.util,json,os,pathlib,re,subprocess,time
here=pathlib.Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location("substrate",here.parent/"native-vm-storage/native-probe.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
queries=("iscsi.portal","iscsi.initiator","iscsi.extent","iscsi.target","iscsi.targetextent")
m.READ_ONLY=m.READ_ONLY|{q+".query" for q in queries}|{"iscsi.global.config","iscsi.global.sessions","iscsi.portal.listen_ip_choices","iscsi.extent.disk_choices","service.started","interface.query","interface.has_pending_changes","interface.checkin_waiting"}
check=m.check
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--host",required=True);p.add_argument("--port",type=int,required=True)
    p.add_argument("--tls",action="store_true");p.add_argument("--password-file",type=pathlib.Path,required=True)
    p.add_argument("--pool",required=True);p.add_argument("--artifact-dir",type=pathlib.Path,required=True)
    p.add_argument("--out",type=pathlib.Path,required=True)
    a=p.parse_args()
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry" and a.host=="127.0.0.1" and a.pool=="rdtepool","disposable lab only")
    run="fdy"+os.environ["GITHUB_RUN_ID"];check(re.fullmatch(r"fdy[0-9]+",run),"run identity")
    port=int(os.environ["FOUNDRY_FIXTURE_ISCSI_PORT"]);check(1024<port<65536 and port!=a.port,"isolated client port")
    d=a.artifact_dir.resolve();check(d.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve(),"runner-owned fixture location")
    d.mkdir(exist_ok=False)
    size=32*1024*1024
    slots={"dataa":True,"datab":False}
    vol={k:a.pool+"/"+run+k for k in slots};stage=a.pool+"/"+run+"stage"
    original={}
    for k in slots:
        data=hashlib.shake_256(("synthetic-iscsi:"+run+":"+k).encode()).digest(size)
        check(data[:512]!=b"Z"*512,"writable control changes bytes")
        (d/(k+".raw")).write_bytes(data);original[k]=hashlib.sha256(data).hexdigest()
    r={"scope":"actual stock native TrueNAS synthetic iSCSI WRITE10 target sense, independent readback; not physical-media or production authentication","target":"25.10.7","classification":"ORACLE_FAILURE","oracleSatisfied":False,"checks":[],"slots":{},"cleanup":False}
    c=None
    phase="connect"
    try:
        c=m.Native(a,a.password_file.read_text().strip())
        methods=c.call("core.get_methods",[])
        required={q+"."+op for q in queries for op in ("query","create","delete")}|{"iscsi.global.config","iscsi.global.sessions","iscsi.portal.listen_ip_choices","iscsi.extent.disk_choices","service.control","service.started","interface.query","interface.has_pending_changes","interface.checkin_waiting","interface.update","interface.commit","interface.checkin"}
        check(required<=set(methods),"native service capability census")
        for q in queries:check(c.call(q+".query",[])==[],"preexisting iSCSI resource")
        check(c.call("service.started",["iscsitarget"]) is False,"preexisting service")
        check(c.call("iscsi.global.sessions",[])==[],"preexisting sessions")
        check(not c.vm_rows(run),"preexisting VM")
        for path in (stage,*vol.values()):check(not c.dataset(path),"preexisting storage")
        config=c.call("iscsi.global.config",[])
        base=config["basename"]
        check(isinstance(base,str) and re.fullmatch(r"iqn\.[a-z0-9.:-]+",base) and config["listen_port"]==3260 and not config["alua"] and not config["iser"],"exact stock iSCSI profile")
        # No wildcard portal. The harness binds the forward to runner loopback
        # and uses restricted user networking inside the disposable lab.
        listen="10.0.2.15"
        # Release 25.10.7 portal choices list configured aliases, not DHCP state.
        # Convert only the single owned lab NIC's already observed address to
        # an exact static alias. Keep the loopback forwarding and no wildcard.
        phase="isolated_portal_address";c.phase=phase
        choices=c.call("iscsi.portal.listen_ip_choices",[])
        check(isinstance(choices,dict),"portal choice response")
        rows=c.call("interface.query",[])
        physical=[i for i in rows if i.get("type")=="PHYSICAL" and i.get("fake") is False]
        def runtime_match(i):
            return any(x.get("type")=="INET" and x.get("address")==listen and x.get("netmask")==24 for x in i["state"]["aliases"])
        r["portal_admission"]={"initial_static_choice":listen in choices,"physical_count":len(physical),
            "runtime_address_match":len(physical)==1 and runtime_match(physical[0]),
            "initial_dhcp":physical[0].get("ipv4_dhcp") if len(physical)==1 else None,
            "static_update_dispatches":0,"commit_dispatches":0,"checkin_dispatches":0,"final_static_choice":False}
        obs=r["portal_admission"]
        check(len(physical)==1 and runtime_match(physical[0]),"exact owned lab runtime interface unavailable")
        nic=physical[0];nid=nic["id"]
        check(isinstance(nid,str) and re.fullmatch(r"(en|eth)[a-zA-Z0-9]+",nid),"owned fixture interface name")
        check(c.call("interface.has_pending_changes",[]) is False and c.call("interface.checkin_waiting",[]) is None,"preexisting pending interface changes")
        if listen not in choices:
            check(nic.get("ipv4_dhcp") is True and nic.get("aliases")==[],"static conversion precondition")
            alias={"type":"INET","address":listen,"netmask":24}
            obs["static_update_dispatches"]=1
            updated=c.call("interface.update",[nid,{"ipv4_dhcp":False,"aliases":[alias]}])
            check(updated.get("id")==nid and updated.get("ipv4_dhcp") is False and alias in updated.get("aliases",[]),"static config readback")
            check(c.call("interface.has_pending_changes",[]) is True,"staged static alias")
            obs["commit_dispatches"]=1
            # This may interrupt the management connection; never replay a
            # mutation if the result is ambiguous. Native rollback is armed.
            c.call("interface.commit",[{"rollback":True,"checkin_timeout":60}])
            c.refresh("fresh-auth-after-owned-static-interface-commit")
            current=c.call("interface.query",[[["id","=",nid]]])
            check(len(current)==1 and current[0]["id"]==nid and runtime_match(current[0]) and current[0].get("ipv4_dhcp") is False and alias in current[0].get("aliases",[]),"committed static alias runtime readback")
            check(listen in c.call("iscsi.portal.listen_ip_choices",[]),"committed static alias not offered")
            waiting=c.call("interface.checkin_waiting",[])
            check(type(waiting) is int and waiting>0,"bounded native network rollback timer")
            obs["checkin_dispatches"]=1
            c.call("interface.checkin",[])
            check(c.call("interface.checkin_waiting",[]) is None and c.call("interface.has_pending_changes",[]) is False,"static config confirmed")
        check(listen in c.call("iscsi.portal.listen_ip_choices",[]),"exact isolated portal address unavailable")
        obs["final_static_choice"]=True
        # The static NIC is owned by this disposable outer lab only; its
        # retirement is the existing harness's whole-instance cleanup.
        r["checks"].append("isolated_empty_native_target")
        def ds(path,readonly):
            rows=c.dataset(path)
            check(len(rows)==1 and rows[0]["id"]==path and rows[0]["type"]=="VOLUME","dataset identity")
            check(rows[0]["volsize"]["parsed"]==size and rows[0]["readonly"]["value"].lower()==("on" if readonly else "off"),"dataset size or effective protection")
            return rows[0]
        def row(ns,id_):
            rows=c.call(ns+".query",[[["id","=",id_]]])
            check(len(rows)==1 and rows[0]["id"]==id_,"exact native object")
            return rows[0]
        def created(ns,data):
            v=c.call(ns+".create",[data]);check(type(v.get("id")) is int,"create identity")
            return row(ns,v["id"])
        def service(verb):
            jid=c.call("service.control",[verb,"iscsitarget",{"ha_propagate":False,"silent":False,"timeout":45}])
            check(type(jid) is int,"service job id")
            for _ in range(90):
                j=c.call("core.get_jobs",[[["id","=",jid]],{"get":True}])
                check(j.get("id")==jid and j.get("method")=="service.control","service job identity")
                if j["state"]=="SUCCESS":
                    check(j.get("result") is True,"service control result");return
                check(j["state"] not in ("FAILED","ABORTED"),"service control failed")
                time.sleep(1)
            raise TimeoutError("service control timeout")
        phase="seed_owned_zvols";c.phase=phase
        c.call("pool.dataset.create",[{"name":stage,"type":"FILESYSTEM","exec":"OFF","share_type":"GENERIC"}])
        for k,want in slots.items():
            raw=d/(k+".raw");remote="/mnt/"+stage+"/"+k+".raw"
            c.phase="seed_"+k
            c.upload(raw,remote);c.call("pool.dataset.create",[{"name":vol[k],"type":"VOLUME","volsize":size,"sparse":True}])
            c.convert_owned(remote,vol[k],size,size)
            if want:c.call("pool.dataset.update",[vol[k],{"readonly":"ON"}])
            ds(vol[k],want)
        r["checks"].append("seed_exact_owned_disks")
        phase="configure_isolated_extents";c.phase=phase
        iqn="iqn.2026-12.example.invalid:"+run
        portal=created("iscsi.portal",{"listen":[{"ip":listen}],"comment":run})
        check(portal["listen"]==[{"ip":listen,"port":3260}],"portal readback")
        ini=created("iscsi.initiator",{"initiators":[iqn],"comment":run})
        check(ini["initiators"]==[iqn],"initiator scope")
        ids={}
        for k,want in slots.items():
            disk="zvol/"+vol[k]
            choices=None
            for _ in range(30):
                choices=c.call("iscsi.extent.disk_choices",[])
                if disk in choices:break
                time.sleep(1)
            check(disk in choices,"iSCSI disk readiness")
            # ro=True is mandatory for source: upstream extent.create updates
            # the zvol readonly property, so never issue ro=False for it.
            ext=created("iscsi.extent",{"name":run+k,"type":"DISK","disk":disk,"ro":want,"insecure_tpc":False,"enabled":True,"blocksize":512})
            check(ext["name"]==run+k and ext["disk"]==disk and ext["ro"] is want and ext["insecure_tpc"] is False and ext["enabled"] is True,"exact extent policy")
            ds(vol[k],want)
            target=created("iscsi.target",{"name":run+k,"mode":"ISCSI","groups":[{"portal":portal["id"],"initiator":ini["id"],"authmethod":"NONE","auth":None}],"auth_networks":["10.0.2.2/32"]})
            check(target["name"]==run+k and target["groups"]==[{"portal":portal["id"],"initiator":ini["id"],"authmethod":"NONE","auth":None}] and target["auth_networks"]==["10.0.2.2/32"],"target scope")
            assoc=created("iscsi.targetextent",{"target":target["id"],"extent":ext["id"],"lunid":0})
            check(assoc["target"]==target["id"] and assoc["extent"]==ext["id"] and assoc["lunid"]==0,"exact LUN mapping")
            ids[k]=(ext["id"],target["id"],assoc["id"])
            r["slots"][k]={"readonly":want,"source_before_sha256":original[k],"extent_policy_observed":True,"lun_binding_observed":True}
        r["checks"].append("readonly_extent_and_separate_writable_control")
        phase="start_owned_service";c.phase=phase
        service("START");check(c.call("service.started",["iscsitarget"]) is True,"service not observed")
        r["checks"].append("native_service_started")
        def opts(k):
            return "driver=iscsi,transport=tcp,portal=127.0.0.1:"+str(port)+",target="+base+":"+run+k+",lun=0,initiator-name="+iqn+",timeout=20"
        def client(args,timeout=60):
            try:
                cp=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=timeout,check=False)
            except subprocess.TimeoutExpired:raise TimeoutError("bounded iSCSI client timeout")
            return cp.returncode,cp.stdout.lower()
        def fetch(k,label):
            path=d/(k+"-"+label+".raw")
            check(not path.exists(),"preexisting local readback")
            rc,_=client(["qemu-img","convert","--image-opts","-O","raw",opts(k),str(path)])
            check(rc==0 and path.stat().st_size==size,"iSCSI readback failed")
            return path.read_bytes()
        phase="actual_read_and_write_contrast"
        for k in slots:
            check(hashlib.sha256(fetch(k,"before")).hexdigest()==original[k],"independent initial full-byte read")
        r["checks"].append("both_native_luns_readable_exact_bytes")
        def direct_write(k,want):
            # Native API already proved both LUN bindings, extent policy, and
            # exact full input bytes. Use the independent libiscsi primitive,
            # not QEMU's write-protection admission logic.
            binary=pathlib.Path(os.environ["FOUNDRY_FIXTURE_DIRECT_WRITE"]).resolve()
            check(binary.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve() and binary.name=="fdy-direct-write10" and binary.is_file(),"exact owned direct probe")
            check(hashlib.sha256(binary.read_bytes()).hexdigest()==os.environ["FOUNDRY_FIXTURE_DIRECT_WRITE_SHA256"],"direct probe digest")
            r["slots"][k]["direct_probe_sha256"]=os.environ["FOUNDRY_FIXTURE_DIRECT_WRITE_SHA256"]
            rc,msg=client([str(binary),"127.0.0.1:"+str(port),base+":"+run+k,iqn,"ro" if want else "rw"])
            r["slots"][k]["write_attempt_exit"]=rc
            try: obs=json.loads(msg)
            except ValueError: raise ValueError("direct write observation unavailable")
            r["slots"][k]["direct_write"]=obs
            check(rc==0 and obs["connected"] and obs["write_dispatches"]==1 and obs["task_present"] and obs["exact_write10_cdb"] and obs["logout"],"bounded direct write oracle")
            if want:
                check(obs["status"]==2 and obs["sense_key"]==7 and obs["raw_sense_valid"] and obs["raw_sense_matches_library"],"complete consistent target data-protect response not observed")
            else:
                check(obs["status"]==0,"writable direct positive control")
            return obs
        ro=direct_write("dataa",True)
        strict_sense=(ro["ascq"]>>8)==0x27
        r["strict_write_protected_sense"]=strict_sense
        r["slots"]["dataa"]["write_denial"]="SCSI_CHECK_CONDITION_DATA_PROTECT_WRITE_PROTECTED" if strict_sense else "DATA_PROTECT_OTHER_ASC_UNQUALIFIED"
        observed_ro=hashlib.sha256(fetch("dataa","after")).hexdigest()
        r["slots"]["dataa"]["source_after_sha256"]=observed_ro
        check(observed_ro==original["dataa"],"protected bytes changed")
        ds(vol["dataa"],True)
        r["checks"].append("native_readonly_lun_refuses_write_and_preserves_bytes" if strict_sense else "native_data_protect_other_asc_bytes_preserved")
        # A known target refusal plus independently unchanged bytes allows the
        # separate owned writable control and cleanup to run, not acceptance.
        # Unknown response, unexpected GOOD, or any byte drift stops here.
        direct_write("datab",False)
        expected=b"Z"*512+(d/"datab.raw").read_bytes()[512:]
        observed=fetch("datab","after")
        check(observed==expected,"positive control exact byte readback")
        r["slots"]["datab"]["source_after_sha256"]=hashlib.sha256(observed).hexdigest()
        r["checks"].append("native_writable_control_exact_changed_bytes")
        # Re-read source after independent sibling write.
        check(hashlib.sha256(fetch("dataa","final")).hexdigest()==original["dataa"],"cross-slot isolation")
        ds(vol["dataa"],True);ds(vol["datab"],False)
        check(not c.vm_rows(run),"unexpected VM attachment")
        r["checks"].append("source_isolated_after_sibling_write")
        phase="retire_owned_service_and_resources";c.phase=phase
        for _ in range(30):
            if c.call("iscsi.global.sessions",[])==[]:break
            time.sleep(1)
        check(c.call("iscsi.global.sessions",[])==[],"client sessions not retired")
        service("STOP");check(c.call("service.started",["iscsitarget"]) is False,"service still active")
        for k,(ext,target,assoc) in ids.items():
            x=row("iscsi.targetextent",assoc)
            check(x["target"]==target and x["extent"]==ext and x["lunid"]==0,"association drift")
            check(c.call("iscsi.targetextent.delete",[assoc,False]) is True,"delete association")
            check(row("iscsi.target",target)["name"]==run+k,"target drift")
            check(c.call("iscsi.target.delete",[target,False,False]) is True,"delete target")
            x=row("iscsi.extent",ext);check(x["disk"]=="zvol/"+vol[k] and x["ro"] is slots[k],"extent drift")
            check(c.call("iscsi.extent.delete",[ext,False,False]) is True,"delete extent")
            ds(vol[k],slots[k])
        check(row("iscsi.initiator",ini["id"])["initiators"]==[iqn],"initiator drift")
        check(c.call("iscsi.initiator.delete",[ini["id"]]) is True,"delete initiator")
        check(row("iscsi.portal",portal["id"])["listen"]==portal["listen"],"portal drift")
        check(c.call("iscsi.portal.delete",[portal["id"]]) is True,"delete portal")
        for q in queries:check(c.call(q+".query",[])==[],"native resource residue")
        for path in (*vol.values(),stage):
            c.call("pool.dataset.delete",[path,{"recursive":False,"force":False}])
            check(not c.dataset(path),"owned dataset residue")
        r["checks"].append("owned_retirement_cleanup")
        r.update(classification="EXECUTED_PASSED" if strict_sense else "OBSERVED_UNQUALIFIED",oracleSatisfied=strict_sense,cleanup=True)
    except Exception as e:
        r["failure"]={"class":type(e).__name__,"phase":phase,"method":c.method if c else "connect"}
        if type(e) in (ValueError,TimeoutError):r["failure"]["label"]=str(e)[:160]
    finally:
        if c:
            r["ambiguous_mutation"]=c.ambiguous_method;r["conversion_observations"]=c.conversion_observations
            try:
                if c.ws is not None:c.ws.close()
            except Exception:pass
        a.out.write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
    return 0 if r["oracleSatisfied"] else 1
if __name__=="__main__":raise SystemExit(main())

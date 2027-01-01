#!/usr/bin/env python3
"""Disposable native VM lifecycle probe, using the existing Foundry lab."""
import argparse,base64,hashlib,http.client,json,os,pathlib,re,ssl,struct,time
from truenas_middleware_ddp_probe import WebSocket,ddp_call,wait_for
from tools.foundry_native_compute import inspect_native,PROFILE_PATH
from tools.foundry_workload_artifact import canonical_digest
from tools.foundry_retained_state import inspect_layout,state_contract

def sha(p):
    with open(p,"rb") as f:return "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()
def check(v,label):
    if not v:raise ValueError(label)
READ_ONLY=frozenset({"system.version","core.get_methods","core.get_jobs","filesystem.stat","pool.dataset.query","vm.query","vm.status","vm.device.query","vm.device.disk_choices"})
class Native:
    def __init__(self,a,pw):
        self.a=a;self.pw=pw;self.seq=0;self.method="connect"
        self.ws=None;self.refreshes=[];self.ambiguous_method=None;self.job_failure=None;self.phase="connect";self.conversion_observations=[];self.console_observations=[]
        self._connect()
    def _raw(self,method,params):
        self.method=method;self.seq+=1
        return ddp_call(self.ws,str(self.seq),method,params)
    def _connect(self):
        self.method="connect"
        self.ws=WebSocket(self.a.host,self.a.port,timeout=20,tls=self.a.tls)
        self.ws.send_json({"msg":"connect","version":"1","support":["1"]})
        check(wait_for(self.ws,lambda m:m.get("msg") in ("connected","failed")).get("msg")=="connected","connect")
        auth=self._raw("auth.login_ex",[{"mechanism":"PASSWORD_PLAIN","username":"truenas_admin","password":self.pw}])
        check(auth.get("response_type")=="SUCCESS","auth")
        check(self._raw("system.version",[]).removeprefix("TrueNAS-")=="25.10.7","exact release on connection")
    def refresh(self,reason):
        if self.ws is not None:
            try:self.ws.close()
            except OSError:pass
        self.ws=None
        self._connect()
        self.refreshes.append(reason)
    def call(self,method,params):
        try:return self._raw(method,params)
        except (EOFError,OSError):
            if method not in READ_ONLY:
                # Apply may already have happened: never replay a mutation.
                self.ambiguous_method=method
                raise
            self.refresh("read-only:"+method)
            # Exactly one retry, and only after fresh target/version authentication.
            return self._raw(method,params)
    def job(self,j,expected):
        check(type(j) is int,"expected job id")
        check(expected in {"filesystem.put","vm.device.convert"},"bounded job method")
        for _ in range(300):
            row=self.call("core.get_jobs",[[["id","=",j]],{"get":True}])
            check(row.get("id")==j and row.get("method")==expected,"job identity mismatch")
            if row["state"]=="SUCCESS":return row.get("result")
            if row["state"] in ("FAILED","ABORTED"):
                # Never retain raw error, arguments, exception text or paths.
                raw=" ".join(str(row.get(k) or "") for k in ("error","exception")).lower()
                kinds=(("ENOSPC",("no space left","enospc","disk quota")),("ENOENT",("no such file","enoent","does not exist")),("EACCES",("permission denied","eacces","operation not permitted")),("EINVAL",("invalid argument","einval")),("IMAGE",("qemu-img","image format","backing file")),("IO",("input/output error","broken pipe","connection reset")))
                kind=next((k for k,terms in kinds if any(term in raw for term in terms)),"UNCLASSIFIED")
                self.job_failure={"id":j,"method":expected,"state":row["state"],"category":kind,"phase":self.phase}
                raise ValueError("native asynchronous job failed")
            time.sleep(1)
        self.job_failure={"id":j,"method":expected,"state":"TIMEOUT","category":"TIMEOUT","phase":self.phase}
        raise TimeoutError("job timeout")
    def upload(self,local,remote):
        self.method="filesystem.put"
        boundary="foundry-disposable-image-upload"
        prefix=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"data\"\r\nContent-Type: application/json\r\n\r\n".encode()
          +json.dumps({"method":"filesystem.put","params":[remote]}).encode()
          +f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{local.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode())
        suffix=f"\r\n--{boundary}--\r\n".encode()
        auth=base64.b64encode(("truenas_admin:"+self.pw).encode()).decode()
        # Same isolated loopback-only synthetic transport as existing lab.
        if self.a.tls:conn=http.client.HTTPSConnection(self.a.host,self.a.port,timeout=120,context=ssl._create_unverified_context())
        else:conn=http.client.HTTPConnection(self.a.host,self.a.port,timeout=120)
        try:
            conn.putrequest("POST","/_upload/")
            conn.putheader("Authorization","Basic "+auth)
            conn.putheader("Content-Type","multipart/form-data; boundary="+boundary)
            conn.putheader("Content-Length",str(len(prefix)+local.stat().st_size+len(suffix)))
            conn.endheaders();conn.send(prefix)
            with local.open("rb") as f:
                while data:=f.read(1024*1024):conn.send(data)
            conn.send(suffix)
            response=conn.getresponse()
            check(response.status//100==2,"upload http status")
            job=json.loads(response.read(65536))["job_id"]
        finally:conn.close()
        self.job(job,"filesystem.put")
        stat=self.call("filesystem.stat",[remote])
        check(stat["type"]=="FILE" and stat["size"]==local.stat().st_size,"staged size mismatch")
    def convert_owned(self,source,path,source_size,volume_size,attempts=60):
        # The exact release validates the dataset AND its /dev/zvol node.
        # disk_choices reads actual /dev/zvol + sysfs, not just ZFS metadata.
        # Poll only the read-only readiness predicate; dispatch convert once.
        check(type(attempts) is int and 1<=attempts<=60,"bounded readiness polling")
        m=re.fullmatch(r"rdtepool/(fdy[0-9]+)(config|dataa|datab|system)",path)
        check(m is not None,"owned conversion destination")
        stem,slot=m.groups()
        check(stem=="fdy"+os.environ.get("GITHUB_RUN_ID",""),"conversion run ownership")
        allowed=([f"/mnt/rdtepool/{stem}stage/system{i}.qcow2" for i in (1,2)] if slot=="system"
                 else [f"/mnt/rdtepool/{stem}stage/{slot}.raw"])
        check(source in allowed,"owned conversion source")
        check(type(source_size) is int and source_size>0 and type(volume_size) is int and volume_size>0,"conversion sizes")
        dest="/dev/zvol/"+path
        obs={"phase":self.phase,"dataset_observed":False,"source_observed":False,"device_observed":False,"polls":0,"missing_device_observations":0,"dispatches":0,"result":"PENDING"}
        self.conversion_observations.append(obs)
        def verify_source():
            st=self.call("filesystem.stat",[source])
            check(st.get("type")=="FILE" and st.get("realpath")==source and st.get("size")==source_size,"conversion staged source identity")
            obs["source_observed"]=True
        def verify_dataset():
            rows=self.dataset(path)
            check(len(rows)==1 and rows[0].get("id")==path and rows[0].get("type")=="VOLUME","conversion dataset identity")
            prop=rows[0].get("volsize")
            check(isinstance(prop,dict) and prop.get("parsed")==volume_size,"conversion dataset size")
            obs["dataset_observed"]=True
        verify_source()
        for i in range(attempts):
            obs["polls"]=i+1
            verify_dataset()
            choices=self.call("vm.device.disk_choices",[])
            check(isinstance(choices,dict),"disk choice response type")
            if dest in choices:
                check(choices[dest]==path,"conversion device identity")
                obs["device_observed"]=True
                break
            obs["missing_device_observations"]+=1
            if i+1<attempts:time.sleep(1)
        if not obs["device_observed"]:
            obs["result"]="DEVICE_NOT_READY"
            raise TimeoutError("owned zvol not observable before conversion")
        verify_source()
        verify_dataset()
        obs["dispatches"]=1
        obs["result"]="DISPATCHED"
        jid=self.call("vm.device.convert",[{"source":source,"destination":dest}])
        obs["job_id"]=jid if type(jid) is int else None
        check(self.job(jid,"vm.device.convert") is True,"conversion result")
        obs["result"]="SUCCESS"
    def dataset(self,path):return self.call("pool.dataset.query",[[["id","=",path]]])
    def vm_rows(self,name):return self.call("vm.query",[[["name","=",name]]])
    def status(self,vm):return self.call("vm.status",[vm])["state"]
    def wait_state(self,vm,target):
        for _ in range(120):
            if self.status(vm)==target:return
            time.sleep(1)
        raise TimeoutError("vm state transition")
    def console(self,vm,nonce,version=None):
        # A shell token is issued exactly once on a fresh, independent
        # authenticated session. Keep its issuer alive until shell closure.
        # Never replay an issuance or attach after an ambiguous transport loss.
        self.method="vm.console.token_session"
        issuer=None;shell=None
        obs={"phase":self.phase,"vm_id":vm,"token_issued":False,"connected":False,
             "marker_observed":False,"detach_sent":False,"server_close_observed":False,
             "result":"FAILED","category":"UNCLASSIFIED"}
        self.console_observations.append(obs)
        def frame():
            b1,b2=shell._read_exact(2)
            op=b1&15;n=b2&127
            if n==126:n=struct.unpack("!H",shell._read_exact(2))[0]
            if n==127:n=struct.unpack("!Q",shell._read_exact(8))[0]
            check(n<=1024*1024,"bounded console frame")
            mask=shell._read_exact(4) if b2&128 else None
            data=shell._read_exact(n)
            if mask:data=bytes(b^mask[i%4] for i,b in enumerate(data))
            return op,data
        try:
            issuer=Native(self.a,self.pw)
            self.method="auth.generate_token"
            try:
                token=issuer.call("auth.generate_token",[300,{},False,True])
            except (EOFError,OSError):
                self.ambiguous_method="auth.generate_token"
                raise
            obs["token_issued"]=True
            self.method="vm.console"
            self.refreshes.append("independent-single-use-console-token")
            shell=WebSocket(self.a.host,self.a.port,path="/websocket/shell",timeout=5,tls=self.a.tls)
            shell.send_json({"token":token,"options":{"vm_id":vm}})
            prefix=(rb"FDY_OCI "+re.escape(nonce.encode())+b" "+re.escape(version.encode())) if version else (rb"FOUNDRY_FIXTURE "+re.escape(nonce.encode()))
            pattern=re.compile(prefix+rb" ([0-9a-f-]{36}) RETAINED LOCKED")
            buf=bytearray();deadline=time.monotonic()+240
            while time.monotonic()<deadline:
                try:op,data=frame()
                except TimeoutError:continue
                if op==8:
                    obs["category"]="CLOSED_BEFORE_MARKER"
                    raise EOFError("console closed")
                if op==9:shell._send_frame(10,data);continue
                if op==1:
                    try:message=json.loads(data)
                    except (ValueError,UnicodeError):continue
                    if isinstance(message,dict) and message.get("msg")=="connected":
                        obs["connected"]=True
                    if isinstance(message,dict) and message.get("msg")=="failed":
                        obs["category"]="SHELL_AUTH_REFUSED"
                        raise ValueError("shell authentication refused")
                if op==2:
                    buf.extend(data)
                    if len(buf)>65536:del buf[:-65536]
                    if b"active console session" in buf.lower():
                        obs["category"]="VIRSH_CONSOLE_BUSY"
                        raise ValueError("native console already attached")
                    match=pattern.search(buf)
                    if match:
                        obs["marker_observed"]=True
                        boot=match.group(1).decode()
                        # TrueNAS 25.10.7 starts an ordinary virsh console without
                        # --force. Exit that client using its default Ctrl-] escape
                        # rather than racing asynchronous websocket worker cleanup.
                        self.method="vm.console.detach"
                        shell._send_frame(2,b"\x1d")
                        obs["detach_sent"]=True
                        detach_deadline=time.monotonic()+30
                        while time.monotonic()<detach_deadline:
                            try:op,data=frame()
                            except TimeoutError:continue
                            if op==9:shell._send_frame(10,data);continue
                            if op==8:
                                obs["server_close_observed"]=True
                                obs["result"]="SUCCESS";obs["category"]="NONE"
                                return boot
                        obs["category"]="DETACH_CLOSE_TIMEOUT"
                        raise TimeoutError("native console detach not confirmed")
            obs["category"]="MARKER_TIMEOUT"
            raise TimeoutError("retained locked guest nonce absent")
        except (EOFError,OSError) as exc:
            if obs["category"]=="UNCLASSIFIED":
                obs["category"]="TRANSPORT_LOST_AFTER_DETACH" if obs["detach_sent"] else ("TRANSPORT_LOST_BEFORE_MARKER" if obs["token_issued"] else "TOKEN_SESSION_TRANSPORT_LOST")
            raise
        finally:
            try:
                if shell is not None:shell.close()
            finally:
                if issuer is not None and issuer.ws is not None:issuer.ws.close()
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--host",required=True);p.add_argument("--port",type=int,required=True)
    p.add_argument("--tls",action="store_true");p.add_argument("--password-file",type=pathlib.Path,required=True)
    p.add_argument("--pool",required=True);p.add_argument("--artifact-dir",type=pathlib.Path,required=True)
    p.add_argument("--out",type=pathlib.Path,required=True);p.add_argument("--plan-only",action="store_true")
    a=p.parse_args();d=a.artifact_dir
    check(os.environ.get("GITHUB_ACTIONS")=="true" and a.host=="127.0.0.1" and a.pool=="rdtepool","disposable lab only")
    registry_path=d/"registry-replay.json"
    registry=json.loads(registry_path.read_text()) if registry_path.is_file() else None
    if registry:
        check(not a.plan_only,"registry input requires live fixture lab")
        check(registry["schema"]=="public-native-registry-replay/v1" and registry["source_sha"]=="5a91bac3795813f5b73ae1282e99cb31c791c8fb","exact public producer")
        check(registry["repository"]=="ghcr.io/sempersupra/foundry-native-vm-fixture","fixed registry namespace")
        nonce="fdy46445267839.1"
        replay=None
        run_nonce="fdy"+os.environ["GITHUB_RUN_ID"]
        check(re.fullmatch(r"fdy[0-9]+",run_nonce),"run scope")
        stage=a.pool+"/"+run_nonce+"stage";name=run_nonce
        slots={k:a.pool+"/"+run_nonce+k for k in ("config","dataa","datab")}
        sysvol=a.pool+"/"+run_nonce+"system"
        spec=json.loads((d/"fixture-retained.json").read_text())
        profile=json.loads(PROFILE_PATH.read_text())
        releases=[]
        pins=[("0.0.1-rdte.46445267839.1","sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4","sha256:dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b"),("0.0.2-rdte.46445267839.1","sha256:e06147721fb7fb11ebf7f7e46b0fb6946685b121018ef1171e184d90cc872303","sha256:f69e0c3debf2d204b1f7742e03940999e73fc1a8205a80559a67409c5af5cce5")]
        check(len(registry["versions"])==2,"two pinned releases")
        for i,(tag,manifest,disk) in enumerate(pins,1):
            item=registry["versions"][i-1]
            rel=json.loads((d/f"v{i}"/"release.json").read_text())
            art=d/f"v{i}"/"system.qcow2"
            check(item=={"tag":tag,"digest":manifest,"system_sha256":disk},"exact admitted pair")
            check(rel["version"]==tag and rel["source_sha"]==registry["source_sha"] and sha(art)==disk==rel["envelope"]["artifact"]["sha256"],"exact release SYSTEM")
            check(rel["envelope"]["target"]=={"adapter":"truenas-native-vm","platform":"truenas","version":"25.10.7","profile_sha256":canonical_digest(profile)},"exact release target")
            check(inspect_layout(rel["envelope"],rel["retained_layout"])["materialization_identity"]==rel["materialization_identity"],"release contract")
            releases.append((art,tag,manifest,rel))
        envelope=releases[0][3]["envelope"];layout=state_contract(releases[0][3]["retained_layout"])
        check(state_contract(releases[1][3]["retained_layout"])==layout,"same retained contract")
        check(layout["configuration_recipe_sha256"]==canonical_digest(spec),"retained fixture identity")
        for k,v in spec.items():
            check(k in slots and sha(d/(k+".raw"))=="sha256:"+v["sha256"],"retained full bytes")
        check(set(spec)==set(slots),"retained slot set")
        artifact=releases[0][0]
    else:
        nonce=(d/"fixture-nonce").read_text().strip()
        replay=json.loads((d/"replay-source.json").read_text()) if (d/"replay-source.json").is_file() else None
        run_nonce="fdy"+os.environ["GITHUB_RUN_ID"]
        check(re.fullmatch(r"fdy[0-9]+",run_nonce) and re.fullmatch(r"fdy[0-9]+",nonce),"run scope")
        check(nonce==("fdy"+str(replay["run_id"]) if replay else run_nonce),"artifact boot nonce")
        # Artifact identity and run-owned native resource namespace are independent.
        stage=a.pool+"/"+run_nonce+"stage";name=run_nonce
        slots={k:a.pool+"/"+run_nonce+k for k in ("config","dataa","datab")}
        sysvol=a.pool+"/"+run_nonce+"system"
        spec=json.loads((d/"fixture-retained.json").read_text())
        artifact=d/"system.qcow2";digest=sha(artifact)
        check(digest=="sha256:"+(d/"system.sha256").read_text().strip(),"exact SYSTEM bytes")
        for k,s in spec.items():check(sha(d/(k+".raw"))=="sha256:"+s["sha256"],"fixture digest")
        profile=json.loads(PROFILE_PATH.read_text())
        recipe=canonical_digest({n:sha(pathlib.Path(__file__).with_name(n)) for n in ("build.sh","guest-build.sh","fixture-probe","fixture-probe.service","native-probe.py")})
        layout=state_contract({"schema":"foundry-retained-state-contract/v1","runtime":{"policy":"disposable","rebuild_recipe_sha256":recipe},"scratch_policy":"disposable","secret_policy":"external-references-only","configuration_recipe_sha256":canonical_digest(spec),"retained":[{"slot":k,"role":"user-config" if k=="config" else "user-files","ownership":"independent","retention":"retain-data","schema_sha256":canonical_digest(s)} for k,s in spec.items()]})
        envelope={"schema":"foundry-workload-artifact/v1","product_id":"linux-storage-fixture","kind":"vm","build_sha256":canonical_digest({"recipe":recipe,"packages":sha(d/"package-versions.txt"),"base":(d/"base.sha256").read_text().strip()}),"target":{"adapter":"truenas-native-vm","platform":"truenas","version":"25.10.7","profile_sha256":canonical_digest(profile)},"artifact":{"format":"qcow2","sha256":digest},"data":{"policy":"retain-data","contract_sha256":canonical_digest(layout)}}
        if replay:
            prior=json.loads((d/"artifact-contract.json").read_text())
            original_layout=state_contract(prior["retained_layout"])
            original=prior["envelope"]
            check(prior["scope"]=="synthetic-native-vm-substrate-only" and prior["classification"]=="SOURCE_CONSISTENT_ONLY","fixture manifest scope")
            check(original_layout["retained"]==layout["retained"] and original_layout["configuration_recipe_sha256"]==layout["configuration_recipe_sha256"],"reconstructed sentinel contract")
            check(original["target"]==envelope["target"] and original["artifact"]==envelope["artifact"] and original["product_id"]=="linux-storage-fixture","original artifact and exact target binding")
            envelope,layout=original,original_layout
        releases=[(artifact,None,None,{"envelope":envelope,"retained_layout":layout})]
    inspected=inspect_layout(envelope,layout)
    r={"classification":"ORACLE_FAILURE","oracleSatisfied":False,"scope":"synthetic-native-vm-substrate-only","target":"25.10.7","envelope":envelope,"retained_layout":layout,"source_inspection":inspected,"checks":[],"boot_ids":[],"native_cleanup":False,"replay_source":replay,"registry_replay":registry,"version_observations":[]}
    if a.plan_only:
        r.update(classification="SOURCE_CONSISTENT_ONLY",oracleSatisfied=False)
        a.out.write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
        return 0
    c=None
    try:
        c=Native(a,a.password_file.read_text().strip())
        check(c.call("system.version",[]).removeprefix("TrueNAS-")=="25.10.7","exact release")
        methods=c.call("core.get_methods",[])
        check(isinstance(methods,dict),"method census")
        for op in ("ENSURE_RUNNING","ENSURE_STOPPED","ENSURE_ABSENT"):
            check(inspect_native(profile,adapter="truenas-native-vm",version="25.10.7",observed_methods=list(methods),operation=op)["status"]=="SOURCE_COMPATIBLE_ONLY","source profile mismatch")
        for m in ("vm.create","vm.device.create","vm.device.query","vm.device.convert","vm.device.disk_choices","vm.status","filesystem.stat","pool.dataset.create","pool.dataset.delete"):
            check(m in methods,"native capability missing "+m)
        check(not c.vm_rows(name),"preexisting vm")
        for path in (stage,sysvol,*slots.values()):check(not c.dataset(path),"preexisting storage")
        r["checks"].append("observed_exact_target_and_absent_owned_namespace")
        c.phase="create_stage"
        c.call("pool.dataset.create",[{"name":stage,"type":"FILESYSTEM","exec":"OFF","share_type":"GENERIC"}])
        remote="/mnt/"+stage+"/"
        for i,(art,tag,manifest,rel) in enumerate(releases,1):
            c.phase="upload_system_v"+str(i)
            c.upload(art,remote+"system"+str(i)+".qcow2")
            r["checks"].append(c.phase+"_verified_size")
        for k,path in slots.items():
            c.phase="upload_"+k
            c.upload(d/(k+".raw"),remote+k+".raw")
            c.phase="create_"+k
            c.call("pool.dataset.create",[{"name":path,"type":"VOLUME","volsize":spec[k]["size"],"sparse":True}])
            c.phase="convert_"+k
            c.convert_owned(remote+k+".raw",path,(d/(k+".raw")).stat().st_size,spec[k]["size"])
        check(all(c.dataset(path) for path in slots.values()),"retained creation readback")
        r["checks"].append("three_independent_retained_zvols")
        def realize(index,phase):
            art,tag,manifest,rel=releases[index-1]
            c.phase=phase+"_create_system"
            check(not c.vm_rows(name) and not c.dataset(sysvol),"stale plan")
            check(all(c.dataset(path) for path in slots.values()),"retained missing")
            c.call("pool.dataset.create",[{"name":sysvol,"type":"VOLUME","volsize":6*1024**3,"sparse":True}])
            c.phase=phase+"_convert_system"
            c.convert_owned(remote+"system"+str(index)+".qcow2",sysvol,art.stat().st_size,6*1024**3)
            c.phase=phase+"_create_vm"
            vm=c.call("vm.create",[{"name":name,"description":"Disposable Foundry native VM fixture","vcpus":1,"cores":1,"threads":1,"memory":1536,"cpu_mode":"HOST-MODEL","autostart":False,"ensure_display_device":False,"time":"UTC","bootloader":"UEFI","enable_secure_boot":False,"suspend_on_snapshot":False,"shutdown_timeout":45}])["id"]
            paths=[sysvol,*slots.values()]
            for i,path in enumerate(paths):
                c.call("vm.device.create",[{"vm":vm,"attributes":{"dtype":"DISK","type":"VIRTIO","path":"/dev/zvol/"+path,"create_zvol":False},"order":100+100*i}])
            def bindings():
                devices=c.call("vm.device.query",[[["vm","=",vm]]])
                return sorted(x["attributes"]["path"] for x in devices if x["attributes"]["dtype"]=="DISK")
            check(bindings()==sorted("/dev/zvol/"+p for p in paths),"native binding readback")
            check(c.status(vm)=="STOPPED","unexpected initial vm state")
            c.call("vm.start",[vm,{"overcommit":False}]);c.wait_state(vm,"RUNNING")
            c.phase=phase+"_console"
            boot=c.console(vm,nonce,tag)
            check(boot not in r["boot_ids"],"fresh boot required");r["boot_ids"].append(boot)
            r["checks"].append("guest_console_locked_retained_full_bytes")
            # The management DDP session is idle while observing the separate console.
            # A new authenticated connection prevents using a possibly expired socket.
            c.refresh("after-console")
            rows=c.vm_rows(name)
            check(len(rows)==1 and rows[0]["id"]==vm,"post-console VM identity")
            check(c.status(vm)=="RUNNING" and bindings()==sorted("/dev/zvol/"+p for p in paths),"repeat observation mismatch")
            r["checks"].append("running_binding_repeat_observation")
            r["version_observations"].append({"phase":phase,"tag":tag,"digest":manifest,"system_sha256":rel["envelope"]["artifact"]["sha256"],"boot_id":boot})
            if registry and phase=="update":
                c.phase="same_digest_repeat_observation"
                check(c.console(vm,nonce,tag)==boot,"same admitted version changed boot")
                c.refresh("after-noop-console")
                check(len(c.vm_rows(name))==1 and c.vm_rows(name)[0]["id"]==vm and c.status(vm)=="RUNNING" and bindings()==sorted("/dev/zvol/"+p for p in paths),"same digest repeat observation")
                r["checks"].append("same_digest_noop_observed_without_mutation")
            c.phase=phase+"_stop"
            c.call("vm.stop",[vm,{"force":False,"force_after_timeout":False}]);c.wait_state(vm,"STOPPED")
            c.phase=phase+"_retire"
            c.call("vm.delete",[vm,{"zvols":False,"force":False}])
            check(not c.vm_rows(name),"vm removal readback")
            check(c.dataset(sysvol) and all(c.dataset(path) for path in slots.values()),"associated deletion violated retention")
            c.call("pool.dataset.delete",[sysvol,{"recursive":False,"force":False}])
            check(not c.dataset(sysvol),"owned SYSTEM cleanup")
            r["checks"].append("retire_vm_retain_all_three_slots")
        realize(1,"install");realize(2 if registry else 1,"update")
        if registry:realize(1,"rollback")
        r["checks"].append("replacement_fresh_boot_retained_full_bytes")
        check(not c.vm_rows(name),"vm still exists")
        c.phase="owned_cleanup"
        for path in slots.values():c.call("pool.dataset.delete",[path,{"recursive":False,"force":False}])
        c.call("pool.dataset.delete",[stage,{"recursive":False,"force":False}])
        check(not any(c.dataset(path) for path in (stage,sysvol,*slots.values())),"native residue")
        r.update(classification="SUPPORTED",oracleSatisfied=True,native_cleanup=True)
    except Exception as e:
        r["failure"]={"class":type(e).__name__,"method":c.method if c else "connect","completed_checks":len(r["checks"])}
        if type(e) in (ValueError,TimeoutError):r["failure"]["label"]=str(e)[:160]
        # No blind retry: outer lab disposes its own synthetic instance.
    finally:
        if c:
            r["last_phase"]=c.phase
            r["native_job_failure"]=c.job_failure
            r["conversion_observations"]=c.conversion_observations
            r["management_session_refreshes"]=c.refreshes
            r["console_observations"]=c.console_observations
            r["ambiguous_mutation"]=c.ambiguous_method
            r["reconcile_required"]=c.ambiguous_method is not None
            try:
                if c.ws is not None:c.ws.close()
            except Exception:pass
        a.out.write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
    return 0 if r["oracleSatisfied"] else 1
if __name__=="__main__":raise SystemExit(main())

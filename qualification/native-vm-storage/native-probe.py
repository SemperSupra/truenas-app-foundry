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
READ_ONLY=frozenset({"system.version","core.get_methods","core.get_jobs","filesystem.stat","pool.dataset.query","vm.query","vm.status","vm.device.query"})
class Native:
    def __init__(self,a,pw):
        self.a=a;self.pw=pw;self.seq=0;self.method="connect"
        self.ws=None;self.refreshes=[];self.ambiguous_method=None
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
    def job(self,j):
        check(type(j) is int,"expected job id")
        for _ in range(300):
            row=self.call("core.get_jobs",[[["id","=",j]],{"get":True}])
            if row["state"]=="SUCCESS":return row.get("result")
            check(row["state"] not in ("FAILED","ABORTED"),"job failed")
            time.sleep(1)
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
        self.job(job)
        stat=self.call("filesystem.stat",[remote])
        check(stat["type"]=="FILE" and stat["size"]==local.stat().st_size,"staged size mismatch")
    def dataset(self,path):return self.call("pool.dataset.query",[[["id","=",path]]])
    def vm_rows(self,name):return self.call("vm.query",[[["name","=",name]]])
    def status(self,vm):return self.call("vm.status",[vm])["state"]
    def wait_state(self,vm,target):
        for _ in range(120):
            if self.status(vm)==target:return
            time.sleep(1)
        raise TimeoutError("vm state transition")
    def console(self,vm,nonce):
        self.method="vm.console"
        token=self.call("auth.generate_token",[300,{},False])
        shell=WebSocket(self.a.host,self.a.port,path="/websocket/shell",timeout=5,tls=self.a.tls)
        try:
            shell.send_json({"token":token,"options":{"vm_id":vm}})
            pattern=re.compile(rb"FOUNDRY_FIXTURE "+nonce.encode()+rb" ([0-9a-f-]{36}) RETAINED LOCKED")
            buf=bytearray();deadline=time.monotonic()+240
            while time.monotonic()<deadline:
                try:b1,b2=shell._read_exact(2)
                except TimeoutError:continue
                op=b1&15;n=b2&127
                if n==126:n=struct.unpack("!H",shell._read_exact(2))[0]
                if n==127:n=struct.unpack("!Q",shell._read_exact(8))[0]
                check(n<=1024*1024,"bounded console frame")
                mask=shell._read_exact(4) if b2&128 else None
                data=shell._read_exact(n)
                if mask:data=bytes(b^mask[i%4] for i,b in enumerate(data))
                if op==8:raise EOFError("console closed")
                if op==9:shell._send_frame(10,data);continue
                if op==2:
                    buf.extend(data)
                    if len(buf)>65536:del buf[:-65536]
                    match=pattern.search(buf)
                    if match:return match.group(1).decode()
            raise TimeoutError("retained locked guest nonce absent")
        finally:shell.close()
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--host",required=True);p.add_argument("--port",type=int,required=True)
    p.add_argument("--tls",action="store_true");p.add_argument("--password-file",type=pathlib.Path,required=True)
    p.add_argument("--pool",required=True);p.add_argument("--artifact-dir",type=pathlib.Path,required=True)
    p.add_argument("--out",type=pathlib.Path,required=True);p.add_argument("--plan-only",action="store_true")
    a=p.parse_args();d=a.artifact_dir
    check(os.environ.get("GITHUB_ACTIONS")=="true" and a.host=="127.0.0.1" and a.pool=="rdtepool","disposable lab only")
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
    inspected=inspect_layout(envelope,layout)
    r={"classification":"ORACLE_FAILURE","oracleSatisfied":False,"scope":"synthetic-native-vm-substrate-only","target":"25.10.7","envelope":envelope,"retained_layout":layout,"source_inspection":inspected,"checks":[],"boot_ids":[],"native_cleanup":False,"replay_source":replay}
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
        for m in ("vm.create","vm.device.create","vm.device.query","vm.device.convert","vm.status","filesystem.stat","pool.dataset.create","pool.dataset.delete"):
            check(m in methods,"native capability missing "+m)
        check(not c.vm_rows(name),"preexisting vm")
        for path in (stage,sysvol,*slots.values()):check(not c.dataset(path),"preexisting storage")
        r["checks"].append("observed_exact_target_and_absent_owned_namespace")
        c.call("pool.dataset.create",[{"name":stage,"type":"FILESYSTEM","exec":"OFF","share_type":"GENERIC"}])
        remote="/mnt/"+stage+"/"
        c.upload(artifact,remote+"system.qcow2")
        for k,path in slots.items():
            c.upload(d/(k+".raw"),remote+k+".raw")
            c.call("pool.dataset.create",[{"name":path,"type":"VOLUME","volsize":spec[k]["size"],"sparse":True}])
            c.job(c.call("vm.device.convert",[{"source":remote+k+".raw","destination":"/dev/zvol/"+path}]))
        check(all(c.dataset(path) for path in slots.values()),"retained creation readback")
        r["checks"].append("three_independent_retained_zvols")
        def realize():
            check(not c.vm_rows(name) and not c.dataset(sysvol),"stale plan")
            check(all(c.dataset(path) for path in slots.values()),"retained missing")
            c.call("pool.dataset.create",[{"name":sysvol,"type":"VOLUME","volsize":6*1024**3,"sparse":True}])
            c.job(c.call("vm.device.convert",[{"source":remote+"system.qcow2","destination":"/dev/zvol/"+sysvol}]))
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
            boot=c.console(vm,nonce)
            check(boot not in r["boot_ids"],"fresh boot required");r["boot_ids"].append(boot)
            r["checks"].append("guest_console_locked_retained_full_bytes")
            # The management DDP session is idle while observing the separate console.
            # A new authenticated connection prevents using a possibly expired socket.
            c.refresh("after-console")
            rows=c.vm_rows(name)
            check(len(rows)==1 and rows[0]["id"]==vm,"post-console VM identity")
            check(c.status(vm)=="RUNNING" and bindings()==sorted("/dev/zvol/"+p for p in paths),"repeat observation mismatch")
            r["checks"].append("running_binding_repeat_observation")
            c.call("vm.stop",[vm,{"force":False,"force_after_timeout":False}]);c.wait_state(vm,"STOPPED")
            c.call("vm.delete",[vm,{"zvols":False,"force":False}])
            check(not c.vm_rows(name),"vm removal readback")
            check(c.dataset(sysvol) and all(c.dataset(path) for path in slots.values()),"associated deletion violated retention")
            c.call("pool.dataset.delete",[sysvol,{"recursive":False,"force":False}])
            check(not c.dataset(sysvol),"owned SYSTEM cleanup")
            r["checks"].append("retire_vm_retain_all_three_slots")
        realize();realize()
        r["checks"].append("replacement_fresh_boot_retained_full_bytes")
        check(not c.vm_rows(name),"vm still exists")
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
            r["management_session_refreshes"]=c.refreshes
            r["ambiguous_mutation"]=c.ambiguous_method
            r["reconcile_required"]=c.ambiguous_method is not None
            try:
                if c.ws is not None:c.ws.close()
            except Exception:pass
        a.out.write_text(json.dumps(r,indent=2,sort_keys=True)+"\n")
    return 0 if r["oracleSatisfied"] else 1
if __name__=="__main__":raise SystemExit(main())

#!/usr/bin/env python3
"""Public synthetic aMuTorrent repeat: exact API handler and readiness witness."""
from qualify_download_service_candidates import *
import qualify_download_service_candidates as previous

def amu(a,work,row,peer,tracker,good,meta,bad,stale,cleanup):
    row["phase"]="source_build"
    source=Path(a.upstream).resolve()
    assert lab.command("git","-C",str(source),"rev-parse","HEAD").stdout.strip()==AMU_REF
    row["reviewed_source"]=AMU_REF
    # Upstream source build; bind exact checked-out revision and resolve base
    # image, use the retained frontend lockfile. APK/PyPI inputs are not
    # fully pinned by upstream, so this is not a reproducible release artifact.
    base="node@sha256:4e5e4d771c83a7427bf92fa7706b43a3bb0e0374ff2583319a4af2e46e05e694";lab.command("docker","pull",base,timeout=300);row["execution_base"]=base
    d=(source/"Dockerfile").read_text()
    d=d.replace("FROM node:22-alpine","FROM "+base)
    if "COPY package.json tailwind.config.js build.mjs ./" not in d or "\nRUN npm install\n" not in d:raise RuntimeError("build recipe drift")
    d=d.replace("COPY package.json tailwind.config.js build.mjs ./","COPY package.json package-lock.json tailwind.config.js build.mjs ./").replace("\nRUN npm install\n","\nRUN npm ci\n")
    recipe=work/"Dockerfile";recipe.write_text(d)
    row["recipe_sha256"]=digest_file(recipe)
    row["frontend_lock_sha256"]=digest_file(source/"package-lock.json")
    row["server_lock_sha256"]=digest_file(source/"server/package-lock.json")
    row["upstream_ambient_package_resolution"]=True
    image="rdte-amutorrent-source:"+AMU_REF[:12]
    lab.command("docker","build","--label","org.opencontainers.image.revision="+AMU_REF,"-f",str(recipe),"-t",image,str(source),timeout=1200)
    row["built_image_id"]=lab.command("docker","image","inspect","--format","{{.Id}}",image).stdout.strip()
    row["phase"]="isolated_transmission"
    engine=work/"engine";engine.mkdir()
    c,v,downloads=transmission(engine,cleanup);row["backend_version"]=v
    name="rdte-amutorrent";cleanup.append(lambda:lab.command("docker","rm","-f",name,check=False))
    data=work/"data";data.mkdir();logs=work/"logs";logs.mkdir()
    pw=secret()
    env={"NODE_ENV":"production","PORT":"4000","WEB_AUTH_ENABLED":"true","WEB_AUTH_ADMIN_USERNAME":"rdteadmin","WEB_AUTH_PASSWORD":pw,
         "TRUSTED_PROXY_ENABLED":"false","DEMO_MODE":"false","TRANSMISSION_ENABLED":"true","TRANSMISSION_HOST":lab.CLIENT,"TRANSMISSION_PORT":"9091","TRANSMISSION_USERNAME":"rdte","TRANSMISSION_PASSWORD":"synthetic-only-fixture","TRANSMISSION_PATH":"/transmission/rpc","QBITTORRENT_ENABLED":"false","DELUGE_ENABLED":"false","AMULE_ENABLED":"false","RTORRENT_ENABLED":"false","RUCIO_ENABLED":"false"}
    # The exact upstream server starts HTTP in setup-only mode until
    # firstRunCompleted is true. Pre-provision one authorized synthetic
    # client in the documented persisted configuration, with auth enabled.
    config={"version":"1.0","firstRunCompleted":True,
            "server":{"host":"0.0.0.0","port":4000,"auth":{"enabled":True,"adminUsername":"rdteadmin","trustedProxy":{"enabled":False}}},
            "clients":[{"id":"rdte-transmission","type":"transmission","source":"env","name":"Synthetic Transmission","enabled":True,"host":lab.CLIENT,"port":9091,"username":"rdte","useSsl":False,"path":"/transmission/rpc"}]}
    cf=data/"config.json";cf.write_text(json.dumps(config));cf.chmod(0o600)
    row["provisioned_first_run_completed"]=True
    ef=work/"fixture.env";ef.write_text("".join(k+"="+v+"\n" for k,v in env.items()));ef.chmod(0o600)
    args=["docker","run","-d","--name",name,"--network",lab.LAB,"--ip",AMU_IP,"--dns","127.0.0.1","--user",f"{os.getuid()}:{os.getgid()}","--cap-drop","ALL","--security-opt","no-new-privileges","--env-file",str(ef),"-v",str(data)+":/usr/src/app/server/data","-v",str(logs)+":/usr/src/app/server/logs",image]
    lab.command(*args,timeout=120)
    url="http://"+AMU_IP+":4000";admin=HTTP(url)
    row["phase"]="authenticated_multiuser_service"
    lab.wait(lambda:HTTP(url).call("GET","/health")[0]==200,90)
    row["service_image_id"]=check_container(name,AMU_IP)
    row["native_web_status"]=HTTP(url).call("GET","/")[0]
    row["anonymous_denied"]=denied(*HTTP(url).json("GET","/api/v1/data/snapshot"))
    row["phase"]="service_admin_login"
    must(admin,"POST","/api/auth/login",{"username":"rdteadmin","password":pw})
    row["admin_login_verified"]=True
    row["setup_status"]=must(admin,"GET","/api/config/status").get("firstRun")
    if row["setup_status"] is not False:raise RuntimeError("native setup still incomplete")
    row["phase"]="native_rpc_differential"
    probe=r'''(async()=>{
      const out={};
      const rpc="http://"+process.env.TRANSMISSION_HOST+":"+process.env.TRANSMISSION_PORT+process.env.TRANSMISSION_PATH;
      for(const [key,body] of [["legacy",{method:"session-get",arguments:{}}],["jsonrpc",{jsonrpc:"2.0",id:1,method:"session_get",params:{}}]]){
        let headers={"Content-Type":"application/json","Authorization":"Basic "+Buffer.from(process.env.TRANSMISSION_USERNAME+":"+process.env.TRANSMISSION_PASSWORD).toString("base64")};
        try{
          let r=await fetch(rpc,{method:"POST",headers,body:JSON.stringify(body),signal:AbortSignal.timeout(8000)});
          if(r.status===409){headers["X-Transmission-Session-Id"]=r.headers.get("x-transmission-session-id");r=await fetch(rpc,{method:"POST",headers,body:JSON.stringify(body),signal:AbortSignal.timeout(8000)});}
          let data={};try{data=await r.json();}catch(e){}
          out[key]={http:r.status,legacy_success:data.result==="success",jsonrpc_success:data.jsonrpc==="2.0"&&!data.error&&!!data.result,version:data.arguments?.version??data.result?.version??null};
        }catch(e){out[key]={error_type:e.name};}
      }
      try{const C=require("./server/lib/transmission/TransmissionClient");const c=new C({host:process.env.TRANSMISSION_HOST,port:Number(process.env.TRANSMISSION_PORT),username:process.env.TRANSMISSION_USERNAME,password:process.env.TRANSMISSION_PASSWORD,path:process.env.TRANSMISSION_PATH});let v=await c.testConnection();out.native_adapter={success:v.success===true,version:v.version??null,error_class:v.success?null:(String(v.error).includes("RPC error")?"RPC":String(v.error).includes("Authentication")?"AUTH":String(v.error).includes("timeout")?"TIMEOUT":"OTHER")};}catch(e){out.native_adapter={error_type:e.name};}
      console.log(JSON.stringify(out));})()'''
    p=lab.command("docker","exec",name,"node","-e",probe,timeout=45,check=False)
    row["native_rpc_probe_exit"]=p.returncode
    try:row["native_rpc_probe"]=json.loads(p.stdout.splitlines()[-1])
    except (ValueError,IndexError):row["native_rpc_probe"]={"output_unparseable":True}
    row["phase"]="backend_health_and_snapshot"
    def snapshot(s):
        return must(s,"GET","/api/v1/data/snapshot").get("data",{})
    def backend_ready():
        hc,hv=HTTP(url).json("GET","/health")
        clients=hv.get("clients",{}) if isinstance(hv,dict) else {}
        row["health_clients"]={k:{"type":v.get("type"),"connected":v.get("connected")} for k,v in clients.items() if isinstance(v,dict)}
        q=snapshot(admin).get("stats",{}).get("instances",{})
        row["snapshot_instances"]={k:{"type":v.get("type"),"connected":v.get("connected")} for k,v in q.items() if isinstance(v,dict)}
        available=[k for k,v in clients.items() if v.get("type")=="transmission" and v.get("connected") is True]
        return available[0] if len(available)==1 else None
    try:iid=lab.wait(backend_ready,90)
    except RuntimeError:
        raw=lab.command("docker","logs",name,check=False)
        log=(raw.stdout+raw.stderr).lower()
        row["startup_diagnostic_counts"]={k:log.count(v) for k,v in {"auth":"authentication failed","connection":"connection failed","refused":"econnrefused","rpc":"rpc error","timeout":"timeout","disabled":"integration is disabled"}.items()}
        raise
    row["observed_instance_id"]=iid
    row["phase"]="create_separate_principals"
    users={}
    for user,caps in (("rdte_owner",["add_downloads","pause_resume"]),("rdte_delegate",["view_all_downloads","edit_all_downloads","pause_resume"]),("rdte_other",["add_downloads","pause_resume"]),("rdte_viewer",["view_all_downloads"])):
        p=secret()
        u=must(admin,"POST","/api/users",{"username":user,"password":p,"isAdmin":False,"capabilities":caps})["user"]
        s=HTTP(url);must(s,"POST","/api/auth/login",{"username":user,"password":p})
        users[user]=(u["id"],p,s)
    owner=users["rdte_owner"][2];agent=users["rdte_delegate"][2];other=users["rdte_other"][2];viewer=users["rdte_viewer"][2]
    row["independent_authenticated_principals"]=len(users)
    row["phase"]="actual_service_acquisition"
    # Exact handler uses fileData; docs say data.
    payload={"fileData":base64.b64encode(meta).decode(),"fileName":"fixture.torrent","instanceId":iid,"savePath":"/downloads"}
    code,v=owner.json("POST","/api/v1/downloads/torrent",payload)
    row["owner_add"]=sanitize_result(code,v)
    row["owner_add_response_type"]=v.get("type") if isinstance(v,dict) else None
    if not accepted(code,v) or (isinstance(v,dict) and v.get("type")=="error"):raise RuntimeError("owner torrent admission rejected")
    h=good.hex()
    def items(s):
        return {x.get("hash","").lower():x for x in snapshot(s).get("items",[]) if isinstance(x,dict)}
    lab.wait(lambda:h in c.status(),60);lab.wait(lambda:ready_file(downloads,NAME),100)
    lab.wait(lambda:h in items(owner),60)
    row["transfer_verified"]=bool(ready_file(downloads,NAME)) and peer.sent>=lab.SIZE and tracker.hits.get(good,0)>0
    row["owner_visible"]=h in items(owner)
    row["delegate_visible"]=h in items(agent)
    row["other_hidden"]=h not in items(other)
    row["viewer_visible"]=h in items(viewer)
    row["phase"]="authority_negatives"
    req={"items":[{"fileHash":h,"instanceId":iid}]}
    def raw_status():
        v=c.jsonrpc("torrent_get",{"fields":["hash_string","status"]})
        return {x["hash_string"].lower():x["status"] for x in v["torrents"]}
    def state(s,op):
        code,v=s.json("POST","/api/v1/downloads/"+op,req)
        return sanitize_result(code,v)
    row["delegate_pause"]=state(agent,"pause")
    lab.wait(lambda:raw_status().get(h)==0,30)
    row["delegate_pause_verified"]=True
    row["owner_resume"]=state(owner,"resume")
    lab.wait(lambda:raw_status().get(h) not in (0,None),30)
    row["owner_resume_verified"]=True
    row["other_pause"]=state(other,"pause");time.sleep(2)
    row["other_mutation_denied_by_readback"]=raw_status().get(h) not in (0,None)
    row["viewer_pause"]=state(viewer,"pause");time.sleep(2)
    row["viewer_mutation_denied_by_readback"]=raw_status().get(h) not in (0,None)
    row["phase"]="concurrent_same_target"
    gate=threading.Barrier(2)
    def resume(s):
        gate.wait();start=time.monotonic_ns();v=state(s,"resume")
        return {"result":v,"start_ns":start,"end_ns":time.monotonic_ns()}
    state(owner,"pause");lab.wait(lambda:raw_status().get(h)==0,30)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(resume,s) for s in (owner,agent)]
        row["simultaneous_native_rest_sessions"]=[f.result() for f in futures]
    lab.wait(lambda:raw_status().get(h) not in (0,None),30)
    row["same_backend_task"]=list(c.status())==[h]
    row["phase"]="cross_owner_duplicate_and_second_private_task"
    code,v=other.json("POST","/api/v1/downloads/torrent",payload,{"Idempotency-Key":"other-duplicate"})
    row["cross_owner_duplicate_response"]=sanitize_result(code,v)
    row["cross_owner_duplicate_type"]=v.get("type") if isinstance(v,dict) else None
    time.sleep(2)
    row["cross_owner_duplicate_no_takeover"]=h in items(owner) and h not in items(other) and set(c.status())=={h}
    b=bad.hex()
    private={"fileData":base64.b64encode(stale).decode(),"fileName":"private-fixture.torrent","instanceId":iid,"savePath":"/downloads"}
    code,v=other.json("POST","/api/v1/downloads/torrent",private)
    if not accepted(code,v) or (isinstance(v,dict) and v.get("type")=="error"):raise RuntimeError("second owner task not admitted")
    lab.wait(lambda:b in c.status() and b in items(other),60)
    row["distinct_owner_visibility"]=b in items(other) and h not in items(other) and h in items(owner) and b not in items(owner)
    row["broad_delegate_sees_both"]=set(items(agent))=={h,b}
    row["viewer_sees_both"]=set(items(viewer))=={h,b}
    req_b={"items":[{"fileHash":b,"instanceId":iid}]}
    row["private_b_before"]=raw_status().get(b)
    if row["private_b_before"] in (None,0):raise RuntimeError("second task not active before negative")
    code,v=owner.json("POST","/api/v1/downloads/pause",req_b)
    row["cross_owner_pause"]=sanitize_result(code,v)
    time.sleep(2)
    row["cross_owner_pause_blocked"]=raw_status().get(b) not in (0,None)
    row["phase"]="revocation"
    must(admin,"PUT","/api/users/"+str(users["rdte_delegate"][0]),{"disabled":True})
    row["revoked_existing_read_denied"]=denied(*agent.json("GET","/api/v1/data/snapshot"))
    row["revoked_existing_mutation"]=state(agent,"pause");time.sleep(2)
    row["revoked_existing_mutation_denied_by_readback"]=raw_status().get(h) not in (0,None)
    fresh=HTTP(url);row["revoked_fresh_login_denied"]=denied(*fresh.json("POST","/api/auth/login",{"username":"rdte_delegate","password":users["rdte_delegate"][1]}))
    row["phase"]="duplicate_intent"
    code,v=owner.json("POST","/api/v1/downloads/torrent",payload,{"Idempotency-Key":"synthetic-create-1"})
    row["duplicate_response"]=sanitize_result(code,v)
    row["native_duplicate_no_growth"]=set(c.status())=={h,b}
    row["phase"]="native_service_recreation"
    lab.command("docker","rm","-f",name)
    lab.command(*args,timeout=120)
    lab.wait(lambda:HTTP(url).call("GET","/health")[0]==200,90)
    check_container(name,AMU_IP)
    owner2=HTTP(url);must(owner2,"POST","/api/auth/login",{"username":"rdte_owner","password":users["rdte_owner"][1]})
    lab.wait(lambda:h in items(owner2),90)
    other2=HTTP(url);must(other2,"POST","/api/auth/login",{"username":"rdte_other","password":users["rdte_other"][1]})
    lab.wait(lambda:b in items(other2),60)
    row["recreate_preserved_task_and_owner"]=h in items(owner2) and b not in items(owner2) and b in items(other2) and h not in items(other2)
    row["second_task_still_unverified"]=c.status()[b]["downloaded"]==0
    row["recreate_preserved_bytes"]=bool(ready_file(downloads,NAME))
    row["queue_acl_and_delegation_proven"]=False
    row["actual_browser_task_proven"]=False
    row["phase"]="terminal"
    return all(row.get(k) is True for k in ("anonymous_denied","owner_visible","delegate_visible","other_hidden","viewer_visible","transfer_verified","delegate_pause_verified","owner_resume_verified","other_mutation_denied_by_readback","viewer_mutation_denied_by_readback","same_backend_task","revoked_existing_read_denied","revoked_existing_mutation_denied_by_readback","revoked_fresh_login_denied","native_duplicate_no_growth","recreate_preserved_task_and_owner","recreate_preserved_bytes","cross_owner_duplicate_no_takeover","distinct_owner_visibility","broad_delegate_sees_both","viewer_sees_both","cross_owner_pause_blocked","second_task_still_unverified"))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--upstream",required=True);p.add_argument("--work",required=True);p.add_argument("--out",required=True);p.add_argument("--reps",type=int,default=1)
    a=p.parse_args();a.arm="amutorrent"
    previous.amu=amu
    sys.exit(previous.main(a))

#!/usr/bin/env python3
"""Public synthetic service screening; no private data, public swarm, or production target."""
import argparse
import base64
import concurrent.futures
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
import qualify_torrent_synthetic as lab

SCHEMA="public-download-service-screen/v1"
GP_ASSET_SHA="53fab803dc7d927016370e440be34284da17e5a5c99f92575bea1019b7e3371d"
GP_REF="80049500b27232b39574ff95db58e17186cfaec4"
AMU_REF="67cae4a0a10255bdd3ccd1413a52a77c89285eee"
AMU_IP="172.30.251.11"
NAME="service-synthetic.bin"
PRIVATE="service-private-synthetic.bin"

def secret(): return "Rdte9!"+secrets.token_urlsafe(24)
def digest_file(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def canon(x):return json.dumps(x,sort_keys=True,separators=(",",":"))
def digest(x):return hashlib.sha256(canon(x).encode()).hexdigest()

class HTTP:
    def __init__(self,base,token=None):
        self.base=base;self.token=token
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def call(self,method,path,body=None,headers=None):
        h={"Accept":"application/json","Origin":self.base,"Referer":self.base+"/"}
        if self.token:h["Authorization"]="Bearer "+self.token
        h.update(headers or {})
        data=None
        if body is not None:
            data=json.dumps(body).encode();h["Content-Type"]="application/json"
        req=urllib.request.Request(self.base+path,data=data,headers=h,method=method)
        try:
            with self.opener.open(req,timeout=20) as r:
                return r.status,r.read(),r.headers
        except urllib.error.HTTPError as e:
            return e.code,e.read(),e.headers
    def json(self,method,path,body=None,headers=None):
        code,data,_=self.call(method,path,body,headers)
        try:v=json.loads(data)
        except ValueError:v=None
        return code,v

def accepted(code,v):
    return 200<=code<300 and isinstance(v,dict) and v.get("success",True) is not False and v.get("code",0)==0
def must(s,method,path,body=None,headers=None):
    code,v=s.json(method,path,body,headers)
    if not accepted(code,v):raise RuntimeError("native endpoint rejected: "+method+" "+path+" status="+str(code)+" result_code="+str(v.get("code") if isinstance(v,dict) else None))
    return v
def denied(code,v):
    return code in (401,403) or (isinstance(v,dict) and v.get("code")==1001)
def sanitize_result(code,v):
    return {"http":code,"accepted":accepted(code,v),"denied":denied(code,v),"result_count":len(v.get("results",[])) if isinstance(v,dict) else None,"item_success":[x.get("success") for x in v.get("results",[]) if isinstance(x,dict)] if isinstance(v,dict) else []}

class MCP:
    def __init__(self,base,token):
        self.s=HTTP(base,token);self.seq=0;self.protocol="2025-03-26";self.sid=None
    def rpc(self,method,params,notify=False):
        self.seq+=1
        body={"jsonrpc":"2.0","method":method,"params":params}
        if not notify:body["id"]=self.seq
        headers={"Accept":"application/json, text/event-stream","MCP-Protocol-Version":self.protocol}
        if self.sid:headers["Mcp-Session-Id"]=self.sid
        code,data,h=self.s.call("POST","/mcp",body,headers)
        if not 200<=code<300:raise RuntimeError("native MCP rejected: "+method+" status="+str(code))
        self.sid=h.get("Mcp-Session-Id",self.sid)
        if notify:return None
        try:v=json.loads(data)
        except ValueError:
            rows=[json.loads(line[5:].strip()) for line in data.decode().splitlines() if line.startswith("data:")]
            v=next(x for x in rows if x.get("id")==self.seq)
        if v.get("error"):raise RuntimeError("native MCP JSON-RPC error: "+method)
        return v["result"]
    def init(self):
        r=self.rpc("initialize",{"protocolVersion":self.protocol,"capabilities":{},"clientInfo":{"name":"synthetic-agent","version":"1"}})
        self.protocol=r["protocolVersion"]
        self.rpc("notifications/initialized",{},notify=True)
        return r["serverInfo"]
    def tool(self,name,args):
        r=self.rpc("tools/call",{"name":name,"arguments":args})
        if r.get("isError"):raise RuntimeError("native MCP tool rejected: "+name)
        if isinstance(r.get("structuredContent"),dict):return r["structuredContent"]
        for item in r.get("content",[]):
            if item.get("type")=="text":
                try:return json.loads(item["text"])
                except ValueError:pass
        raise RuntimeError("MCP structured result unavailable")

def image_pin(tag):
    lab.command("docker","pull",tag,timeout=300)
    pins=json.loads(lab.command("docker","image","inspect",tag).stdout)[0]["RepoDigests"]
    if len(pins)!=1:raise RuntimeError("ambiguous base image identity")
    return pins[0]
def check_container(name,expected_addr):
    ins=json.loads(lab.command("docker","inspect",name).stdout)[0]
    net=ins["NetworkSettings"]["Networks"]
    assert set(net)=={lab.LAB} and net[lab.LAB]["IPAddress"]==expected_addr
    assert not ins["HostConfig"]["PortBindings"] and not ins["HostConfig"]["Privileged"]
    pid=str(ins["State"]["Pid"])
    for family in ("-4","-6"):
        rt=lab.command("sudo","nsenter","--target",pid,"--net","ip",family,"route","show","default")
        assert not rt.stdout.strip(),"unexpected default route"
    return ins["Image"]

def fresh_peer(good,bad):
    peer=lab.PeerServer((lab.GW,16881),lab.Peer);peer.good=good;peer.sent=0;peer.lock=threading.Lock()
    tracker=lab.http.server.ThreadingHTTPServer((lab.GW,18080),lab.Tracker);tracker.good=good;tracker.bad=bad;tracker.hits={};tracker.lock=threading.Lock()
    for x in (peer,tracker):threading.Thread(target=x.serve_forever,daemon=True).start()
    return peer,tracker
def ready_file(downloads,name):
    f=downloads/name
    return f if f.is_file() and f.stat().st_size==lab.SIZE and digest_file(f)==lab.DIGEST else None

def gopeed(a,work,row,peer,tracker,good,meta,bad,stale,cleanup):
    row["phase"]="verified_release"
    archive=Path(a.asset)
    assert digest_file(archive)==GP_ASSET_SHA
    with zipfile.ZipFile(archive) as z:
        names=[x for x in z.namelist() if Path(x).name in ("gopeed","gopeed-web") and not x.endswith("/")]
        if len(names)!=1:raise RuntimeError("release executable identity ambiguous")
        binary=work/"gopeed";binary.write_bytes(z.read(names[0]));binary.chmod(0o555)
    row["asset_sha256"]=GP_ASSET_SHA;row["binary_sha256"]=digest_file(binary);row["reviewed_source"]=GP_REF
    base=image_pin("alpine:3.23");row["execution_base"]=base
    state=work/"state";state.mkdir();downloads=work/"downloads";downloads.mkdir()
    fixtures=work/"fixtures";fixtures.mkdir()
    (fixtures/"good.torrent").write_bytes(meta);(fixtures/"stale.torrent").write_bytes(stale)
    pw=secret();tok=secrets.token_urlsafe(32)
    config={"address":"0.0.0.0","port":9999,"username":"rdte","password":pw,"apiToken":tok,"mcpEnable":True,"storageDir":"/state","whiteDownloadDirs":["/downloads"],"downloadConfig":{"downloadDir":"/downloads","maxRunning":2,"autoStartTasks":True,"autoDeleteMissingFileTasks":False,"autoCategorize":False}}
    cf=fixtures/"config.json";cf.write_text(json.dumps(config));cf.chmod(0o600)
    name="rdte-gopeed"
    cleanup.append(lambda:lab.command("docker","rm","-f",name,check=False))
    args=["docker","run","-d","--name",name,"--network",lab.LAB,"--ip",lab.CLIENT,"--dns","127.0.0.1",
          "--user",f"{os.getuid()}:{os.getgid()}","--cap-drop","ALL","--security-opt","no-new-privileges","--read-only","--tmpfs","/tmp:rw,noexec,nosuid,size=64m",
          "-e","HOME=/state","-v",str(binary)+":/opt/gopeed:ro","-v",str(fixtures)+":/fixtures:ro","-v",str(state)+":/state","-v",str(downloads)+":/downloads","-w","/state","--entrypoint","/opt/gopeed",base,"-c","/fixtures/config.json"]
    lab.command(*args,timeout=120)
    url="http://"+lab.CLIENT+":9999";api=HTTP(url,tok)
    row["phase"]="authenticated_service"
    info=lab.wait(lambda:must(api,"GET","/api/v1/info").get("data"),80)
    row["version"]=info.get("version")
    assert str(info.get("version")).lstrip("v")=="2.0.0"
    row["image_id"]=check_container(name,lab.CLIENT)
    row["anonymous_denied"]=denied(*HTTP(url).json("GET","/api/v1/tasks"))
    row["wrong_token_denied"]=denied(*HTTP(url,secret()).json("GET","/api/v1/tasks"))
    human=HTTP(url)
    row["native_web_status"]=human.call("GET","/")[0]
    must(human,"POST","/api/web/login",{"username":"rdte","password":pw})
    row["web_session_read"]=accepted(*human.json("GET","/api/v1/tasks"))
    agent=MCP(url,tok);row["phase"]="native_mcp"
    row["mcp_server"]=agent.init()
    tools=agent.rpc("tools/list",{})
    row["mcp_tools"]=sorted(x["name"] for x in tools["tools"])
    assert {"create_task","list_tasks","get_task_status","pause_task","continue_task"}.issubset(row["mcp_tools"])
    row["phase"]="actual_torrent_acquisition"
    req={"req":{"url":"file:///fixtures/good.torrent","labels":{"synthetic":"shared-1"}},"opts":{"path":"/downloads","skipAutoCategorize":True}}
    first=must(api,"POST","/api/v1/tasks",req,{"Idempotency-Key":"synthetic-create-1"})["data"]
    if not isinstance(first,str):raise RuntimeError("native task ID missing")
    row["task_id"]=first
    lab.wait(lambda:ready_file(downloads,NAME),120)
    final=lab.wait(lambda:(v if v.get("status")=="done" else None) if (v:=must(api,"GET","/api/v1/tasks/"+first+"/status")["data"]) else None,40)
    row["native_final"]={k:final.get(k) for k in ("status","downloaded","total")}
    ml=agent.tool("list_tasks",{})
    human_tasks=must(human,"GET","/api/v1/tasks")["data"]
    row["shared_identity_observed"]=any(x.get("id")==first for x in ml.get("tasks",[])) and any(x.get("id")==first for x in human_tasks)
    row["transfer_verified"]=peer.sent>=lab.SIZE and tracker.hits.get(good,0)>0 and bool(ready_file(downloads,NAME))
    row["phase"]="duplicate_intent"
    code,v=api.json("POST","/api/v1/tasks",req,{"Idempotency-Key":"synthetic-create-1"})
    after=must(api,"GET","/api/v1/tasks")["data"]
    row["duplicate_response"]=sanitize_result(code,v);row["duplicate_returned_same_id"]=isinstance(v,dict) and v.get("data")==first
    row["task_count_after_duplicate"]=len(after)
    row["native_duplicate_no_growth"]=len(after)==1
    row["phase"]="native_recreation"
    lab.command("docker","rm","-f",name)
    lab.command(*args,timeout=120)
    lab.wait(lambda:must(api,"GET","/api/v1/info").get("data"),80)
    check_container(name,lab.CLIENT)
    recovered=must(api,"GET","/api/v1/tasks")["data"]
    row["recreate_preserved_task"]=any(x.get("id")==first for x in recovered)
    row["recreate_preserved_bytes"]=bool(ready_file(downloads,NAME))
    row["recreate_preserved_count"]=len(recovered)==len(after)
    row["native_queue_authority"]="INSTANCE_CREDENTIAL_NOT_MULTI_PRINCIPAL"
    row["actual_browser_task_proven"]=False
    row["phase"]="terminal"
    return all(row.get(k) is True for k in ("anonymous_denied","wrong_token_denied","web_session_read","shared_identity_observed","transfer_verified","recreate_preserved_task","recreate_preserved_bytes","recreate_preserved_count","native_duplicate_no_growth"))

def transmission(work,cleanup):
    lab.PORTS["transmission"]=9091
    model,downloads=lab.compose_model("transmission","custom-compose",None,work)
    cp=work/"compose.json";lab.write_json(cp,model)
    dc=["docker","compose","-p","rdte-service-engine","-f",str(cp)]
    cleanup.append(lambda:lab.command(*dc,"down","--volumes","--remove-orphans",check=False,timeout=90))
    lab.command("docker","pull",lab.IMAGES["transmission"],timeout=300);lab.command(*dc,"up","-d",timeout=180)
    def connect():
        cid=lab.command(*dc,"ps","-q","transmission").stdout.strip()
        if not cid:return None
        c=lab.Client("transmission",cid)
        v=c.connect()
        return c,v
    c,v=lab.wait(connect,100)
    check_container(c.cid,lab.CLIENT)
    return c,v,downloads

def amu(a,work,row,peer,tracker,good,meta,bad,stale,cleanup):
    row["phase"]="source_build"
    source=Path(a.upstream).resolve()
    assert lab.command("git","-C",str(source),"rev-parse","HEAD").stdout.strip()==AMU_REF
    row["reviewed_source"]=AMU_REF
    # Upstream source build; bind exact checked-out revision and resolve base
    # image, use the retained frontend lockfile. APK/PyPI inputs are not
    # fully pinned by upstream, so this is not a reproducible release artifact.
    base=image_pin("node:22-alpine");row["execution_base"]=base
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
    ef=work/"fixture.env";ef.write_text("".join(k+"="+v+"\n" for k,v in env.items()));ef.chmod(0o600)
    args=["docker","run","-d","--name",name,"--network",lab.LAB,"--ip",AMU_IP,"--dns","127.0.0.1","--user",f"{os.getuid()}:{os.getgid()}","--cap-drop","ALL","--security-opt","no-new-privileges","--env-file",str(ef),"-v",str(data)+":/usr/src/app/server/data","-v",str(logs)+":/usr/src/app/server/logs",image]
    lab.command(*args,timeout=120)
    url="http://"+AMU_IP+":4000";admin=HTTP(url)
    row["phase"]="authenticated_multiuser_service"
    lab.wait(lambda:HTTP(url).call("GET","/health")[0]==200,90)
    row["service_image_id"]=check_container(name,AMU_IP)
    row["native_web_status"]=HTTP(url).call("GET","/")[0]
    row["anonymous_denied"]=denied(*HTTP(url).json("GET","/api/v1/data/snapshot"))
    must(admin,"POST","/api/auth/login",{"username":"rdteadmin","password":pw})
    def snapshot(s):
        return must(s,"GET","/api/v1/data/snapshot").get("data",{})
    iid="transmission-"+lab.CLIENT+"-9091"
    def backend_ready():
        q=snapshot(admin).get("stats",{}).get("instances",{})
        return q.get(iid) if q.get(iid,{}).get("connected") is True else None
    lab.wait(backend_ready,90)
    users={}
    for user,caps in (("rdte_owner",["add_downloads","pause_resume"]),("rdte_delegate",["view_all_downloads","edit_all_downloads","pause_resume"]),("rdte_other",["add_downloads","pause_resume"]),("rdte_viewer",["view_all_downloads"])):
        p=secret()
        u=must(admin,"POST","/api/users",{"username":user,"password":p,"isAdmin":False,"capabilities":caps})["user"]
        s=HTTP(url);must(s,"POST","/api/auth/login",{"username":user,"password":p})
        users[user]=(u["id"],p,s)
    owner=users["rdte_owner"][2];agent=users["rdte_delegate"][2];other=users["rdte_other"][2];viewer=users["rdte_viewer"][2]
    row["independent_authenticated_principals"]=len(users)
    row["phase"]="actual_service_acquisition"
    payload={"data":base64.b64encode(meta).decode(),"fileName":"fixture.torrent","instanceId":iid}
    code,v=owner.json("POST","/api/v1/downloads/torrent",payload)
    row["owner_add"]=sanitize_result(code,v)
    if not accepted(code,v):raise RuntimeError("owner torrent admission rejected")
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
    row["phase"]="revocation"
    must(admin,"PUT","/api/users/"+str(users["rdte_delegate"][0]),{"disabled":True})
    row["revoked_existing_read_denied"]=denied(*agent.json("GET","/api/v1/data/snapshot"))
    row["revoked_existing_mutation"]=state(agent,"pause");time.sleep(2)
    row["revoked_existing_mutation_denied_by_readback"]=raw_status().get(h) not in (0,None)
    fresh=HTTP(url);row["revoked_fresh_login_denied"]=denied(*fresh.json("POST","/api/auth/login",{"username":"rdte_delegate","password":users["rdte_delegate"][1]}))
    row["phase"]="duplicate_intent"
    code,v=owner.json("POST","/api/v1/downloads/torrent",payload,{"Idempotency-Key":"synthetic-create-1"})
    row["duplicate_response"]=sanitize_result(code,v)
    row["native_duplicate_no_growth"]=list(c.status())==[h]
    row["phase"]="native_service_recreation"
    lab.command("docker","rm","-f",name)
    lab.command(*args,timeout=120)
    lab.wait(lambda:HTTP(url).call("GET","/health")[0]==200,90)
    check_container(name,AMU_IP)
    owner2=HTTP(url);must(owner2,"POST","/api/auth/login",{"username":"rdte_owner","password":users["rdte_owner"][1]})
    lab.wait(lambda:h in items(owner2),90)
    row["recreate_preserved_task_and_owner"]=True
    row["recreate_preserved_bytes"]=bool(ready_file(downloads,NAME))
    row["queue_acl_and_delegation_proven"]=False
    row["actual_browser_task_proven"]=False
    row["phase"]="terminal"
    return all(row.get(k) is True for k in ("anonymous_denied","owner_visible","delegate_visible","other_hidden","viewer_visible","transfer_verified","delegate_pause_verified","owner_resume_verified","other_mutation_denied_by_readback","viewer_mutation_denied_by_readback","same_backend_task","revoked_existing_read_denied","revoked_existing_mutation_denied_by_readback","revoked_fresh_login_denied","native_duplicate_no_growth","recreate_preserved_task_and_owner","recreate_preserved_bytes"))

def journal(a,work,row,peer,tracker,good,meta,bad,stale,cleanup):
    row["phase"]="actual_backend_and_durable_outbox"
    c,v,downloads=transmission(work,cleanup);row["backend_version"]=v
    h=good.hex();db=work/"intent.sqlite";path=work/"fixture.torrent";path.write_bytes(meta)
    req={"scope":"synthetic-queue-1","intent":"synthetic-create-1","infohash":h,"desired":"RUNNING"}
    with sqlite3.connect(db) as d:
        d.executescript("create table intents(scope text, intent text, request_digest text, infohash text, status text, primary key(scope,intent)); create table receipts(scope text, intent text, native_id text, primary key(scope,intent));")
        d.execute("insert into intents values(?,?,?,?,?)",(req["scope"],req["intent"],digest(req),h,"PENDING"))
    # First subprocess exits after a real accepted external effect, before
    # the durable receipt. This is intentionally a real crash, not a mock.
    cmd=[sys.executable,str(Path(__file__).resolve()),"crash-worker","--work",str(work),"--hash",h,"--cid",c.cid]
    p=subprocess.run(cmd,capture_output=True,timeout=40)
    row["injected_exit_code"]=p.returncode
    assert p.returncode==73
    with sqlite3.connect(db) as d:
        row["receipt_missing_after_exit"]=d.execute("select count(*) from receipts").fetchone()[0]==0
        row["pending_after_exit"]=d.execute("select status from intents").fetchone()[0]=="PENDING"
    lab.wait(lambda:h in c.status(),30)
    row["backend_task_after_crash"]=list(c.status())==[h]
    row["phase"]="reconcile_before_retry"
    # Serialized reconciler, read actual external target before any retry.
    # This proves one storage+backend reference, not multi-instance fencing.
    def reconcile(request):
        with sqlite3.connect(db,timeout=10,isolation_level=None) as d:
            d.execute("begin immediate")
            old=d.execute("select request_digest,infohash,status from intents where scope=? and intent=?",(request["scope"],request["intent"])).fetchone()
            if old is None:
                d.execute("rollback");return "SCOPE_NOT_FOUND"
            if old[0]!=digest(request):
                d.execute("rollback");return "IDEMPOTENCY_CONFLICT"
            if old[2]=="VERIFIED":
                d.execute("commit");return "REPLAY_NOOP"
            existing=c.jsonrpc("torrent_get",{"fields":["id","hash_string"]})["torrents"]
            found=[x for x in existing if x["hash_string"].lower()==h]
            if len(found)!=1:
                d.execute("rollback");return "UNKNOWN_NO_RETRY"
            d.execute("insert into receipts values(?,?,?)",(request["scope"],request["intent"],str(found[0]["id"])))
            d.execute("update intents set status='VERIFIED' where scope=? and intent=?",(request["scope"],request["intent"]))
            d.execute("commit");return "RECONCILED_EXISTING"
    row["reconcile"]=reconcile(req);row["replay"]=reconcile(req)
    row["changed_payload"]=reconcile(dict(req,desired="PAUSED"))
    row["cross_scope"]=reconcile(dict(req,scope="other-synthetic-queue"))
    lab.wait(lambda:ready_file(downloads,NAME),100)
    with sqlite3.connect(db) as d:
        row["durable_receipt_count"]=d.execute("select count(*) from receipts").fetchone()[0]
    row["one_backend_task"]=list(c.status())==[h]
    row["verified_transfer"]=peer.sent>=lab.SIZE and tracker.hits.get(good,0)>0 and bool(ready_file(downloads,NAME))
    row["phase"]="terminal"
    return row["receipt_missing_after_exit"] and row["pending_after_exit"] and row["backend_task_after_crash"] and row["reconcile"]=="RECONCILED_EXISTING" and row["replay"]=="REPLAY_NOOP" and row["changed_payload"]=="IDEMPOTENCY_CONFLICT" and row["cross_scope"]=="SCOPE_NOT_FOUND" and row["durable_receipt_count"]==1 and row["one_backend_task"] and row["verified_transfer"]

def worker(a):
    lab.PORTS["transmission"]=9091
    c=lab.Client("transmission",a.cid);c.connect()
    c.add((Path(a.work)/"fixture.torrent").read_bytes())
    lab.wait(lambda:a.hash in c.status(),30)
    os._exit(73)

def main(a):
    if a.arm=="crash-worker":worker(a);return 1
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    out=Path(a.out);report={"schema":SCHEMA,"arm":a.arm,"native_truenas":False,"actual_vpn_qualified":False,"three_audience_full_parity":False,"reps":[]}
    good,meta=lab.fixture(NAME);bad,stale=lab.fixture(PRIVATE)
    report["fixture"]={"name":NAME,"infohash":good.hex(),"sha256":lab.DIGEST,"size":lab.SIZE}
    lab.write_json(out,report)
    for rep in range(1,a.reps+1):
        row={"rep":rep,"phase":"preflight","disposition":"NOT_RUN"};report["reps"].append(row)
        work=root/str(rep);work.mkdir();cleanup=[];peer=None;tracker=None
        try:
            lab.command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB)
            n=json.loads(lab.command("docker","network","inspect",lab.LAB).stdout)[0]
            assert n["Internal"] and not n["EnableIPv6"]
            row["network_internal"]=True
            peer,tracker=fresh_peer(good,bad)
            fn={"gopeed":gopeed,"amutorrent":amu,"journal":journal}[a.arm]
            ok=fn(a,work,row,peer,tracker,good,meta,bad,stale,cleanup)
            row["disposition"]="SCREEN_PASS" if ok else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        finally:
            row["peer_bytes"]=peer.sent if peer else None
            row["tracker_announces"]=tracker.hits.get(good,0) if tracker else None
            for f in reversed(cleanup):
                try:f()
                except Exception:pass
            for x in (peer,tracker):
                if x:x.shutdown();x.server_close()
            row["cleanup_network_removed"]=lab.command("docker","network","rm",lab.LAB,check=False).returncode==0
            lab.write_json(out,report)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["cleanup_network_removed"] for x in report["reps"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("arm",choices=["gopeed","amutorrent","journal","crash-worker"])
    p.add_argument("--asset");p.add_argument("--upstream");p.add_argument("--work",required=True);p.add_argument("--out");p.add_argument("--reps",type=int,default=3);p.add_argument("--hash");p.add_argument("--cid")
    sys.exit(main(p.parse_args()))

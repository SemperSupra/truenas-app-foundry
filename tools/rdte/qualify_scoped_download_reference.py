#!/usr/bin/env python3
"""Public, loopback-only synthetic qualification reference, not a product service."""
from qualify_download_service_candidates import *
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import re
import socketserver

SCHEMA="public-scoped-download-reference/v1"
NAMES={"shared":"shared-reference.bin","personal":"personal-reference.bin","revoked":"revoked-reference.bin","other":"other-reference.bin"}
def dbopen(p):
    d=sqlite3.connect(p,timeout=30,isolation_level=None);d.row_factory=sqlite3.Row
    d.execute("pragma foreign_keys=on");return d
def token_digest(s):return hashlib.sha256(s.encode()).hexdigest()
def grant(d,p,q,write=False):
    return d.execute("select 1 from grants where principal=? and queue=? and revoked=0 and expires>? and (?=0 or writable=1)",(p,q,time.time(),int(write))).fetchone() is not None
def task_key(q,fixture):return hashlib.sha256((q+":"+fixture).encode()).hexdigest()
def setup_db(path,tokens):
    d=dbopen(path)
    d.executescript("""
    pragma journal_mode=WAL;
    create table principals(id text primary key, token_hash text unique not null);
    create table queues(id text primary key, revision integer not null default 0);
    create table grants(principal text references principals(id), queue text references queues(id), writable integer, expires real, revoked integer default 0, primary key(principal,queue));
    create table tasks(id text primary key, queue text references queues(id), fixture text, principal text references principals(id), state text, native_id text, unique(queue,fixture));
    create table intents(queue text references queues(id), key text, request_digest text, task text references tasks(id), primary key(queue,key));
    create table receipts(task text primary key references tasks(id), native_id text, disposition text);
    """)
    d.executemany("insert into principals values(?,?)",[(p,token_digest(t)) for p,t in tokens.items()])
    d.executemany("insert into queues(id) values(?)",[(q,) for q in NAMES])
    end=time.time()+1800
    rules=[("human",q,1,end) for q in NAMES]+[("automation","shared",1,end),("agent","shared",1,end),("agent","personal",1,end),("agent","revoked",1,end),("other","other",1,end),("viewer","shared",0,end),("expired","shared",1,1)]
    d.executemany("insert into grants(principal,queue,writable,expires) values(?,?,?,?)",rules);d.close()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def reply(self,status,data):
        b=canon(data).encode();self.send_response(status);self.send_header("Content-Type","application/json");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
    def handle_api(self,method):
        path=self.path.split("?")[0];parts=path.strip("/").split("/")
        auth=self.headers.get("Authorization","")
        if not auth.startswith("Bearer "):return self.reply(401,{"code":"UNAUTHENTICATED"})
        d=dbopen(self.server.db)
        try:
            d.execute("begin immediate")
            user=d.execute("select id from principals where token_hash=?",(token_digest(auth[7:]),)).fetchone()
            if not user:return self.reply(401,{"code":"UNAUTHENTICATED"})
            p=user["id"]
            body={}
            if method=="POST":
                n=int(self.headers.get("Content-Length","0"))
                if not 0<n<=4096:return self.reply(400,{"code":"INVALID_REQUEST"})
                body=json.loads(self.rfile.read(n))
                if not isinstance(body,dict):return self.reply(400,{"code":"INVALID_REQUEST"})
            if path=="/queues" and method=="GET":
                qs=[{"id":x["id"],"revision":x["revision"]} for x in d.execute("select * from queues order by id") if grant(d,p,x["id"])]
                d.commit();return self.reply(200,{"queues":qs})
            if len(parts)!=3 or parts[0]!="queues" or parts[1] not in NAMES:return self.reply(404,{"code":"NOT_FOUND"})
            q,op=parts[1:]
            if not grant(d,p,q,method=="POST"):return self.reply(404,{"code":"NOT_FOUND"})
            if method=="GET" and op=="tasks":
                tasks=[dict(x) for x in d.execute("select id,fixture,state from tasks where queue=? order by id",(q,))]
                d.commit();return self.reply(200,{"tasks":tasks})
            if method=="POST" and op=="revoke":
                if p!="human":return self.reply(404,{"code":"NOT_FOUND"})
                target=body.get("principal")
                d.execute("update grants set revoked=1 where principal=? and queue=?",(target,q));d.commit()
                return self.reply(200,{"code":"REVOKED"})
            if method!="POST" or op!="intents":return self.reply(404,{"code":"NOT_FOUND"})
            k=body.get("key");fixture=body.get("fixture");rev=body.get("expected_revision")
            if not isinstance(k,str) or not re.fullmatch("[a-zA-Z0-9_-]{1,80}",k) or fixture!=q or not isinstance(rev,int):
                return self.reply(400,{"code":"INVALID_REQUEST"})
            request_hash=digest(body)
            old=d.execute("select * from intents where queue=? and key=?",(q,k)).fetchone()
            if old:
                if old["request_digest"]!=request_hash:return self.reply(409,{"code":"IDEMPOTENCY_CONFLICT"})
                d.commit();return self.reply(200,{"code":"REPLAY_NOOP","task":old["task"]})
            current=d.execute("select revision from queues where id=?",(q,)).fetchone()[0]
            if rev!=current:return self.reply(409,{"code":"STALE_REVISION"})
            tid=task_key(q,fixture)
            exists=d.execute("select 1 from tasks where id=?",(tid,)).fetchone()
            if not exists:
                d.execute("insert into tasks values(?,?,?,?,?,null)",(tid,q,fixture,p,"PENDING"))
                d.execute("update queues set revision=revision+1 where id=?",(q,))
            d.execute("insert into intents values(?,?,?,?)",(q,k,request_hash,tid))
            d.commit();return self.reply(200 if exists else 201,{"code":"ALREADY_ADMITTED" if exists else "ADMITTED","task":tid})
        except (ValueError,TypeError):
            return self.reply(400,{"code":"INVALID_REQUEST"})
        finally:d.close()
    def do_GET(self):self.handle_api("GET")
    def do_POST(self):self.handle_api("POST")

def setup_engine(a,work,fixtures,cleanup,row):
    if a.backend=="transmission":
        engine=work/"engine";engine.mkdir()
        c,v,downloads=transmission(engine,cleanup);row["backend_version"]=v
        return {"backend":"transmission","cid":c.cid},downloads
    archive=Path(a.asset);assert digest_file(archive)==GP_ASSET_SHA
    with zipfile.ZipFile(archive) as z:
        names=[x for x in z.namelist() if Path(x).name in ("gopeed","gopeed-web") and not x.endswith("/")]
        if len(names)!=1:raise RuntimeError("release executable identity ambiguous")
        binary=work/"gopeed";binary.write_bytes(z.read(names[0]));binary.chmod(0o555)
    row["asset_sha256"]=GP_ASSET_SHA;row["binary_sha256"]=digest_file(binary)
    image=image_pin("alpine:3.23");row["execution_base"]=image
    state=work/"state";state.mkdir();downloads=work/"downloads";downloads.mkdir()
    tok=secrets.token_urlsafe(32)
    config={"address":"0.0.0.0","port":9999,"username":"rdte","password":secret(),"apiToken":tok,"mcpEnable":True,"storageDir":"/state","whiteDownloadDirs":["/downloads"],"downloadConfig":{"downloadDir":"/downloads","maxRunning":2,"autoStartTasks":True,"autoDeleteMissingFileTasks":False,"autoCategorize":False}}
    cf=fixtures/"config.json";cf.write_text(json.dumps(config));cf.chmod(0o600)
    name="rdte-gopeed-scoped";cleanup.append(lambda:lab.command("docker","rm","-f",name,check=False))
    args=["docker","run","-d","--name",name,"--network",lab.LAB,"--ip",lab.CLIENT,"--dns","127.0.0.1",
          "--user",f"{os.getuid()}:{os.getgid()}","--cap-drop","ALL","--security-opt","no-new-privileges","--read-only","--tmpfs","/tmp:rw,noexec,nosuid,size=64m",
          "-e","HOME=/state","-v",str(binary)+":/opt/gopeed:ro","-v",str(fixtures)+":/fixtures:ro","-v",str(state)+":/state","-v",str(downloads)+":/downloads","-w","/state","--entrypoint","/opt/gopeed",image,"-c","/fixtures/config.json"]
    lab.command(*args,timeout=120)
    url="http://"+lab.CLIENT+":9999";api=HTTP(url,tok)
    info=lab.wait(lambda:must(api,"GET","/api/v1/info").get("data"),80)
    row["backend_version"]=info["version"];assert str(info["version"]).lstrip("v")=="2.0.0"
    row["image_id"]=check_container(name,lab.CLIENT)
    return {"backend":"gopeed","base":url,"token":tok},downloads

class Engine:
    def __init__(self,cfg,fixtures):
        self.cfg=cfg;self.fixtures=fixtures
        if cfg["backend"]=="transmission":
            lab.PORTS["transmission"]=9091;self.c=lab.Client("transmission",cfg["cid"]);self.c.connect()
        else:self.c=HTTP(cfg["base"],cfg["token"])
    def all(self):
        if self.cfg["backend"]=="transmission":return self.c.jsonrpc("torrent_get",{"fields":["id","hash_string","name","status"]})["torrents"]
        return must(self.c,"GET","/api/v1/tasks")["data"]
    def matches(self,t):
        if self.cfg["backend"]=="transmission":
            h,_=lab.fixture(NAMES[t["fixture"]]);return [str(x["id"]) for x in self.all() if x["hash_string"].lower()==h.hex()]
        # Exact native Request.Labels persisted in the task's FetcherMeta.
        return [str(x["id"]) for x in self.all() if ((x.get("meta") or {}).get("req") or {}).get("labels",{}).get("rdte_intent")==t["id"]]
    def create(self,t):
        if self.cfg["backend"]=="transmission":
            self.c.add((self.fixtures/(t["fixture"]+".torrent")).read_bytes())
        else:
            body={"req":{"url":"file:///fixtures/"+t["fixture"]+".torrent","labels":{"rdte_intent":t["id"]}},"opts":{"path":"/downloads","skipAutoCategorize":True}}
            must(self.c,"POST","/api/v1/tasks",body)

def worker(a):
    work=Path(a.work);db=work/"authority.sqlite"
    cfg=json.loads((work/"backend-private.json").read_text())
    e=Engine(cfg,work/"fixtures")
    d=dbopen(db)
    try:
        # Journal the uncertain-dispatch boundary before the external call.
        # Only one reference dispatcher is admitted; no distributed lease claim.
        d.execute("begin immediate")
        t=d.execute("select * from tasks where id=?",(a.task,)).fetchone()
        if not t:raise RuntimeError("unknown fixture task")
        if t["state"] in ("VERIFIED","CANCELLED"):
            d.commit();print(t["state"]);return 0
        if t["state"]=="PENDING":
            if not grant(d,t["principal"],t["queue"],True):
                d.execute("update tasks set state='CANCELLED' where id=?",(a.task,));d.commit();print("AUTHORITY_CANCELLED");return 0
            d.execute("update tasks set state='DISPATCHING' where id=?",(a.task,));d.commit()
            d.execute("begin immediate")
            t=d.execute("select * from tasks where id=?",(a.task,)).fetchone()
            if not grant(d,t["principal"],t["queue"],True):
                d.execute("update tasks set state='CANCELLED' where id=?",(a.task,));d.commit();print("AUTHORITY_CANCELLED");return 0
            # Hold the single transactional authority lock through actuation.
            found=e.matches(t)
            if found:raise RuntimeError("unexpected preexisting native identity")
            e.create(t)
            found=lab.wait(lambda:e.matches(t),30)
            if a.crash:os._exit(73)
            disposition="APPLIED"
        else:
            # Unknown outcome: read back only; never blindly retry create.
            found=e.matches(t)
            if not found:d.rollback();print("UNKNOWN_NO_RETRY");return 2
            disposition="RECONCILED_EXISTING"
        if len(found)!=1:raise RuntimeError("ambiguous native identity")
        d.execute("insert into receipts values(?,?,?)",(a.task,found[0],disposition))
        d.execute("update tasks set state='VERIFIED',native_id=? where id=?",(found[0],a.task))
        d.commit();print(disposition);return 0
    finally:d.close()

def run_one(a,work,row,cleanup):
    row["phase"]="prepare"
    fixtures=work/"fixtures";fixtures.mkdir()
    hashes={}
    for q,name in NAMES.items():
        h,meta=lab.fixture(name);hashes[q]=h
        (fixtures/(q+".torrent")).write_bytes(meta)
    lab.command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB)
    cleanup.append(lambda:lab.command("docker","network","rm",lab.LAB,check=False))
    n=json.loads(lab.command("docker","network","inspect",lab.LAB).stdout)[0]
    assert n["Internal"] and not n["EnableIPv6"]
    peer,tracker=fresh_peer(hashes["shared"],hashes["personal"])
    cleanup.extend([lambda:tracker.server_close(),lambda:tracker.shutdown(),lambda:peer.server_close(),lambda:peer.shutdown()])
    # The second tracker-advertised address is also controlled; no public swarm.
    peer2=lab.PeerServer((lab.GW,16882),lab.Peer);peer2.good=hashes["personal"];peer2.sent=0;peer2.lock=threading.Lock()
    threading.Thread(target=peer2.serve_forever,daemon=True).start()
    cleanup.extend([lambda:peer2.server_close(),lambda:peer2.shutdown()])
    cfg,downloads=setup_engine(a,work,fixtures,cleanup,row)
    f=work/"backend-private.json";f.write_text(canon(cfg));f.chmod(0o600)
    tokens={p:secrets.token_urlsafe(32) for p in ("human","automation","agent","other","viewer","expired")}
    db=work/"authority.sqlite";setup_db(db,tokens)
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler);server.db=db
    threading.Thread(target=server.serve_forever,daemon=True).start()
    cleanup.extend([lambda:server.server_close(),lambda:server.shutdown()])
    url="http://127.0.0.1:"+str(server.server_port)
    clients={p:HTTP(url,tok) for p,tok in tokens.items()}
    row["phase"]="authenticated_scoped_http"
    def get(p,path):return clients[p].json("GET",path)
    def post(p,q,key,rev=0,fixture=None):
        return clients[p].json("POST","/queues/"+q+"/intents",{"key":key,"fixture":fixture or q,"expected_revision":rev})
    row["unauthenticated_denied"]=HTTP(url).json("GET","/queues")[0]==401
    row["invalid_token_denied"]=HTTP(url,secret()).json("GET","/queues")[0]==401
    def visible(p):return {x["id"] for x in get(p,"/queues")[1]["queues"]}
    row["scoped_visibility"]=(visible("human")==set(NAMES) and visible("automation")=={"shared"} and visible("agent")=={"shared","personal","revoked"} and visible("other")=={"other"} and visible("expired")==set())
    row["private_read_hidden"]=get("other","/queues/personal/tasks")==get("other","/queues/nonexistent/tasks")
    row["private_mutation_denied"]=post("automation","personal","denied")[0]==404
    row["viewer_mutation_denied"]=post("viewer","shared","denied")[0]==404
    row["expired_mutation_denied"]=post("expired","shared","denied")[0]==404
    barrier=threading.Barrier(3)
    def actor(p):
        barrier.wait();status,v=post(p,"shared","shared-intent");return {"principal":p,"http":status,"code":v["code"],"task":v.get("task")}
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(actor,p) for p in ("human","automation","agent")]
        replies=[f.result() for f in futures]
    row["concurrent_authenticated_receipts"]=replies
    assert sorted(x["http"] for x in replies)==[200,200,201]
    ids={x["task"] for x in replies};assert len(ids)==1;tid=ids.pop()
    row["same_intent_once"]=sorted(x["code"] for x in replies)==["ADMITTED","REPLAY_NOOP","REPLAY_NOOP"]
    row["stale_revision_rejected"]=post("automation","shared","different",0)[1]["code"]=="STALE_REVISION"
    row["changed_payload_rejected"]=post("human","shared","shared-intent",1)[1]["code"]=="IDEMPOTENCY_CONFLICT"
    row["same_content_new_key_noop"]=post("agent","shared","another-key",1)[1]=={"code":"ALREADY_ADMITTED","task":tid}
    assert get("viewer","/queues/shared/tasks")[1]["tasks"][0]["id"]==tid
    def invoke(t,crash=False):
        cmd=[sys.executable,str(Path(__file__).resolve()),"worker","--backend",a.backend,"--work",str(work),"--task",t]
        if crash:cmd.append("--crash")
        p=subprocess.run(cmd,capture_output=True,text=True,timeout=100)
        return p.returncode,p.stdout.strip()
    row["phase"]="actual_effect_crash"
    code,_=invoke(tid,True);row["crash_exit"]=code;assert code==73
    d=dbopen(db);row["durable_uncertain_before_recovery"]=d.execute("select state from tasks where id=?",(tid,)).fetchone()[0]=="DISPATCHING" and d.execute("select count(*) from receipts").fetchone()[0]==0;d.close()
    row["recover"]=invoke(tid);assert row["recover"]==(0,"RECONCILED_EXISTING")
    row["repeat_worker"]=invoke(tid);assert row["repeat_worker"]==(0,"VERIFIED")
    row["phase"]="assigned_queue_and_revocation"
    status,priv=post("agent","personal","private-intent")
    assert status==201
    row["private_dispatch"]=invoke(priv["task"]);assert row["private_dispatch"]==(0,"APPLIED")
    row["private_hidden_after_create"]=get("automation","/queues/personal/tasks")[0]==404 and get("other","/queues/personal/tasks")[0]==404
    status,rv=post("agent","revoked","waiting-intent");assert status==201
    assert clients["human"].json("POST","/queues/revoked/revoke",{"principal":"agent"})[0]==200
    row["revoked_existing_token_read_denied"]=get("agent","/queues/revoked/tasks")[0]==404
    row["revoked_existing_token_mutation_denied"]=post("agent","revoked","waiting-intent")[0]==404
    row["revoked_queued_dispatch"]=invoke(rv["task"]);assert row["revoked_queued_dispatch"]==(0,"AUTHORITY_CANCELLED")
    row["unrelated_grant_survives"]=get("agent","/queues/personal/tasks")[0]==200
    row["phase"]="independent_payload_and_receipts"
    lab.wait(lambda:ready_file(downloads,NAMES["shared"]) and ready_file(downloads,NAMES["personal"]),120)
    row["shared_verified"]=peer.sent>=lab.SIZE and tracker.hits.get(hashes["shared"],0)>0 and bool(ready_file(downloads,NAMES["shared"]))
    row["personal_verified"]=peer2.sent>=lab.SIZE and tracker.hits.get(hashes["personal"],0)>0 and bool(ready_file(downloads,NAMES["personal"]))
    row["actual_peer_bytes"]=peer.sent+peer2.sent
    engine=Engine(cfg,fixtures)
    row["exactly_two_native_tasks"]=len(engine.all())==2
    d=dbopen(db)
    row["durable_tasks_by_state"]={x["state"]:x["n"] for x in d.execute("select state,count(*) n from tasks group by state")}
    row["receipt_count"]=d.execute("select count(*) from receipts").fetchone()[0]
    d.close()
    row["phase"]="terminal"
    checks=("unauthenticated_denied","invalid_token_denied","scoped_visibility","private_read_hidden","private_mutation_denied","viewer_mutation_denied","expired_mutation_denied","same_intent_once","stale_revision_rejected","changed_payload_rejected","same_content_new_key_noop","durable_uncertain_before_recovery","private_hidden_after_create","revoked_existing_token_read_denied","revoked_existing_token_mutation_denied","unrelated_grant_survives","shared_verified","personal_verified","exactly_two_native_tasks")
    return all(row.get(k) is True for k in checks) and row["receipt_count"]==2 and row["durable_tasks_by_state"]=={"CANCELLED":1,"VERIFIED":2}

def main(a):
    if a.mode=="worker":return worker(a)
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"backend":a.backend,"scope":"synthetic reference, authenticated HTTP, single serialized dispatcher, no actual HLIB, browser, MCP, distributed fencing, cross-queue same-infohash isolation or VPN qualification","reps":[]}
    out=Path(a.out);lab.write_json(out,report)
    for rep in range(1,a.reps+1):
        row={"rep":rep,"phase":"preflight","disposition":"NOT_RUN"};report["reps"].append(row)
        work=root/str(rep);work.mkdir();cleanup=[]
        try:row["disposition"]="SCREEN_PASS" if run_one(a,work,row,cleanup) else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        finally:
            # Reverse registration order: stop serving before closing sockets;
            # explicit network removal follows engine teardown.
            for fn in reversed(cleanup):
                try:fn()
                except Exception:pass
            row["cleanup_network_removed"]=lab.command("docker","network","rm",lab.LAB,check=False).returncode==0 or lab.command("docker","network","inspect",lab.LAB,check=False).returncode!=0
            lab.write_json(out,report)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["cleanup_network_removed"] for x in report["reps"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["run","worker"]);p.add_argument("--backend",choices=["transmission","gopeed"],required=True)
    p.add_argument("--asset");p.add_argument("--work",required=True);p.add_argument("--out");p.add_argument("--reps",type=int,default=3);p.add_argument("--task");p.add_argument("--crash",action="store_true")
    sys.exit(main(p.parse_args()))

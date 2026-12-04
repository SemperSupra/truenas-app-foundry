#!/usr/bin/env python3
"""Public synthetic shared-task UX/DX screening. No external swarms or private inputs."""
import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import qualify_torrent_synthetic as lab

SCHEMA="public-shared-client-task/v1"
NAME="shared-synthetic-task.bin"
TASK_HASH,META=lab.fixture(NAME)
HASH=TASK_HASH.hex()

def qbt_config(model,work):
    # 5.3.1 moved Preferences/WebUI keys to the WebUI group; exact source
    # password.cpp uses PBKDF2-HMAC-SHA512, 100000 iterations, 64 byte output.
    cfg=Path(next(v["source"] for v in model["services"]["qbittorrent"]["volumes"] if v.get("target")=="/config"))
    original=lab.command("sudo","cat",str(cfg/"qBittorrent/qBittorrent.conf")).stdout
    pw=secrets.token_urlsafe(24)
    key="qbt_"+"".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(28))
    salt=os.urandom(16)
    digest=hashlib.pbkdf2_hmac("sha512",pw.encode(),salt,100000,64)
    encoded=base64.b64encode(salt).decode()+":"+base64.b64encode(digest).decode()
    # Do not let old-key migration overwrite a hardened new group.
    original=re.sub(r"(?m)^WebUI\\[^\n]*\n?","",original)
    if re.search(r"(?m)^\[WebUI\]\s*$",original):raise RuntimeError("unexpected upstream configuration group")
    original+=("\n[WebUI]\nEnabled=true\nAddress=*\nPort=8081\nUsername=admin\n"
               'Password_PBKDF2="@ByteArray('+encoded+')"\nAPIKey='+key+
               "\nAuthSubnetWhitelistEnabled=false\nLocalHostAuth=true\nCSRFProtection=true\nHostHeaderValidation=true\nServerDomains="+lab.CLIENT+
               "\nSecureCookie=false\nUseUPnP=false\nClickjackingProtection=true\n")
    # HTTP solely on the disposable internal runner network; production TLS
    # and secure-cookie policy remain separate mandatory qualification.
    p=work/"preseed.conf";p.write_text(original);p.chmod(0o600)
    lab.command("sudo","install","-o","568","-g","568","-m","600",str(p),str(cfg/"qBittorrent/qBittorrent.conf"))
    p.unlink()
    return pw,key

class Session(lab.Client):
    def __init__(self,name,cid,kind="password"):
        super().__init__(name,cid)
        self.kind=kind
    def req(self,path,body=None,headers=None):
        h=dict(headers or {})
        if self.name=="qbittorrent" and self.kind=="agent_key":
            h["Authorization"]="Bearer "+os.environ["LAB_QBT_KEY"]
        return super().req(path,body,h)
    def connect(self):
        if self.name!="qbittorrent":return super().connect()
        if self.kind!="agent_key":
            body=urllib.parse.urlencode({"username":"admin","password":os.environ["LAB_QBT_PASSWORD"]}).encode()
            # v5.3.1 uses HTTP 200, not the legacy "Ok." body.
            self.req("/api/v2/auth/login",body,{"Content-Type":"application/x-www-form-urlencoded"})
        version=self.req("/api/v2/app/version").decode().strip()
        if not re.match(r"^v?5\.3\.1(?:$|[^0-9])",version):
            raise RuntimeError("protected version readback mismatch")
        return version
    def add_paused(self,meta):
        if self.name=="qbittorrent":
            boundary="rdtePausedFixtureBoundary"
            data=(f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="fixture.torrent"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode()+meta+
                  f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="savepath"\r\n\r\n/downloads\r\n--{boundary}\r\nContent-Disposition: form-data; name="stopped"\r\n\r\ntrue\r\n--{boundary}--\r\n'.encode())
            return self.req("/api/v2/torrents/add",data,{"Content-Type":"multipart/form-data; boundary="+boundary})
        enc=base64.b64encode(meta).decode()
        if self.name=="transmission":
            return self.jsonrpc("torrent_add",{"metainfo":enc,"download_dir":"/downloads","paused":True})
        return self.jsonrpc("core.add_torrent_file_async",["fixture.torrent",enc,{"download_location":"/downloads","add_paused":True}])
    def raw(self):
        if self.name=="qbittorrent":
            return {x["hash"].lower():dict(x,paused=x["state"].startswith(("stopped","paused"))) for x in json.loads(self.req("/api/v2/torrents/info"))}
        if self.name=="transmission":
            v=self.jsonrpc("torrent_get",{"fields":["id","name","hash_string","status","percent_done","left_until_done","downloaded_ever"]})
            return {x["hash_string"].lower():dict(x,paused=x["status"]==0) for x in v["torrents"]}
        return {k.lower():dict(v,paused=v["state"] in ("Paused","Stopped")) for k,v in self.jsonrpc("core.get_torrents_status",[{},["name","state","progress","total_payload_download","total_done"]]).items()}
    def action(self,op,h):
        if op not in ("resume","pause") or not re.fullmatch("[a-f0-9]{40}",h):raise ValueError("invalid bounded task intent")
        raw=self.raw()
        if h not in raw:raise RuntimeError("unknown target")
        if self.name=="qbittorrent":
            return self.req("/api/v2/torrents/"+("start" if op=="resume" else "stop"),urllib.parse.urlencode({"hashes":h}).encode(),{"Content-Type":"application/x-www-form-urlencoded"})
        if self.name=="transmission":return self.jsonrpc("torrent_start" if op=="resume" else "torrent_stop",{"ids":[raw[h]["id"]]})
        return self.jsonrpc("core.resume_torrents" if op=="resume" else "core.pause_torrents",[[h]])

def view(s):
    v=s.raw().get(HASH)
    if not v:return {"target":HASH,"present":False}
    return {"target":HASH,"present":True,"paused":bool(v["paused"]),"client_task_count":len(s.raw())}

def actor(a):
    # Independent process, independently authenticated native session. No LLM
    # inference claimed; the agent arm is an executable typed contract consumer.
    result={"schema":SCHEMA,"audience":a.audience,"intent_id":"shared-resume-1","target":HASH,"operation":a.op}
    try:
        lab.PORTS[a.client]=a.port
        s=Session(a.client,a.cid,"agent_key" if a.audience=="agent" and a.client=="qbittorrent" else "password")
        s.connect()
        result["before"]=view(s)
        if not result["before"]["present"]:raise RuntimeError("target missing")
        Path(a.ready).write_text("ready")
        lab.wait(lambda:Path(a.go).exists(),40)
        result["start_ns"]=time.monotonic_ns()
        s.action(a.op,HASH)
        result["end_ns"]=time.monotonic_ns()
        result["accepted"]=True
        result["after"]=view(s)
    except Exception as e:
        result["accepted"]=False;result["error_type"]=type(e).__name__
        if isinstance(e,RuntimeError):result["safe_error"]=str(e)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["accepted"] else 1

def browser_login(page,name,base,row):
    row["browser_stage"]="navigate"
    response=page.goto(base+("/transmission/web/" if name=="transmission" else "/"),wait_until="domcontentloaded",timeout=30000)
    row["navigation_status"]=response.status if response else None
    if name=="qbittorrent":
        row["browser_stage"]="qbt_login"
        page.locator("#username").fill("admin")
        page.locator("#password").fill(os.environ["LAB_QBT_PASSWORD"])
        page.locator("#loginButton").click()
        page.locator("#startButton").wait_for(timeout=20000)
    elif name=="deluge":
        row["browser_stage"]="deluge_login"
        p=page.locator("#_password")
        p.wait_for(state="visible",timeout=20000)
        p.fill("deluge")
        p.press("Enter")
        p.wait_for(state="hidden",timeout=15000)
        row["browser_stage"]="deluge_first_login_and_connection"
        # Source-defined first-login confirmation precedes checkConnected().
        for _ in range(40):
            if task_locator(page,name).is_visible():break
            no=page.locator("button:visible").filter(has_text=re.compile(r"^No$"))
            if no.count():
                no.first.click(timeout=2000)
            else:
                con=page.locator("button:visible").filter(has_text=re.compile(r"^Connect$"))
                if con.count():
                    hosts=page.locator(".x-window:visible .x-list-body dl:visible")
                    if not hosts.count():hosts=page.locator(".x-window:visible .x-list-body .x-list-selected:visible")
                    if hosts.count():
                        hosts.first.click(timeout=2000)
                        con.first.click(timeout=2000)
            page.wait_for_timeout(500)
    else:
        page.locator("body").wait_for(timeout=20000)

def audit(page,axe_path):
    page.add_script_tag(path=str(axe_path))
    result=page.evaluate("""async () => { const r=await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}}); return {violations:r.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.length})),incomplete:r.incomplete.map(v=>({id:v.id,nodes:v.nodes.length})),passes:r.passes.length}; }""")
    return result

def snapshot_layout(page):
    return page.evaluate("""() => ({lang:document.documentElement.lang||null, width:innerWidth, scroll_width:document.documentElement.scrollWidth, height:innerHeight, buttons:document.querySelectorAll('button,[role=button]').length, live_regions:document.querySelectorAll('[aria-live],[role=status],[role=alert]').length})""")

def task_locator(page,name):
    if name in ("transmission","deluge"):
        return page.locator(".torrent-name").filter(has_text=re.compile("^"+re.escape(NAME)+"$")).first
    return page.get_by_text(NAME,exact=True).first

def select_and_control(page,name):
    target=task_locator(page,name)
    target.wait_for(state="visible",timeout=30000)
    target.click(timeout=10000)
    if name=="qbittorrent":sel="#startButton"
    elif name=="transmission":sel='button[data-action="resume-selected-torrents"]'
    else:sel="#resume button"
    button=page.locator(sel+":visible").first
    button.wait_for(timeout=10000)
    # Tab traversal is actual keyboard input, not a programmatic focus.
    focused=False
    for _ in range(64):
        if page.evaluate("(s)=>!!document.activeElement?.closest(s)",sel):
            focused=True;break
        page.keyboard.press("Tab")
    focus_style=page.evaluate("""()=>{const el=document.activeElement;if(!el)return null;const c=getComputedStyle(el);return {outline:c.outlineStyle,outline_width:c.outlineWidth,box_shadow:c.boxShadow!=='none'}}""")
    return button,{"resume_tab_reachable":focused,"resume_focus_style":focus_style,"row_selected_by_pointer":True}

def start_ui(page,button,keys):
    if keys["resume_tab_reachable"]:
        page.keyboard.press("Enter")
        return "keyboard"
    button.click(timeout=5000)
    return "pointer"

def anonymous_test(name,port,cid):
    s=lab.Client(name,cid)
    try:
        if name=="qbittorrent":s.req("/api/v2/app/version")
        elif name=="transmission":
            # Use native unauthenticated RPC without the authenticated helper.
            s.req("/transmission/rpc",b'{"jsonrpc":"2.0","id":1,"method":"session_get","params":{}}',{"Content-Type":"application/json"})
        else:
            v=json.loads(s.req("/json",b'{"id":1,"method":"core.get_torrents_status","params":[{},["name"]]}',{"Content-Type":"application/json"}))
            err=v.get("error")
            # An arbitrary RPC/method error is not proof of authorization denial.
            return {"denied":bool(isinstance(err,dict) and err.get("code")==1),"mechanism":"native_json_rpc","error_code":err.get("code") if isinstance(err,dict) else None}
    except urllib.error.HTTPError as e:
        return {"denied":e.code in (401,403),"http_status":e.code}
    except Exception as e:return {"denied":None,"error_type":type(e).__name__}
    return {"denied":False}

def native_cli(name,cid):
    exe={"transmission":"transmission-remote","deluge":"deluge-console","qbittorrent":"qbittorrent-nox"}[name]
    p=lab.command("docker","exec",cid,"sh","-c","command -v "+exe,check=False)
    if p.returncode:return {"binary":exe,"present":False}
    h=lab.command("docker","exec",cid,exe,"--help",timeout=15,check=False)
    return {"binary":exe,"present":True,"help_exit":h.returncode,"help_bytes":len(h.stdout)+len(h.stderr),
            "remote_task_cli_proven":False,"note":"native binary discovery only; task CLI below is a reference adapter"}

def run(a):
    from playwright.sync_api import sync_playwright
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"client":a.client,"profile":a.profile,"image":lab.IMAGES[a.client],
            "catalog_source":lab.REF,"fixture":{"name":NAME,"infohash":HASH,"payload_sha256":lab.DIGEST,"size":lab.SIZE},
            "native_ui":True,"native_truenas":False,"agent_inference_exercised":False,"separate_native_role_authority_proven":False,
            "repetitions":[],"note":"native UI + independent reference CLI and typed API consumer; no native role or WCAG conformance claim"}
    lab.write_json(out/"audiences.json",report)
    try:
        lab.command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB)
        n=json.loads(lab.command("docker","network","inspect",lab.LAB).stdout)[0]
        assert n["Internal"] and not n["EnableIPv6"]
        lab.command("docker","pull",lab.IMAGES[a.client],timeout=300)
        for rep in range(1,a.reps+1):
            row={"rep":rep,"phase":"prepare","disposition":"NOT_RUN"};report["repetitions"].append(row)
            work=root/str(rep);work.mkdir()
            dc=None;peer=None;tracker=None;children=[]
            try:
                lab.PORTS[a.client]=9091 if a.client=="transmission" and a.profile=="custom-compose" else {"qbittorrent":8081,"transmission":8080,"deluge":8112}[a.client]
                model,downloads=lab.compose_model(a.client,a.profile,a.compose,work)
                if a.client=="qbittorrent":
                    pw,key=qbt_config(model,work);os.environ["LAB_QBT_PASSWORD"]=pw;os.environ["LAB_QBT_KEY"]=key
                cp=work/"compose.json";lab.write_json(cp,model)
                dc=["docker","compose","-p","audience-"+str(rep),"-f",str(cp)]
                # Start the controlled peer before announcing. Creating a paused
                # task prevents pre-resume transfer without inducing peer backoff.
                peer=lab.PeerServer((lab.GW,16881),lab.Peer);peer.good=TASK_HASH;peer.sent=0;peer.lock=threading.Lock()
                threading.Thread(target=peer.serve_forever,daemon=True).start()
                tracker=lab.http.server.ThreadingHTTPServer((lab.GW,18080),lab.Tracker)
                tracker.good=TASK_HASH;tracker.bad=b"\x00"*20;tracker.hits={};tracker.lock=threading.Lock()
                threading.Thread(target=tracker.serve_forever,daemon=True).start()
                row["phase"]="start"
                lab.command(*dc,"up","-d",timeout=180)
                def connected():
                    cid=lab.command(*dc,"ps","-q",a.client).stdout.strip()
                    if not cid:return None
                    ins=json.loads(lab.command("docker","inspect",cid).stdout)[0]
                    if set(ins["NetworkSettings"]["Networks"])!={lab.LAB} or ins["HostConfig"]["PortBindings"]:
                        raise RuntimeError("native container containment mismatch")
                    s=Session(a.client,cid);v=s.connect()
                    return cid,s,v
                cid,s,v=lab.wait(connected,90)
                row["client_version"]=v;row["image_id"]=lab.command("docker","inspect","--format","{{.Image}}",cid).stdout.strip()
                row["anonymous"]=anonymous_test(a.client,lab.PORTS[a.client],cid)
                row["native_cli"]=native_cli(a.client,cid)
                row["phase"]="stage_paused"
                s.add_paused(META);lab.wait(lambda:s.raw().get(HASH),35)
                lab.wait(lambda:s.raw()[HASH]["paused"],30)
                assert set(s.raw())=={HASH}
                row["paused_creation_verified"]=True
                assert peer.sent==0 and s.status()[HASH]["downloaded"]==0,"payload transferred before task release"
                row["phase"]="browser"
                base=s.base
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(headless=True,args=["--no-proxy-server"])
                    opts={"viewport":{"width":1280,"height":800},"locale":"en-US"}
                    if a.client=="transmission":opts["http_credentials"]={"username":"rdte","password":"synthetic-only-fixture"}
                    context=browser.new_context(**opts)
                    shared_route={"gate":None,"matcher":None}
                    def route_request(route):
                        if urllib.parse.urlsplit(route.request.url).hostname!=lab.CLIENT:
                            route.abort();return
                        match=shared_route["matcher"]
                        if match and match(route.request) and shared_route["gate"]:
                            if not shared_route["gate"].exists():
                                row["barrier_ns"]=time.monotonic_ns()
                                shared_route["gate"].touch()
                        route.continue_()
                    context.route("**/*",route_request)
                    page=context.new_page()
                    page.on("dialog",lambda d:d.dismiss())
                    try:
                        browser_login(page,a.client,base,row)
                        row["browser_stage"]="target_and_control"
                        button,keys=select_and_control(page,a.client)
                    except Exception:
                        try:
                            row["browser_failure_shape"]={"path":urllib.parse.urlsplit(page.url).path,"password_fields":page.locator("input[type=password]:visible").count(),"visible_dialogs":page.locator(".x-window:visible,[role=dialog]:visible").count(),"visible_torrent_name_nodes":page.locator(".torrent-name:visible").count(),"task_visible":task_locator(page,a.client).is_visible()}
                            page.screenshot(path=str(out/f"rep{rep}-browser-blocked.png"),animations="disabled",mask=page.locator("input,textarea"),timeout=5000)
                        except Exception:pass
                        raise
                    row["human_keyboard"]=keys
                    row["human_layout"]=snapshot_layout(page)
                    row["phase"]="accessibility_audit"
                    try:row["axe"]=audit(page,a.axe)
                    except Exception as e:row["axe"]={"error_type":type(e).__name__}
                    page.screenshot(path=str(out/f"rep{rep}-desktop-before.png"),animations="disabled")
                    row["phase"]="concurrent_resume"
                    requests=[]
                    responses=[]
                    native_id=s.raw()[HASH].get("id")
                    def matches(req):
                        if req.method!="POST":return False
                        path=urllib.parse.urlsplit(req.url).path
                        data=req.post_data or ""
                        if a.client=="qbittorrent":match=path.endswith("/torrents/start");target=HASH in data
                        elif a.client=="transmission":
                            match=path.endswith("/rpc") and ("torrent_start" in data or "torrent-start" in data)
                            try:
                                v=json.loads(data);params=v.get("params",v.get("arguments",{}));ids=params.get("ids",[])
                                target=native_id in ids or HASH in ids
                            except Exception:target=False
                        else:
                            match=path.endswith("/json") and ("core.resume_torrent" in data)
                            target=HASH in data
                        return bool(match and target)
                    def observe(req):
                        if matches(req):requests.append({"target_match":True,"time_ns":time.monotonic_ns()})
                    page.on("request",observe)
                    page.on("response",lambda resp:responses.append(resp) if matches(resp.request) else None)
                    gate=work/"go"
                    shared_route.update(gate=gate,matcher=matches)
                    ready=[]
                    for audience in ("automation","agent"):
                        rp=work/("ready-"+audience);ready.append(rp)
                        cmd=[sys.executable,str(Path(__file__).resolve()),"actor","--client",a.client,"--port",str(lab.PORTS[a.client]),"--cid",cid,"--audience",audience,"--op","resume","--ready",str(rp),"--go",str(gate)]
                        children.append(subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
                    lab.wait(lambda:all(p.exists() for p in ready),35)
                    row["all_machine_actors_ready"]=True
                    assert peer.sent==0 and s.raw()[HASH]["paused"],"premature transfer or resume"
                    row["pre_release_payload_bytes"]=peer.sent
                    try:
                        row["human_action_mode"]=start_ui(page,button,keys)
                    except Exception as e:
                        row["human_action_error"]=type(e).__name__
                    page.wait_for_timeout(1800)
                    row["barrier_released_by_native_ui"]=gate.exists()
                    if not gate.exists():
                        row["barrier_ns"]=time.monotonic_ns();gate.touch()
                    shared_route.update(gate=None,matcher=None)
                    row["human_resume_requests"]=requests
                    reply=[]
                    for resp in responses:
                        ok=200<=resp.status<300
                        if ok and a.client!="qbittorrent":
                            try:
                                v=resp.json()
                                ok=not v.get("error") and v.get("result","success")!="error"
                            except Exception:ok=False
                        reply.append({"http_status":resp.status,"accepted":ok})
                    row["human_resume_responses"]=reply
                    results=[]
                    for c in children:
                        stdout,_=c.communicate(timeout=40)
                        try:results.append(json.loads(stdout))
                        except ValueError:results.append({"accepted":False,"error_type":"invalid_process_receipt"})
                    children=[]
                    row["actor_receipts"]=results
                    row["three_commands_observed"]=row["barrier_released_by_native_ui"] and any(x["target_match"] for x in requests) and any(x["accepted"] for x in reply) and len(results)==2 and all(x.get("accepted") and x.get("target")==HASH for x in results)
                    starts=[x["start_ns"] for x in results if "start_ns" in x]+[x["time_ns"] for x in requests]
                    row["command_start_spread_ms"]=round((max(starts)-min(starts))/1e6,3) if len(starts)>=3 else None
                    row["native_ui_acknowledged"]=any(x["accepted"] for x in reply)
                    row["same_task_no_duplicate"]=set(s.raw())=={HASH}
                    row["resume_state_observed"]=not s.raw()[HASH]["paused"]
                    if not row["resume_state_observed"]:raise RuntimeError("shared resume did not converge")
                    row["phase"]="actual_transfer"
                    f=downloads/NAME
                    try:
                        lab.wait(lambda:f.is_file() and f.stat().st_size==lab.SIZE and hashlib.sha256(f.read_bytes()).hexdigest()==lab.DIGEST and s.status()[HASH]["left"]==0,120)
                    finally:
                        row["transfer_observation"]={"peer_bytes":peer.sent,"tracker_announces":tracker.hits.get(TASK_HASH,0),"observed_file_size":f.stat().st_size if f.is_file() else None}
                        try:row["transfer_observation"]["client_status"]=s.status().get(HASH)
                        except Exception:pass
                    row["verified_transfer"]=peer.sent>=lab.SIZE and tracker.hits.get(TASK_HASH,0)>0
                    row["actual_bytes_sent"]=peer.sent
                    row["automation_final"]=view(s)
                    # New independent session reads the identical operation target.
                    ag=Session(a.client,cid,"agent_key" if a.client=="qbittorrent" else "password");ag.connect()
                    row["agent_final"]=view(ag)
                    page.wait_for_timeout(3000)
                    row["human_final_task_visible"]=task_locator(page,a.client).is_visible()
                    page.screenshot(path=str(out/f"rep{rep}-desktop-after.png"),animations="disabled")
                    row["phase"]="mobile"
                    page.set_viewport_size({"width":390,"height":844});page.wait_for_timeout(1000)
                    row["mobile_layout"]=snapshot_layout(page)
                    row["mobile_task_visible"]=task_locator(page,a.client).is_visible()
                    page.screenshot(path=str(out/f"rep{rep}-mobile-after.png"),animations="disabled")
                    # Competing native commands from separate sessions. This is
                    # evidence of raw native behavior, not an accepted policy arbiter.
                    row["phase"]="native_conflict"
                    s.action("pause",HASH);lab.wait(lambda:s.raw()[HASH]["paused"],20)
                    def conflict(op):
                        x=Session(a.client,cid);x.connect();started=time.monotonic_ns()
                        try:x.action(op,HASH);ok=True
                        except Exception:ok=False
                        return {"operation":op,"accepted":ok,"start_ns":started,"end_ns":time.monotonic_ns()}
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        row["native_conflicting_commands"]=list(pool.map(conflict,["resume","pause"]))
                    row["native_conflict_readback"]=view(s)
                    row["native_conflict_guard_proven"]=False
                    browser.close()
                row["disposition"]="SHARED_TASK_SCREEN_PASS" if all(row.get(k) is True for k in ("three_commands_observed","same_task_no_duplicate","resume_state_observed","verified_transfer","human_final_task_visible")) and row["anonymous"]["denied"] is True else "SHARED_TASK_PARTIAL"
                row["phase"]="terminal"
            except Exception as e:
                row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
                if isinstance(e,RuntimeError):row["safe_error"]=str(e)
            finally:
                for c in children:
                    if c.poll() is None:c.kill()
                    c.communicate()
                if dc:lab.command(*dc,"down","--volumes","--remove-orphans",timeout=90,check=False)
                for x in (peer,tracker):
                    if x:x.shutdown();x.server_close()
                for k in ("LAB_QBT_PASSWORD","LAB_QBT_KEY"):os.environ.pop(k,None)
                lab.write_json(out/"audiences.json",report)
    finally:
        lab.command("docker","network","rm",lab.LAB,check=False)
        lab.write_json(out/"audiences.json",report)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if len(report["repetitions"])==a.reps and all(x["disposition"]=="SHARED_TASK_SCREEN_PASS" for x in report["repetitions"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["run","actor"])
    p.add_argument("--client",required=True,choices=lab.IMAGES)
    p.add_argument("--profile",choices=["catalog-render","custom-compose"],default="custom-compose")
    p.add_argument("--compose");p.add_argument("--work");p.add_argument("--out");p.add_argument("--axe",type=Path);p.add_argument("--reps",type=int,default=3)
    p.add_argument("--port",type=int);p.add_argument("--cid");p.add_argument("--audience",choices=["automation","agent"]);p.add_argument("--op",choices=["resume","pause"]);p.add_argument("--ready");p.add_argument("--go")
    a=p.parse_args()
    sys.exit(run(a) if a.mode=="run" else actor(a))

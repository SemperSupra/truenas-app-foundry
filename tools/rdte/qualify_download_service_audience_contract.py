#!/usr/bin/env python3
"""Public-only three-surface fixture over the exact scoped reference.
Browser, CLI and official MCP stdio clients; not a production UI or identity system.
"""
import argparse
import asyncio
import html
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer
import qualify_scoped_download_reference as ref
from qualify_download_service_candidates import HTTP, fresh_peer, ready_file, lab, canon

SCHEMA="public-scoped-service-audience-reference/v1"
KEY="shared-intent"
LOCALES={
"en":["Download queue","Access token","Load queues","Queue","Intent key","Submit download","Refresh tasks","Task list","Status"],
"de":["Download-Warteschlange","Zugriffstoken","Warteschlangen laden","Warteschlange","Auftragsschlüssel","Download beauftragen","Aufgaben aktualisieren","Aufgabenliste","Status"],
"th":["คิวดาวน์โหลด","โทเค็นการเข้าถึง","โหลดคิว","คิว","รหัสคำขอ","ส่งคำขอดาวน์โหลด","รีเฟรชงาน","รายการงาน","สถานะ"]
}
def web_page(lang):
    t,p,l,q,k,b,r,h,st=[html.escape(x) for x in LOCALES[lang]]
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{t}</title>
<style>body{{margin:1rem auto;padding:0 1rem;max-width:38rem;color:#17233a;background:#fff;font:1rem system-ui,sans-serif}}main{{display:grid;gap:1rem}}label{{display:block;font-weight:600}}input,select,button{{display:block;font:inherit;width:100%;box-sizing:border-box;padding:.7rem;margin:.25rem 0 1rem}}button{{background:#163965;color:#fff;border:2px solid #163965;border-radius:.25rem}}:focus-visible{{outline:3px solid #ad4200;outline-offset:3px}}li,p{{overflow-wrap:anywhere}}[role=status]{{min-height:2rem}}</style></head>
<body><main><h1>{t}</h1><form id="form"><label for="token">{p}</label><input id="token" type="password" autocomplete="off" required><button id="load" type="button">{l}</button>
<label for="queue">{q}</label><select id="queue" required></select><label for="key">{k}</label><input id="key" required maxlength="80"><button id="submit" type="submit">{b}</button><button id="refresh" type="button">{r}</button></form>
<section><h2>{st}</h2><p id="feedback" role="status" aria-live="polite"></p><h2>{h}</h2><ul id="tasks"></ul></section></main>
<script>
const el=(s)=>document.getElementById(s);let revs={{}};
async function request(path,method="GET",body=null){{
 const options={{method,headers:{{Authorization:"Bearer "+el("token").value}}}};
 if(body!==null){{options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}}
 const response=await fetch(path,options);return {{http:response.status,...await response.json()}};
}}
function status(s){{el("feedback").textContent=s;}}
async function refresh(){{
 const q=el("queue").value;
 const v=await request("/queues/"+q+"/tasks");
 el("tasks").replaceChildren();
 for(const x of (v.tasks||[])){{const li=document.createElement("li");li.textContent=x.id+" "+x.state;el("tasks").append(li);}}
 status(v.http===200?"TASKS_LOADED":v.code);
}}
el("load").addEventListener("click",async()=>{{try{{
 const v=await request("/queues");if(v.http!==200){{status(v.code);return;}}
 el("queue").replaceChildren();revs={{}};
 for(const q of v.queues){{const option=document.createElement("option");option.value=q.id;option.textContent=q.id;el("queue").append(option);revs[q.id]=q.revision;}}
 status("QUEUES_LOADED");
}}catch(e){{status("REQUEST_FAILED");}}}});
el("form").addEventListener("submit",async e=>{{e.preventDefault();try{{
 const q=el("queue").value;const v=await request("/queues/"+q+"/intents","POST",{{key:el("key").value,fixture:q,expected_revision:revs[q]}});
 status(v.code+" "+(v.task||""));
}}catch(e){{status("REQUEST_FAILED");}}}});
el("refresh").addEventListener("click",async()=>{{try{{await refresh();}}catch(e){{status("REQUEST_FAILED");}}}});
</script></body></html>""".encode()

class BrowserHandler(ref.Handler):
    def do_GET(self):
        path=urllib.parse.urlsplit(self.path)
        if path.path=="/":
            lang=urllib.parse.parse_qs(path.query).get("lang",["en"])[0]
            if lang not in LOCALES:lang="en"
            body=web_page(lang)
            self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        else:super().do_GET()

def client():
    url=os.environ["RDTE_REFERENCE_URL"]
    if not url.startswith("http://127.0.0.1:"):raise RuntimeError("reference URL not loopback")
    return HTTP(url,os.environ["RDTE_REFERENCE_TOKEN"])
def request(http,method,path,body=None):
    status,v=http.json(method,path,body)
    return {"http":status,**v}
def submit(http,queue,key,fixture,expected_revision):
    return request(http,"POST","/queues/"+queue+"/intents",{"key":key,"fixture":fixture,"expected_revision":expected_revision})
def read(http,queue):
    return request(http,"GET","/queues/"+queue+"/tasks")
def cli(a):
    c=client()
    if a.mode=="cli-submit":
        qs=request(c,"GET","/queues");rev=next(x["revision"] for x in qs["queues"] if x["id"]=="shared")
        Path(a.ready).touch();lab.wait(lambda:Path(a.gate).exists(),40)
        start=time.monotonic_ns();v=submit(c,"shared",KEY,"shared",rev)
        print(canon({"receipt":v,"start_ns":start,"end_ns":time.monotonic_ns()}))
    else:print(canon(read(c,a.queue)))
    return 0
def mcp_server():
    from mcp.server.fastmcp import FastMCP
    from pydantic import BaseModel
    mcp=FastMCP("synthetic-scoped-download-reference")
    c=client()
    class QueueResult(BaseModel):
        http:int
        queues:list[dict]=[]
        code:str|None=None
    class TaskResult(BaseModel):
        http:int
        tasks:list[dict]=[]
        code:str|None=None
    class Receipt(BaseModel):
        http:int
        code:str
        task:str|None=None
    @mcp.tool()
    def list_queues()->QueueResult:
        """List only queues permitted to the authenticated synthetic principal."""
        return QueueResult(**request(c,"GET","/queues"))
    @mcp.tool()
    def submit_intent(queue:str,key:str,fixture:str,expected_revision:int)->Receipt:
        """Admit one scoped synthetic download intent through the common HTTP contract."""
        return Receipt(**submit(c,queue,key,fixture,expected_revision))
    @mcp.tool()
    def list_tasks(queue:str)->TaskResult:
        """Read authorized canonical task state."""
        return TaskResult(**read(c,queue))
    mcp.run(transport="stdio")
async def agent(a):
    from mcp import ClientSession,StdioServerParameters
    from mcp.client.stdio import stdio_client
    params=StdioServerParameters(command=sys.executable,args=[str(Path(__file__).resolve()),"mcp-server"],env={k:os.environ[k] for k in ("RDTE_REFERENCE_URL","RDTE_REFERENCE_TOKEN")})
    async with stdio_client(params) as (r,w):
        async with ClientSession(r,w) as s:
            await s.initialize()
            tools=await s.list_tools()
            names=sorted(x.name for x in tools.tools)
            async def tool(name,arguments):
                q=await s.call_tool(name,arguments=arguments)
                if q.isError or not isinstance(q.structuredContent,dict):raise RuntimeError("MCP structured tool failure: "+name)
                return q.structuredContent
            qs=await tool("list_queues",{})
            rev=next(x["revision"] for x in qs["queues"] if x["id"]=="shared")
            Path(a.ready).touch()
            await asyncio.to_thread(lab.wait,lambda:Path(a.gate).exists(),40)
            start=time.monotonic_ns()
            v=await tool("submit_intent",{"queue":"shared","key":KEY,"fixture":"shared","expected_revision":rev})
            lab.write_json(Path(a.work)/"agent-first.json",{"receipt":v,"start_ns":start,"end_ns":time.monotonic_ns(),"tools":names})
            await asyncio.to_thread(lab.wait,lambda:(Path(a.work)/"read-gate").exists(),180)
            lab.write_json(Path(a.work)/"agent-final.json",await tool("list_tasks",{"queue":"shared"}))
            await asyncio.to_thread(lab.wait,lambda:(Path(a.work)/"revoke-gate").exists(),60)
            denied_read=await tool("list_tasks",{"queue":"shared"})
            denied_write=await tool("submit_intent",{"queue":"shared","key":KEY,"fixture":"shared","expected_revision":rev})
            surviving=await tool("list_tasks",{"queue":"personal"})
            lab.write_json(Path(a.work)/"agent-revoked.json",{"read":denied_read["http"],"write":denied_write["http"],"personal":surviving["http"],"same_mcp_session":True})
    return 0

def trial(a,work,row,cleanup):
    from playwright.sync_api import sync_playwright
    row["phase"]="prepare_engine"
    fixtures=work/"fixtures";fixtures.mkdir()
    good,meta=lab.fixture(ref.NAMES["shared"]);bad,_=lab.fixture("unreachable-control.bin")
    (fixtures/"shared.torrent").write_bytes(meta)
    lab.command("docker","network","create","--internal","--ipv6=false","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB)
    cleanup.append(lambda:lab.command("docker","network","rm",lab.LAB,check=False))
    peer,tracker=fresh_peer(good,bad)
    cleanup.extend([tracker.server_close,tracker.shutdown,peer.server_close,peer.shutdown])
    cfg,downloads=ref.setup_engine(a,work,fixtures,cleanup,row)
    f=work/"backend-private.json";f.write_text(canon(cfg));f.chmod(0o600)
    tokens={p:secrets.token_urlsafe(32) for p in ("human","automation","agent","other","viewer","expired")}
    db=work/"authority.sqlite";ref.setup_db(db,tokens)
    server=ThreadingHTTPServer(("127.0.0.1",0),BrowserHandler);server.db=db
    threading.Thread(target=server.serve_forever,daemon=True).start()
    cleanup.extend([server.server_close,server.shutdown])
    url="http://127.0.0.1:"+str(server.server_port)
    def env(p):return {**os.environ,"RDTE_REFERENCE_URL":url,"RDTE_REFERENCE_TOKEN":tokens[p]}
    def child(mode,p,*args):
        process=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),mode,*map(str,args)],env=env(p),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        cleanup.append(lambda:process.kill() if process.poll() is None else None)
        return process
    gate=work/"gate";ready_cli=work/"cli-ready";ready_agent=work/"agent-ready"
    c=child("cli-submit","automation","--gate",gate,"--ready",ready_cli)
    m=child("agent","agent","--work",work,"--gate",gate,"--ready",ready_agent)
    row["phase"]="keyboard_browser_and_mcp_ready"
    lab.wait(lambda:ready_cli.exists() and ready_agent.exists(),45)
    lang=a.lang
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        context=browser.new_context(viewport={"width":1280,"height":800},locale=lang)
        page=context.new_page()
        browser_requests=[]
        def routing(route):
            u=urllib.parse.urlsplit(route.request.url)
            if u.scheme!="http" or u.hostname!="127.0.0.1" or u.port!=server.server_port:return route.abort()
            if route.request.method=="POST" and u.path=="/queues/shared/intents" and not gate.exists():
                browser_requests.append(time.monotonic_ns());gate.touch()
            return route.continue_()
        context.route("**/*",routing)
        page.goto(url+"/?lang="+lang)
        row["actual_document_language"]=page.locator("html").get_attribute("lang")
        def tab_to(id):
            page.keyboard.press("Tab")
            if page.evaluate("document.activeElement.id")!=id:raise RuntimeError("keyboard focus order mismatch: "+id)
        tab_to("token");page.keyboard.type(tokens["human"])
        tab_to("load");page.keyboard.press("Enter")
        page.wait_for_function("document.getElementById('feedback').textContent==='QUEUES_LOADED'",timeout=15000)
        tab_to("queue");page.keyboard.press("End")
        if page.locator("#queue").input_value()!="shared":raise RuntimeError("keyboard selected wrong queue")
        tab_to("key");page.keyboard.type(KEY)
        tab_to("submit")
        row["keyboard_focus_visible"]=page.evaluate("getComputedStyle(document.activeElement).outlineStyle!=='none' && parseFloat(getComputedStyle(document.activeElement).outlineWidth)>0")
        row["phase"]="three_audience_admission"
        with page.expect_response(lambda q:q.request.method=="POST" and q.url.endswith("/queues/shared/intents"),timeout=20000) as response:
            page.keyboard.press("Enter")
        b=response.value
        human={"http":b.status,**b.json()}
        page.wait_for_function("document.getElementById('feedback').textContent.startsWith('ADMITTED') || document.getElementById('feedback').textContent.startsWith('REPLAY_NOOP')",timeout=10000)
        stdout,_=c.communicate(timeout=50)
        if c.returncode:raise RuntimeError("independent CLI process failed")
        auto=json.loads(stdout)
        lab.wait(lambda:(work/"agent-first.json").is_file(),40)
        actor=json.loads((work/"agent-first.json").read_text())
        row["admission_receipts"]=[{"audience":"human","receipt":human},{"audience":"automation",**auto},{"audience":"agent",**actor}]
        receipts=[human,auto["receipt"],actor["receipt"]]
        ids={v.get("task") for v in receipts};codes=sorted(v.get("code") for v in receipts)
        row["one_admission_two_replays"]=codes==["ADMITTED","REPLAY_NOOP","REPLAY_NOOP"] and sorted(v["http"] for v in receipts)==[200,200,201] and len(ids)==1 and None not in ids
        assert row["one_admission_two_replays"] and len(browser_requests)==1
        tid=ids.pop()
        starts=[browser_requests[0],auto["start_ns"],actor["start_ns"]]
        row["command_start_spread_ms"]=round((max(starts)-min(starts))/1e6,3)
        row["actual_mcp_tools"]=actor["tools"]
        row["keyboard_only_submission"]=True
        row["phase"]="dispatch_and_verified_payload"
        worker=Path(ref.__file__).resolve()
        p=subprocess.run([sys.executable,str(worker),"worker","--backend",a.backend,"--work",str(work),"--task",tid],capture_output=True,text=True,timeout=120)
        row["worker_disposition"]=p.stdout.strip() if p.returncode==0 else "FAILED"
        if p.returncode or row["worker_disposition"]!="APPLIED":raise RuntimeError("actual backend dispatch failed")
        lab.wait(lambda:ready_file(downloads,ref.NAMES["shared"]),120)
        row["payload_verified"]=peer.sent>=lab.SIZE and tracker.hits.get(good,0)>0 and bool(ready_file(downloads,ref.NAMES["shared"]))
        row["actual_peer_bytes"]=peer.sent
        row["one_native_task"]=len(ref.Engine(cfg,fixtures).all())==1
        d=ref.dbopen(db);row["receipt_count"]=d.execute("select count(*) from receipts").fetchone()[0];d.close()
        tab_to("refresh");page.keyboard.press("Enter")
        page.wait_for_function("(id)=>document.getElementById('tasks').textContent.includes(id+' VERIFIED')",arg=tid,timeout=15000)
        row["browser_final_identity"]=True
        (work/"read-gate").touch()
        cc=child("cli-read","automation","--queue","shared");out,_=cc.communicate(timeout=30)
        if cc.returncode:raise RuntimeError("CLI readback failed")
        v=json.loads(out);lab.wait(lambda:(work/"agent-final.json").is_file(),30)
        av=json.loads((work/"agent-final.json").read_text())
        def readback(x):return x["http"]==200 and len(x["tasks"])==1 and x["tasks"][0]["id"]==tid and x["tasks"][0]["state"]=="VERIFIED"
        row["cli_final_identity"]=readback(v);row["mcp_final_identity"]=readback(av)
        row["phase"]="same_session_revocation"
        human_api=HTTP(url,tokens["human"])
        assert human_api.json("POST","/queues/shared/revoke",{"principal":"agent"})[0]==200
        (work/"revoke-gate").touch()
        lab.wait(lambda:(work/"agent-revoked.json").is_file(),35)
        row["agent_revoked"]=json.loads((work/"agent-revoked.json").read_text())
        m.communicate(timeout=30)
        row["mcp_revoked_same_session"]=m.returncode==0 and row["agent_revoked"]=={"read":404,"write":404,"personal":200,"same_mcp_session":True}
        row["cli_private_queue_denied"]=HTTP(url,tokens["automation"]).json("GET","/queues/personal/tasks")[0]==404
        row["phase"]="browser_accessibility_sample"
        page.add_script_tag(path=str(Path(a.axe).resolve()))
        audit=page.evaluate("""async()=>{const r=await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}});return {violations:r.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.length})),incomplete:r.incomplete.map(v=>({id:v.id,nodes:v.nodes.length})),passes:r.passes.length};}""")
        row["axe_desktop"]=audit
        page.screenshot(path=str(Path(a.out).parent/f"{a.backend}-{a.rep}-{lang}-desktop.png"),mask=[page.locator("#token")],animations="disabled")
        page.set_viewport_size({"width":390,"height":844})
        row["mobile_reflow"]=page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
        row["mobile_task_visible"]=page.locator("#tasks li").is_visible()
        row["axe_mobile"]=page.evaluate("""async()=>{const r=await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}});return {violations:r.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.length})),incomplete:r.incomplete.map(v=>({id:v.id,nodes:v.nodes.length})),passes:r.passes.length};}""")
        page.screenshot(path=str(Path(a.out).parent/f"{a.backend}-{a.rep}-{lang}-mobile.png"),mask=[page.locator("#token")],animations="disabled")
        browser.close()
    row["phase"]="terminal"
    return all(row.get(k) is True for k in ("one_admission_two_replays","keyboard_focus_visible","keyboard_only_submission","payload_verified","one_native_task","browser_final_identity","cli_final_identity","mcp_final_identity","mcp_revoked_same_session","cli_private_queue_denied","mobile_reflow","mobile_task_visible")) and row["receipt_count"]==1 and not row["axe_desktop"]["violations"] and not row["axe_mobile"]["violations"]

def main(a):
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"backend":a.backend,"scope":"synthetic reference UI/CLI/official MCP SDK; actual engine; one locale per repetition; automated accessibility sample, not full WCAG/HLIB/VPN/distributed product qualification","mcp_sdk":"1.26.0","reps":[]}
    out=Path(a.out);lab.write_json(out,report)
    for rep,lang in enumerate(("en","de","th"),1):
        a.rep=rep;a.lang=lang
        row={"rep":rep,"locale":lang,"phase":"preflight"};report["reps"].append(row)
        work=root/str(rep);work.mkdir();cleanup=[]
        try:row["disposition"]="SCREEN_PASS" if trial(a,work,row,cleanup) else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        finally:
            for fn in reversed(cleanup):
                try:fn()
                except Exception:pass
            row["network_removed"]=lab.command("docker","network","inspect",lab.LAB,check=False).returncode!=0
            lab.write_json(out,report)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["network_removed"] for x in report["reps"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["run","cli-submit","cli-read","agent","mcp-server"])
    p.add_argument("--backend",choices=["gopeed","transmission"]);p.add_argument("--asset");p.add_argument("--work");p.add_argument("--out");p.add_argument("--axe");p.add_argument("--gate");p.add_argument("--ready");p.add_argument("--queue")
    a=p.parse_args()
    if a.mode=="mcp-server":mcp_server()
    elif a.mode=="agent":sys.exit(asyncio.run(agent(a)))
    elif a.mode.startswith("cli-"):sys.exit(cli(a))
    else:sys.exit(main(a))

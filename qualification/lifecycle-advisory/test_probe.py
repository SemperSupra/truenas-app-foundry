#!/usr/bin/env python3
"""Actual loopback HTTP/CLI and headless browser smoke tests; synthetic state only."""
import base64, hashlib, json, os, pathlib, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from probe import Core,Server,request,canon
def check(v,label):
    if not v:raise AssertionError(label)
def main(out):
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry","public CI only")
    out.mkdir(parents=True,exist_ok=True)
    records=[]
    def passed(name):
        records.append(name);(out/"receipt.json").write_text(json.dumps({"scope":"generic synthetic lifecycle advisory donor; not product usability or production authorization","passed":records},indent=2));print(name,flush=True)
    with tempfile.TemporaryDirectory(prefix="fdy-advisory-") as tmp:
        root=pathlib.Path(tmp);core=Core(root);before=core.state.read_bytes();data=hashlib.sha256(core.data.read_bytes()).hexdigest()
        server=Server(core);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url="http://127.0.0.1:"+str(server.server_port);op=server.token("operator");obs=server.token("observer")
        def call(route,body,token=op):return request(url,token,route,body)
        def plan(a,t="alpha",token=op):
            status,p=call("plan",{"action":a,"target":t},token);check(status==200,"plan");return p
        def approve(p,token=op):
            status,a=call("approve",{"envelope":p,"acknowledge":True},token);check(status==200,"approve");return a
        def deny(route,body,code,token=op):
            status,r=call(route,body,token);check(status==403 and r["error"]==code,(route,status,r))
        try:
            p=plan("stop");check(p["plan"]["risk"]=="DISRUPTIVE" and p["plan"]["unaffected"]==["beta"] and core.state.read_bytes()==before,"side effect free")
            passed("plan_consequences_no_mutation")
            blocked=plan("erase");check(not blocked["plan"]["allowed"] and blocked["plan"]["risk"]=="IRREVERSIBLE","blocked")
            deny("approve",{"envelope":blocked,"acknowledge":True},"ACTION_DENIED")
            deny("approve",{"envelope":p,"acknowledge":True},"WRONG_PRINCIPAL",obs)
            deny("approve",{"envelope":plan("stop",token=obs),"acknowledge":True},"ACTION_DENIED",obs)
            deny("approve",{"envelope":p,"acknowledge":False},"ACK_REQUIRED")
            deny("plan",{"action":"stop","target":"alpha","force":True},"INVALID_REQUEST")
            passed("destructive_role_ack_force_denials")
            a=approve(p)
            deny("apply",{"envelope":p,"approval":{},"operation_id":"no-approval"},"APPROVAL_REQUIRED")
            tampered=json.loads(json.dumps(p));tampered["plan"]["target"]="beta"
            deny("apply",{"envelope":tampered,"approval":a,"operation_id":"tamper-001"},"PLAN_TAMPERED")
            deny("apply",{"envelope":plan("stop","beta"),"approval":a,"operation_id":"wrong-slot"},"APPROVAL_MISMATCH")
            with core.lock:core.policy+=1
            deny("apply",{"envelope":p,"approval":a,"operation_id":"stale-policy"},"STALE_POLICY")
            p=plan("stop");a=approve(p)
            with core.lock:core.slots["alpha"]["generation"]+=1;core.persist()
            deny("apply",{"envelope":p,"approval":a,"operation_id":"stale-state"},"STALE_TARGET")
            p=plan("stop");a=approve(p)
            with core.lock:actual=core.clock;core.clock=lambda:actual()+60
            deny("apply",{"envelope":p,"approval":a,"operation_id":"expired-plan"},"EXPIRED_PLAN")
            with core.lock:core.clock=actual
            check(core.slots["alpha"]["state"]==core.slots["beta"]["state"]=="running","denials no effect")
            passed("approval_scope_tamper_policy_target_expiry_denials")
            env=dict(os.environ,FIXTURE_SESSION=op)
            proc=subprocess.run([sys.executable,str(pathlib.Path(__file__).with_name("probe.py")),"--url",url,"plan",json.dumps({"action":"erase","target":"alpha"})],env=env,capture_output=True,text=True,timeout=8)
            check(proc.returncode==0 and json.loads(proc.stdout)["plan"]["reason"]=="PROHIBITED_OPERATION","CLI same consequence")
            passed("actual_cli_http_parity")
            # Real browser using the standard runner's Chrome/ChromeDriver; no downloaded JS dependencies.
            driver=shutil.which("chromedriver")
            check(driver is not None,"ChromeDriver available")
            with socket.socket() as reserve:reserve.bind(("127.0.0.1",0));port=reserve.getsockname()[1]
            wdurl="http://127.0.0.1:"+str(port);wd=subprocess.Popen([driver,"--port="+str(port),"--allowed-ips=127.0.0.1"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            sid=None
            def web(method,path,body=None):
                req=urllib.request.Request(wdurl+path,data=None if body is None else canon(body),headers={"Content-Type":"application/json"},method=method)
                with urllib.request.urlopen(req,timeout=15) as res:return json.load(res)["value"]
            def wait(fn):
                end=time.monotonic()+10
                while time.monotonic()<end:
                    try:
                        x=fn()
                        if x:return x
                    except (OSError,urllib.error.URLError):pass
                    time.sleep(.1)
                raise AssertionError("bounded browser wait")
            try:
                wait(lambda:web("GET","/status").get("ready"))
                session=web("POST","/session",{"capabilities":{"alwaysMatch":{"browserName":"chrome","goog:chromeOptions":{"args":["--headless=new","--disable-dev-shm-usage","--no-sandbox","--window-size=1100,900"]}}}})
                sid=session["sessionId"];prefix="/session/"+sid
                def js(script,*args):return web("POST",prefix+"/execute/sync",{"script":script,"args":list(args)})
                def click(i):
                    e=web("POST",prefix+"/element",{"using":"css selector","value":"#"+i})
                    key=e["element-6066-11e4-a52e-4f735466cecf"]
                    web("POST",prefix+"/element/"+key+"/click",{})
                def shot(name):(out/name).write_bytes(base64.b64decode(web("GET",prefix+"/screenshot")))
                def choose(value):js("let s=document.getElementById('action');s.value=arguments[0];s.dispatchEvent(new Event('change'));",value)
                def has(text):return js("return document.getElementById('status').textContent.includes(arguments[0])",text)
                web("POST",prefix+"/url",{"url":url})
                web("POST",prefix+"/cookie",{"cookie":{"name":"fixture_session","value":op,"path":"/","httpOnly":True,"sameSite":"Strict"}})
                choose("erase");click("review");wait(lambda:has("Review only"))
                check(js("return document.getElementById('confirmation').hidden && document.getElementById('advisory').textContent.includes('not permitted')"),"browser destructive denial")
                shot("blocked-destructive.png");click("cancel")
                choose("stop");click("review");wait(lambda:has("Review only"))
                check(js("return document.getElementById('approve').disabled && document.getElementById('apply').disabled"),"default nonmutating")
                check(js("return document.getElementById('facts').textContent.includes('State at planning') && !document.getElementById('facts').textContent.includes('Current state')"),"historical plan label")
                shot("novice-review.png")
                click("ack");click("approve");wait(lambda:has("Plan approved"))
                check(core.slots["alpha"]["state"]=="running","approval not apply")
                click("apply");wait(lambda:has("Verified outcome"))
                check(core.slots["alpha"]["state"]=="stopped" and core.slots["beta"]["state"]=="running","real browser targeted effect")
                check(js("return document.getElementById('review-heading').textContent.includes('Verified operation result') && document.getElementById('facts').textContent.includes('Verified state at completion') && document.getElementById('cancel').textContent==='Close result'"),"verified outcome distinguished from plan")
                shot("verified-outcome.png")
                click("cancel");check(has("Completed operation was not undone") and core.slots["alpha"]["state"]=="stopped","close result cannot undo operation")
                passed("actual_browser_blocked_plan_approve_apply")
            finally:
                if sid:
                    try:web("DELETE","/session/"+sid)
                    except OSError:pass
                wd.terminate()
                try:wd.wait(timeout=5)
                except subprocess.TimeoutExpired:wd.kill();wd.wait(timeout=5)
            p=plan("stop","beta");a=approve(p);body={"envelope":p,"approval":a,"operation_id":"verified-beta"}
            status,v=call("apply",body);check(status==200 and v["outcome"]=="VERIFIED","apply")
            status,v=call("apply",body);check(status==200 and v["outcome"]=="VERIFIED_NOOP","idempotent no-op")
            deny("apply",dict(body,envelope=plan("stop")),"IDEMPOTENCY_CONFLICT")
            check(hashlib.sha256(core.data.read_bytes()).hexdigest()==data,"retained bytes")
            passed("verified_apply_idempotency_retained_bytes")
        finally:server.shutdown();server.server_close();thread.join(timeout=3)
    check(not root.exists(),"owned cleanup");passed("owned_cleanup")
if __name__=="__main__":main(pathlib.Path(sys.argv[1]))

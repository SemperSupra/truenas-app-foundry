#!/usr/bin/env python3
"""Disposable generic lifecycle advisory demonstration; never a production service."""
import argparse, hashlib, hmac, http.server, json, os, pathlib, re, secrets, sys, tempfile, threading, time, urllib.request, urllib.error
HERE=pathlib.Path(__file__).resolve().parent
def canon(x):return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()
def digest(x):return hashlib.sha256(canon(x)).hexdigest()
class Denied(Exception):pass
def require(v,code):
    if not v:raise Denied(code)
class Core:
    def __init__(self,root):
        self.root=root;self.lock=threading.RLock();self.key=secrets.token_bytes(32)
        self.policy=1;self.clock=time.monotonic
        self.receipts={};self.grants={"operator":{"stop","inspect"},"observer":{"inspect"}}
        self.slots={"alpha":{"identity":"fixture-alpha","generation":1,"state":"running"},
                    "beta":{"identity":"fixture-beta","generation":1,"state":"running"}}
        self.data=root/"retained.bin";self.data.write_bytes(b"synthetic immutable retained sentinel")
        self.state=root/"state.json";self.persist()
    def persist(self):
        p=self.state.with_suffix(".tmp");p.write_bytes(canon(self.slots));os.replace(p,self.state)
    def sign(self,p):return hmac.new(self.key,canon(p),hashlib.sha256).hexdigest()
    def plan(self,principal,request):
        with self.lock:
            require(type(request) is dict and set(request)=={"action","target"},"INVALID_REQUEST")
            a,t=request["action"],request["target"]
            require(type(t) is str and t in self.slots,"UNKNOWN_TARGET")
            require(type(a) is str and a in ("inspect","stop","erase"),"UNKNOWN_ACTION")
            require(principal in self.grants,"UNAUTHORIZED")
            slot=self.slots[t];allowed=a in self.grants[principal]
            effect={"inspect":"No state change.","stop":"Stops the selected synthetic service; active work may be interrupted.","erase":"Permanent deletion is prohibited in this fixture."}[a]
            risk={"inspect":"READ_ONLY","stop":"DISRUPTIVE","erase":"IRREVERSIBLE"}[a]
            p={"action":a,"target":t,"identity":slot["identity"],"generation":slot["generation"],"before":slot["state"],
               "after":"stopped" if a=="stop" else slot["state"],"policy":self.policy,"principal":principal,
               "expires":int(self.clock())+30,"risk":risk,"allowed":allowed,"effect":effect,
               "retained_data":"No deletion; retained bytes must remain unchanged.",
               "unaffected":[k for k in self.slots if k!=t],"recovery":"Start the service again under a separate admitted intent." if a=="stop" else "No recovery action required.",
               "reason":"READY" if allowed else ("PROHIBITED_OPERATION" if a=="erase" else "MISSING_GRANT")}
            return {"plan":p,"digest":digest(p),"seal":self.sign(p)}
    def verify_plan(self,principal,envelope):
        require(type(envelope) is dict and set(envelope)=={"plan","digest","seal"},"INVALID_PLAN")
        p=envelope["plan"]
        require(type(p) is dict and type(envelope["seal"]) is str and hmac.compare_digest(self.sign(p),envelope["seal"]) and envelope["digest"]==digest(p),"PLAN_TAMPERED")
        require(p["principal"]==principal,"WRONG_PRINCIPAL")
        require(self.clock()<p["expires"],"EXPIRED_PLAN")
        require(p["policy"]==self.policy,"STALE_POLICY")
        require(p["allowed"] and p["action"] in self.grants.get(principal,set()),"ACTION_DENIED")
        s=self.slots[p["target"]]
        require(s["identity"]==p["identity"] and s["generation"]==p["generation"] and s["state"]==p["before"],"STALE_TARGET")
        return p
    def approve(self,principal,body):
        with self.lock:
            require(type(body) is dict and set(body)=={"envelope","acknowledge"} and body["acknowledge"] is True,"ACK_REQUIRED")
            p=self.verify_plan(principal,body["envelope"])
            require(p["action"]=="stop","NOT_APPROVABLE")
            a={"digest":body["envelope"]["digest"],"principal":principal,"expires":p["expires"],"nonce":secrets.token_hex(16)}
            return {"approval":a,"seal":self.sign(a)}
    def apply(self,principal,body):
        with self.lock:
            require(type(body) is dict and set(body)=={"envelope","approval","operation_id"},"INVALID_APPLY")
            k=body["operation_id"];require(type(k) is str and re.fullmatch(r"[a-zA-Z0-9-]{8,64}",k),"INVALID_OPERATION_ID")
            identity=digest({"principal":principal,"envelope":body["envelope"],"approval":body["approval"]})
            if k in self.receipts:
                old,r=self.receipts[k];require(identity==old,"IDEMPOTENCY_CONFLICT")
                require("stop" in self.grants.get(principal,set()),"ACTION_DENIED")
                s=self.slots[r["target"]]
                require(s["state"]=="stopped" and s["generation"]==r["generation"] and s["identity"]==r["identity"],"RECONCILE_REQUIRED")
                return dict(r,outcome="VERIFIED_NOOP")
            p=self.verify_plan(principal,body["envelope"]);require(p["action"]=="stop","ACTION_DENIED")
            e=body["approval"];require(type(e) is dict and set(e)=={"approval","seal"},"APPROVAL_REQUIRED")
            a=e["approval"];require(type(a) is dict and type(e["seal"]) is str and hmac.compare_digest(self.sign(a),e["seal"]),"INVALID_APPROVAL")
            require(a["digest"]==body["envelope"]["digest"] and a["principal"]==principal and self.clock()<a["expires"],"APPROVAL_MISMATCH")
            require(not any(v[1]["approval_nonce"]==a["nonce"] for v in self.receipts.values()),"APPROVAL_REPLAY")
            s=self.slots[p["target"]]
            s["state"]="stopped";s["generation"]+=1;self.persist()
            require(json.loads(self.state.read_text())[p["target"]]==s,"VERIFY_FAILED")
            observed=json.loads(self.state.read_text())[p["target"]]
            result={"outcome":"VERIFIED","target":p["target"],"identity":observed["identity"],"generation":observed["generation"],"observed_state":observed["state"],"approval_nonce":a["nonce"]}
            self.receipts[k]=(identity,result)
            return result
class Server(http.server.ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,core):
        self.core=core
        # Ephemeral synthetic session identities, no real authentication/HLIB claim.
        self.sessions={secrets.token_hex(24):p for p in ("operator","observer")}
        super().__init__(("127.0.0.1",0),Handler)
    def token(self,p):return next(k for k,v in self.sessions.items() if v==p)
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def reply(self,status,data,mime="application/json"):
        b=data if isinstance(data,bytes) else canon(data)
        self.send_response(status);self.send_header("Content-Type",mime);self.send_header("Content-Length",str(len(b)));self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(b)
    def principal(self):
        token=self.headers.get("Authorization","").removeprefix("Bearer ")
        if not token:
            token=self.headers.get("Cookie","").removeprefix("fixture_session=")
        require(token in self.server.sessions,"UNAUTHORIZED")
        return self.server.sessions[token]
    def do_GET(self):
        if self.path=="/":self.reply(200,(HERE/"index.html").read_bytes(),"text/html; charset=utf-8");return
        self.reply(404,{"error":"UNKNOWN_ROUTE"})
    def do_POST(self):
        try:
            principal=self.principal()
            require(self.path in ("/plan","/approve","/apply"),"UNKNOWN_ROUTE")
            require(self.headers.get("Content-Type")=="application/json","INVALID_CONTENT_TYPE")
            n=int(self.headers.get("Content-Length","0"));require(0<n<=32768,"INVALID_LENGTH")
            body=json.loads(self.rfile.read(n));method=getattr(self.server.core,self.path[1:])
            self.reply(200,method(principal,body))
        except Denied as e:self.reply(403,{"error":str(e)})
        except (ValueError,TypeError,KeyError):self.reply(400,{"error":"INVALID_REQUEST"})
def request(url,token,route,body):
    q=urllib.request.Request(url+"/"+route,canon(body),{"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(q,timeout=4) as res:return res.status,json.load(res)
    except urllib.error.HTTPError as e:return e.code,json.load(e)
def main():
    parser=argparse.ArgumentParser(description="Synthetic lifecycle planner: inspect consequences before requesting approval; never touches real resources.")
    parser.add_argument("--url",required=True);parser.add_argument("route",choices=("plan","approve","apply"))
    parser.add_argument("body",help="JSON request from stdin if '-'")
    a=parser.parse_args();require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]+",a.url),"LOOPBACK_ONLY")
    status,obj=request(a.url,os.environ.get("FIXTURE_SESSION",""),a.route,json.loads(sys.stdin.read() if a.body=="-" else a.body))
    print(json.dumps(obj));return 0 if status==200 else 3
if __name__=="__main__":sys.exit(main())

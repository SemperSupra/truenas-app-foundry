#!/usr/bin/env python3
"""Public synthetic Deluge native daemon authority witness. Disposable runner only."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

SCHEMA="public-deluge-native-authority/v1"
NAME="role-shared-synthetic.bin"
PRIVATE="role-private-synthetic.bin"
def classify(e):
    # Only emit a bounded error taxonomy, never remote exception messages.
    s=type(e).__name__+" "+str(e)
    for k in ("NotAuthorizedError","BadLoginError","AuthenticationRequired","NotAuthenticatedError"):
        if k in s:return k
    return type(e).__name__

def worker(a):
    from twisted.internet import defer, task
    from deluge.ui.client import Client
    from deluge.common import get_version
    result={"schema":SCHEMA,"native_daemon_version":get_version(),"phase":"connect","observations":{}}
    obs=result["observations"]
    clients=[]
    @defer.inlineCallbacks
    def connect(user,password):
        c=Client();clients.append(c)
        yield c.connect("127.0.0.1",58846,user,password)
        if not c.connected() or c.get_auth_user()!=user:raise RuntimeError("native session identity mismatch")
        return c
    @defer.inlineCallbacks
    def outcome(fn,*args):
        try:
            v=yield fn(*args)
            return {"accepted":True},v
        except Exception as e:
            return {"accepted":False,"error_type":classify(e)},None
    @defer.inlineCallbacks
    def run(reactor):
        try:
            # The auth file belongs only to the freshly created disposable image.
            # Do not publish even its generated localclient password.
            rows=[s.split(":",2) for s in Path("/config/auth").read_text().splitlines() if s.startswith("localclient:")]
            if len(rows)!=1:raise RuntimeError("disposable daemon admin missing")
            admin=yield connect(rows[0][0],rows[0][1])
            obs["admin_level"]=admin.get_auth_level()
            assert obs["admin_level"]==10
            result["phase"]="create_roles"
            roles={"rdte-automation":"NORMAL","rdte-actor":"NORMAL","rdte-viewer":"READONLY"}
            passwords={name:secrets.token_urlsafe(24) for name in roles}
            for name,role in roles.items():
                assert (yield admin.core.create_account(name,passwords[name],role))
            op=yield connect("rdte-automation",passwords["rdte-automation"])
            agent=yield connect("rdte-actor",passwords["rdte-actor"])
            viewer=yield connect("rdte-viewer",passwords["rdte-viewer"])
            obs["authenticated_principals"]=[{"name":c.get_auth_user(),"level":c.get_auth_level()} for c in (op,agent,viewer)]
            assert [x["level"] for x in obs["authenticated_principals"]]==[5,5,1]
            result["phase"]="shared_and_private_creation"
            yield op.core.add_torrent_file_async(NAME,a.meta,{"download_location":"/downloads","add_paused":True,"shared":True})
            yield op.core.add_torrent_file_async(PRIVATE,a.private_meta,{"download_location":"/downloads","add_paused":True,"shared":False})
            keys=["name","owner","shared","state","progress","total_payload_download"]
            own=yield op.core.get_torrents_status({},keys)
            other=yield agent.core.get_torrents_status({},keys)
            assert a.hash in own and a.private_hash in own
            obs["shared_same_target_visible"]=a.hash in other
            obs["private_list_hidden"]=a.private_hash not in other
            obs["shared_owner_verified"]=own[a.hash]["owner"]=="rdte-automation" and own[a.hash]["shared"] is True
            assert own[a.hash]["state"] in ("Paused","Stopped") and own[a.hash]["total_payload_download"]==0
            viewer_read,v=yield outcome(viewer.core.get_torrents_status,{},keys)
            viewer_read["shared_visible"]=bool(isinstance(v,dict) and a.hash in v)
            obs["viewer_read"]=viewer_read
            obs["viewer_mutation"],_=yield outcome(viewer.core.resume_torrents,[a.hash])
            obs["normal_account_management"],_=yield outcome(agent.core.create_account,"rdte-denied",secrets.token_urlsafe(24),"ADMIN")
            # Direct hash negative: enumeration filtering alone is not authorization.
            obs["private_direct_read"],v=yield outcome(agent.core.get_torrent_status,a.private_hash,keys)
            obs["private_direct_read"]["returned_private_identity"]=bool(isinstance(v,dict) and v.get("name")==PRIVATE)
            obs["private_direct_mutation"],_=yield outcome(agent.core.resume_torrents,[a.private_hash])
            yield task.deferLater(reactor,1,lambda:None)
            p=yield admin.core.get_torrent_status(a.private_hash,keys)
            obs["private_task_remained_paused"]=p["state"] in ("Paused","Stopped")
            yield admin.core.pause_torrents([a.private_hash,a.hash])
            result["phase"]="concurrent_native_principals"
            before=time.monotonic_ns()
            ds=[outcome(c.core.resume_torrents,[a.hash]) for c in (op,agent)]
            both=yield defer.DeferredList(ds,consumeErrors=True)
            obs["concurrent_resume_receipts"]=[v[0] if ok else {"accepted":False,"error_type":"DeferredError"} for ok,v in both]
            obs["concurrent_resume_elapsed_ms"]=round((time.monotonic_ns()-before)/1e6,3)
            for _ in range(90):
                state=yield admin.core.get_torrent_status(a.hash,keys)
                if state["progress"]>=99.999:break
                yield task.deferLater(reactor,1,lambda:None)
            obs["shared_status_after"]={k:state[k] for k in ("state","progress","total_payload_download")}
            file=Path("/downloads")/NAME
            obs["native_transfer_verified"]=file.is_file() and file.stat().st_size==4194304 and hashlib.sha256(file.read_bytes()).hexdigest()==a.digest and state["progress"]>=99.999
            op_view=yield op.core.get_torrents_status({},keys)
            agent_view=yield agent.core.get_torrents_status({},keys)
            obs["same_task_no_duplicate"]=sum(k==a.hash for k in op_view)==1 and sum(k==a.hash for k in agent_view)==1
            result["phase"]="credential_revocation"
            obs["remove_account_accepted"]=bool((yield admin.core.remove_account("rdte-actor")))
            # Read and harmless pause probe from the existing TLS session.
            obs["revoked_existing_read"],v=yield outcome(agent.core.get_torrents_status,{},keys)
            obs["revoked_existing_read"]["shared_visible"]=bool(isinstance(v,dict) and a.hash in v)
            obs["revoked_existing_pause"],_=yield outcome(agent.core.pause_torrents,[a.hash])
            obs["revoked_fresh_login"],_=yield outcome(connect,"rdte-actor",passwords["rdte-actor"])
            result["phase"]="terminal"
            denied=lambda x: not x["accepted"] and x.get("error_type") in ("NotAuthorizedError","BadLoginError","AuthenticationRequired","NotAuthenticatedError")
            # Distinct gates; a native role observation is not full product parity.
            result["gates"]={
                "shared_authorized_task":obs["shared_same_target_visible"] and obs["shared_owner_verified"] and obs["same_task_no_duplicate"] and all(x["accepted"] for x in obs["concurrent_resume_receipts"]) and obs["native_transfer_verified"],
                "viewer_can_observe_without_mutating":obs["viewer_read"]["shared_visible"] and denied(obs["viewer_mutation"]),
                "normal_cannot_manage_accounts":denied(obs["normal_account_management"]),
                "private_owner_boundary":obs["private_list_hidden"] and not obs["private_direct_read"]["returned_private_identity"] and not obs["private_direct_mutation"]["accepted"] and obs["private_task_remained_paused"],
                "revocation_fresh_and_existing":denied(obs["revoked_fresh_login"]) and denied(obs["revoked_existing_read"]) and denied(obs["revoked_existing_pause"])}
        except Exception as e:
            result["error_type"]=classify(e)
        finally:
            for c in clients:
                try:
                    if c.connected():yield c.disconnect()
                except Exception:pass
            print(json.dumps(result,sort_keys=True))
    task.react(run)

def host(a):
    import qualify_torrent_synthetic as lab
    out=Path(a.out);out.parent.mkdir(parents=True,exist_ok=True)
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"profile":a.profile,"image":lab.IMAGES["deluge"],"catalog_ref":lab.REF,"native_truenas":False,"web_roles_proven":False,"phase":"preflight"}
    dc=None;peer=None;tracker=None
    try:
        lab.command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB)
        n=json.loads(lab.command("docker","network","inspect",lab.LAB).stdout)[0]
        assert n["Internal"] and not n["EnableIPv6"]
        lab.command("docker","pull",lab.IMAGES["deluge"],timeout=300)
        good,meta=lab.fixture(NAME);bad,private_meta=lab.fixture(PRIVATE)
        report["fixture"]={"shared_infohash":good.hex(),"private_infohash":bad.hex(),"sha256":lab.DIGEST,"size":lab.SIZE}
        peer=lab.PeerServer((lab.GW,16881),lab.Peer);peer.good=good;peer.sent=0;peer.lock=threading.Lock()
        tracker=lab.http.server.ThreadingHTTPServer((lab.GW,18080),lab.Tracker);tracker.good=good;tracker.bad=bad;tracker.hits={};tracker.lock=threading.Lock()
        for x in (peer,tracker):threading.Thread(target=x.serve_forever,daemon=True).start()
        model,downloads=lab.compose_model("deluge",a.profile,a.compose,root)
        cp=root/"compose.json";lab.write_json(cp,model)
        dc=["docker","compose","-p","rdte-native-role","-f",str(cp)]
        lab.command(*dc,"up","-d",timeout=180)
        report["phase"]="daemon_ready"
        def ready():
            cid=lab.command(*dc,"ps","-q","deluge").stdout.strip()
            if not cid:return None
            ins=json.loads(lab.command("docker","inspect",cid).stdout)[0]
            assert set(ins["NetworkSettings"]["Networks"])=={lab.LAB} and not ins["HostConfig"]["PortBindings"]
            if lab.command("docker","exec",cid,"test","-s","/config/auth",check=False).returncode:return None
            c=lab.Client("deluge",cid);v=c.connect()
            return cid,v,ins["Image"]
        cid,v,ident=lab.wait(ready,100);report["version"]=v;report["resolved_image_id"]=ident
        report["phase"]="native_role_worker"
        lab.command("docker","cp",str(Path(__file__).resolve()),cid+":/tmp/rdte_authority.py")
        p=lab.command("docker","exec",cid,"python3","-c","import deluge",check=False)
        exe="python3"
        if p.returncode:
            first=lab.command("docker","exec",cid,"sh","-c",'head -n1 "$(command -v deluged)"').stdout.strip()
            exe=first.removeprefix("#!")
            if not exe.startswith("/") or " " in exe:raise RuntimeError("native interpreter unavailable")
        p=lab.command("docker","exec",cid,exe,"/tmp/rdte_authority.py","worker","--hash",good.hex(),"--private-hash",bad.hex(),"--meta",base64.b64encode(meta).decode(),"--private-meta",base64.b64encode(private_meta).decode(),"--digest",lab.DIGEST,timeout=240,check=False)
        if p.returncode:raise RuntimeError("native worker exit "+str(p.returncode))
        w=json.loads(p.stdout);assert w["schema"]==SCHEMA
        report["native_receipt"]=w
        report["independent_peer_bytes"]=peer.sent
        report["independent_tracker_announces"]=tracker.hits.get(good,0)
        f=downloads/NAME
        report["independent_file_hash_match"]=f.is_file() and hashlib.sha256(f.read_bytes()).hexdigest()==lab.DIGEST
        report["phase"]="terminal"
    except Exception as e:
        report["error_type"]=type(e).__name__
        if isinstance(e,RuntimeError):report["safe_error"]=str(e)
    finally:
        if dc:lab.command(*dc,"down","--volumes","--remove-orphans",timeout=90,check=False)
        for x in (peer,tracker):
            if x:x.shutdown();x.server_close()
        lab.command("docker","network","rm",lab.LAB,check=False)
        lab.write_json(out,report)
        print(json.dumps(report,indent=2,sort_keys=True))
    gates=report.get("native_receipt",{}).get("gates",{})
    return 0 if gates and all(gates.values()) and report.get("independent_file_hash_match") and report.get("independent_peer_bytes",0)>=4194304 else 1

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["host","worker"])
    p.add_argument("--profile",choices=["custom-compose","catalog-render"]);p.add_argument("--compose");p.add_argument("--work");p.add_argument("--out")
    p.add_argument("--hash");p.add_argument("--private-hash");p.add_argument("--meta");p.add_argument("--private-meta");p.add_argument("--digest")
    a=p.parse_args()
    if a.mode=="worker":worker(a)
    else:sys.exit(host(a))

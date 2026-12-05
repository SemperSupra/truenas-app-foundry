#!/usr/bin/env python3
"""Native disposable TrueNAS application screening; never use on a physical NAS."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import random
import re
import secrets
import socket
import urllib.error
import urllib.parse
import subprocess
import threading
import time
import qualify_torrent_synthetic as lab

VERSIONS={"qbittorrent":"1.4.25","transmission":"1.3.25","deluge":"1.3.19"}
POOL="rdtepool"
ROOT=Path("/mnt/rdtepool/rdte-synthetic-client-lab")
RPC_METHODS=[]
QBT_PASSWORDS={}
def prepare_qbt(work,model):
    # Apply the proven 5.3.1 R06 new WebUI settings group, instead of
    # relying on migration of legacy image defaults. Guest-only credentials.
    cfg=work/"config"/"qBittorrent"/"qBittorrent.conf"
    original=cfg.read_text()
    original=re.sub(r"(?m)^WebUI\\[^\n]*\n?","",original)
    if re.search(r"(?m)^\[WebUI\]\s*$",original):raise RuntimeError("unexpected upstream configuration group")
    pw=secrets.token_urlsafe(24)
    salt=os.urandom(16)
    enc=base64.b64encode(salt).decode()+":"+base64.b64encode(hashlib.pbkdf2_hmac("sha512",pw.encode(),salt,100000,64)).decode()
    original+=("\n[WebUI]\nEnabled=true\nAddress=*\nPort=8081\nUsername=admin\n"
               'Password_PBKDF2="@ByteArray('+enc+')"\n'
               "\nAuthSubnetWhitelistEnabled=false\nLocalHostAuth=true\nCSRFProtection=true\nHostHeaderValidation=true\nServerDomains="+lab.CLIENT+
               "\nSecureCookie=false\nUseUPnP=false\nClickjackingProtection=true\n")
    cfg.write_text(original);cfg.chmod(0o600);os.chown(cfg,568,568)
    return pw

class NativeQbt(lab.Client):
    def __init__(self,name,cid,app):
        super().__init__(name,cid);self.app=app
    def connect(self):
        # A fresh unauthenticated session must fail every observation.
        anon=lab.Client("qbittorrent",self.cid)
        try:anon.req("/api/v2/app/version")
        except urllib.error.HTTPError as e:
            if e.code not in (401,403):raise
        else:raise RuntimeError("unauthenticated native API unexpectedly accessible")
        body=urllib.parse.urlencode({"username":"admin","password":QBT_PASSWORDS[self.app]}).encode()
        self.req("/api/v2/auth/login",body,{"Content-Type":"application/x-www-form-urlencoded"})
        version=self.req("/api/v2/app/version").decode().strip()
        if not re.match(r"^v?5\.3\.1(?:$|[^0-9])",version):raise RuntimeError("protected version mismatch")
        return version
def rpc(method,*args,job=False,timeout=420):
    # Use the installed vendor client on the disposable guest's local Unix socket.
    # midclt deliberately prints string results without JSON quoting.
    from truenas_api_client import Client
    try:
        with Client(call_timeout=timeout) as c:
            value=c.call(method,*args,job=job,timeout=timeout)
        RPC_METHODS.append({"method":method,"job":job,"result_type":type(value).__name__})
        return value
    except Exception as e:
        RPC_METHODS.append({"method":method,"job":job,"error_type":type(e).__name__})
        raise RuntimeError(f"native {method} rejected: {type(e).__name__}") from None
def query(name):
    rows=rpc("app.query", [["id","=",name]])
    return rows[0] if rows else None
def app_running(name):
    a=query(name)
    return a if a and a["state"]=="RUNNING" else None
def host_path(path,mount=None):
    v={"type":"host_path","host_path_config":{"path":str(path),"acl_enable":False}}
    if mount: v["mount_path"]=mount
    return v
def stock_values(name,fixture,work):
    v=copy.deepcopy(fixture)
    v.pop("ix_volumes",None)
    v["resources"]["limits"]["memory"]=2048
    v["network"]["host_network"]=False
    v["network"]["networks"]=[{"name":lab.LAB,"containers":[{"name":name,"config":{"ipv4_address":lab.CLIENT,"gw_priority":1}}]}]
    for k,item in v["network"].items():
        if isinstance(item,dict) and "bind_mode" in item: item["bind_mode"]=""
    v["storage"]["config"]=host_path(work/"config")
    v["storage"]["additional_storage"]=[]
    if name=="transmission":
        v["transmission"]["additional_config"]=[]
        v["transmission"]["additional_envs"]=[{"name":k,"value":x} for k,x in lab.TENV.items()]
        v["storage"]["downloads_complete"]=host_path(work/"downloads","/downloads")
        v["storage"]["enable_incomplete_dir"]=True
        v["storage"]["mount_incomplete_as_separate_storage"]=False
        v["storage"]["incomplete_dir_path"]="/downloads/incomplete"
        v["storage"].pop("downloads_incomplete",None)
    else:
        v["storage"]["downloads"]=host_path(work/"downloads","/downloads" if name=="qbittorrent" else None)
    return v
def safe_container(name,app):
    a=app_running(app)
    if not a: return None
    d=[x for x in a["active_workloads"]["container_details"] if x.get("service_name")==name and x.get("state")=="running"]
    if len(d)!=1: return None
    x=json.loads(lab.command("docker","inspect",d[0]["id"]).stdout)[0]
    return a,x
def observed(name,app,profile,row):
    a,x=lab.wait(lambda:safe_container(name,app),100)
    if a["custom_app"]!=(profile=="custom"): raise RuntimeError("native app realization kind mismatch")
    if profile=="catalog" and a["version"]!=VERSIONS[name]: raise RuntimeError("native catalog revision drift")
    row["actual_catalog_revision"]=a["version"]
    row["container_image_ref"]=x["Config"]["Image"]
    row["container_image_id"]=x["Image"]
    row["actual_networks"]=sorted(x["NetworkSettings"]["Networks"])
    row["published_ports"]=bool(x["HostConfig"]["PortBindings"])
    row["host_network"]=x["HostConfig"]["NetworkMode"]=="host"
    # The independent guest forwarding guard is already installed. No job is
    # admitted to the synthetic peer until actual network and image readback agree.
    if row["actual_networks"]!=[lab.LAB] or row["published_ports"] or row["host_network"]:
        raise RuntimeError("native network not exclusively contained")
    if x["Image"]!=lab.command("docker","image","inspect","--format","{{.Id}}",lab.IMAGES[name]).stdout.strip():
        raise RuntimeError("native image identity mismatch")
    addr=x["NetworkSettings"]["Networks"][lab.LAB]["IPAddress"]
    if addr!=lab.CLIENT: raise RuntimeError("native static address mismatch")
    row["network_readback_pass"]=True
    c=NativeQbt(name,x["Id"],app) if name=="qbittorrent" else lab.Client(name,x["Id"])
    row["client_version"]=lab.wait(c.connect,75)
    if name=="qbittorrent":row["anonymous_denied_after_observe"]=True
    return c
def transfer(name,profile,app,work,row):
    good,meta=lab.fixture(app+".bin")
    bad,stale=lab.fixture(app+"-unreachable.bin")
    row["fixture"]={"infohash":good.hex(),"sha256":lab.DIGEST,"size":lab.SIZE}
    peer=lab.PeerServer((lab.GW,16881),lab.Peer);peer.good=good;peer.sent=0;peer.lock=threading.Lock()
    tracker=lab.http.server.ThreadingHTTPServer((lab.GW,18080),lab.Tracker);tracker.good=good;tracker.bad=bad;tracker.hits={};tracker.lock=threading.Lock()
    for x in (peer,tracker): threading.Thread(target=x.serve_forever,daemon=True).start()
    try:
        lab.PORTS[name]={"qbittorrent":8081,"transmission":8080 if profile=="catalog" else 9091,"deluge":8112}[name]
        c=observed(name,app,profile,row)
        start=time.monotonic();c.add(meta)
        p=lab.wait(lambda: (v if v and v["progress"]>=0.99999 and v["left"]==0 else None) if (v:=c.status().get(good.hex())) else None,120)
        f=work/"downloads"/(app+".bin")
        lab.wait(lambda:f.is_file() and f.stat().st_size==lab.SIZE,15)
        assert hashlib.sha256(f.read_bytes()).hexdigest()==lab.DIGEST and peer.sent>=lab.SIZE and tracker.hits.get(good,0)>0
        row["verified_transfer"]={"seconds":round(time.monotonic()-start,3),"status":p,"seed_bytes":peer.sent,"tracker_announces":tracker.hits.get(good,0)}
        c.add(stale);lab.wait(lambda:c.status().get(bad.hex()),20);time.sleep(25)
        b=c.status()[bad.hex()]
        row["stale_advertisement_unverified"]=b["progress"]<1 and b["downloaded"]==0 and tracker.hits.get(bad,0)>0
        assert row["stale_advertisement_unverified"]
        row["phase"]="duplicate_admission"
        before=set(c.status())
        assert good.hex() in before and bad.hex() in before
        try:c.add(meta)
        except urllib.error.HTTPError as e:
            row["duplicate_http_status"]=e.code
            # 5.3.1 addAction returns HTTP 409 when no new torrent was
            # accepted. Only the exact existing target/readback permits this
            # as a duplicate no-growth observation, not a generic HTTP failure.
            if name!="qbittorrent" or e.code!=409:raise
            row["duplicate_rpc_rejected"]=True
        except RuntimeError:
            if name!="deluge":raise
            row["duplicate_rpc_rejected"]=True
        time.sleep(2)
        after=c.status()
        assert set(after)==before and after[good.hex()]["left"]==0 and after[good.hex()]["progress"]>=0.99999
        row["duplicate_no_growth"]=True
        row["phase"]="zfs_handoff"
        # Real ZFS filesystem handoff; preserve source and use the exact same
        # owning UID instead of disabling protected hardlinks.
        dest=work/"published";dest.mkdir()
        target=dest/f.name
        st=f.stat()
        os.chown(dest,st.st_uid,st.st_gid)
        lab.command("setpriv",f"--reuid={st.st_uid}",f"--regid={st.st_gid}","--clear-groups","ln",str(f.relative_to(work)),str(target.relative_to(work)),cwd=work)
        inode=target.stat().st_ino
        assert f.stat().st_ino==inode and f.stat().st_dev==target.stat().st_dev
        row["same_fs_link_seed_preserved"]=True
        row["phase"]="native_stop_start"
        rpc("app.stop",app,job=True)
        lab.wait(lambda:query(app) and query(app)["state"]=="STOPPED",60)
        rpc("app.start",app,job=True)
        c=observed(name,app,profile,row);lab.wait(lambda:set(c.status())==before,60)
        row["native_stop_start_preserved"]=True
        row["phase"]="native_redeploy"
        rpc("app.redeploy",app,job=True)
        c=observed(name,app,profile,row);lab.wait(lambda:set(c.status())==before,60)
        assert hashlib.sha256(f.read_bytes()).hexdigest()==lab.DIGEST and target.stat().st_ino==inode
        row["native_redeploy_preserved"]=True
        row["native_upgrade"]="NOT_RUN_NO_PINNED_PRIOR_REVISION"
        row["phase"]="terminal"
    finally:
        for x in (peer,tracker): x.shutdown();x.server_close()
def run():
    report={"schema":"public-native-synthetic-client-screening/v1","target":"TrueNAS-25.10.7","native_app_lifecycle":False,
            "actual_gateway":False,"ipv6_egress_qualified":False,"native_upgrade_qualified":False,"rows":[]}
    phase="preflight"
    try:
        phase="exact_guest_version"
        version=rpc("system.version")
        report["observed_version"]=version
        if version!=report["target"]: raise RuntimeError("unexpected disposable guest version")
        phase="fresh_guest_inventory"
        assert not ROOT.exists()
        docker_cfg=rpc("docker.config")
        assert docker_cfg["pool"] in (None,"",POOL)
        phase="native_apps_pool_activation"
        if docker_cfg["pool"]!=POOL: rpc("docker.update",{"pool":POOL},job=True)
        lab.wait(lambda:rpc("docker.status").get("status")=="RUNNING",180)
        phase="fresh_app_inventory"
        assert not rpc("app.query"),"disposable app inventory not empty"
        # Guest-only synthetic perimeter. Never relax the forwarding policy
        # if validation/application/readback fails. Use valid line-delimited
        # nft grammar and record each independent command result.
        guard="""table inet rdte_synthetic_guard {
    chain forward {
        type filter hook forward priority -300; policy drop;
    }
}
"""
        report["guard_rule_sha256"]=hashlib.sha256(guard.encode()).hexdigest()
        report["guard_steps"]=[]
        def guard_call(label,args,stdin=None):
            p=subprocess.run(args,input=stdin,text=True,capture_output=True,timeout=30)
            step={"stage":label,"exit":p.returncode}
            if p.returncode:
                message=p.stderr.lower()
                categories=[("syntax error","SYNTAX"),("operation not permitted","PERMISSION"),("permission denied","PERMISSION"),("file exists","EXISTS"),("not supported","UNSUPPORTED"),("no such file","NOT_FOUND")]
                step["diagnostic_class"]=next((v for k,v in categories if k in message),"OTHER")
                step["diagnostic_sha256"]=hashlib.sha256(p.stderr.encode()).hexdigest()
            report["guard_steps"].append(step)
            if p.returncode:raise RuntimeError("guest containment "+label+" failed: "+step["diagnostic_class"])
            return p.stdout
        phase="containment_validate"
        guard_call("nft_validate",["nft","-c","-f","-"],guard)
        phase="containment_apply"
        guard_call("nft_apply",["nft","-f","-"],guard)
        phase="containment_readback"
        table=json.loads(guard_call("nft_readback",["nft","-j","list","table","inet","rdte_synthetic_guard"]))
        assert any(x.get("chain",{}).get("policy")=="drop" and x["chain"].get("hook")=="forward" for x in table["nftables"])
        phase="containment_network_create"
        # Explicit IPv4-only creation: daemon default network options can
        # otherwise enable IPv6. Read back the actual flags, never assume.
        guard_call("internal_network",["docker","network","create","--driver","bridge","--internal","--ipv6=false","--subnet","172.30.251.0/24","--gateway",lab.GW,lab.LAB])
        phase="containment_network_readback"
        n=json.loads(guard_call("internal_network_readback",["docker","network","inspect",lab.LAB]))[0]
        report["network_readback"]={"driver":n.get("Driver"),"internal":n.get("Internal"),"enable_ipv4":n.get("EnableIPv4"),"enable_ipv6":n.get("EnableIPv6"),"ipam": [{"subnet":x.get("Subnet"),"gateway":x.get("Gateway")} for x in n.get("IPAM",{}).get("Config",[])]}
        if n.get("Internal") is not True:raise RuntimeError("native internal network flag false or absent")
        if n.get("EnableIPv6") is not False:raise RuntimeError("native IPv6 disabled flag false or absent")
        if n.get("Driver")!="bridge" or not any(x.get("Subnet")=="172.30.251.0/24" and x.get("Gateway")==lab.GW for x in n.get("IPAM",{}).get("Config",[])):raise RuntimeError("native bridge or IPv4 IPAM drift")
        report["guest_guard_verified"]=True
        phase="catalog_sync"
        try:
            rpc("catalog.sync",job=True);report["catalog_sync"]="SUCCESS"
        except RuntimeError:report["catalog_sync"]="FAILED_OR_UNAVAILABLE"
        ROOT.mkdir()
        fixtures=json.loads(Path("/tmp/rdte-native-catalog-values.json").read_text())
        order=[(n,p) for n in VERSIONS for p in ("catalog","custom")]
        random.Random(20261204).shuffle(order)
        phase="native_workloads"
        for name,profile in order:
            app=f"rdte-{name}-{profile}";row={"client":name,"profile":profile,"app":app,"disposition":"NOT_RUN"};report["rows"].append(row)
            start=time.monotonic()
            work=ROOT/app;work.mkdir()
            try:
                assert query(app) is None
                lab.command("docker","pull",lab.IMAGES[name],timeout=300)
                model,downloads=lab.compose_model(name,"custom-compose",None,work)
                if name=="qbittorrent":
                    QBT_PASSWORDS[app]=prepare_qbt(work,model)
                    row["hardened_source_defined_webui_group"]=True
                # Same preseeded, owner-scoped fixture config/downloads in both arms.
                if profile=="catalog":
                    values=stock_values(name,fixtures[name],work)
                    payload={"app_name":app,"catalog_app":name,"train":"community","version":VERSIONS[name],"custom_app":False,"values":values}
                else:
                    payload={"app_name":app,"custom_app":True,"custom_compose_config":model}
                rpc("app.create",payload,job=True)
                row["native_create_accepted"]=True
                transfer(name,profile,app,work,row)
                row["disposition"]="NATIVE_SCREENING_PASS"
            except Exception as e:
                row["disposition"]="NATIVE_SCREENING_FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
                if isinstance(e,RuntimeError):row["safe_error"]=str(e)
                if isinstance(e,urllib.error.HTTPError):row["http_status"]=e.code
            finally:
                # Exclusively owned app in the freshly verified empty disposable guest.
                try:
                    if query(app):
                        rpc("app.delete",app,{"remove_images":False,"remove_ix_volumes":False},job=True)
                    row["owned_app_absent"]=query(app) is None
                except Exception:row["owned_app_absent"]=False
                QBT_PASSWORDS.pop(app,None)
                row["elapsed_seconds"]=round(time.monotonic()-start,3)
                # A non-cleaned app may retain the fixed lab address. Stop rather
                # than risk contaminating the next independent profile.
                if not row["owned_app_absent"]:break
        report["all_rows_executed"]=len(report["rows"])==6
        report["all_rows_pass"]=report["all_rows_executed"] and all(x["disposition"]=="NATIVE_SCREENING_PASS" and x["owned_app_absent"] for x in report["rows"])
        report["native_app_lifecycle"]=report["all_rows_pass"]
    except Exception as e:
        report["blocked_phase"]=phase;report["error_type"]=type(e).__name__
        if isinstance(e,RuntimeError):report["safe_error"]=str(e)
    report["rpc_trace"]=RPC_METHODS
    print(json.dumps(report,indent=2,sort_keys=True))
if __name__=="__main__":run()

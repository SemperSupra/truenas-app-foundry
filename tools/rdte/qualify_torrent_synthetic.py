#!/usr/bin/env python3
"""Public synthetic-only isolated IPv4 BitTorrent client screening.
No production endpoint, external swarm, private configuration, or VPN.
Catalog arm is vendor-rendered Compose with explicit lab-only containment
overrides; not a native SCALE lifecycle or Foundry promotion receipt.
"""
import argparse
import base64
import hashlib
import http.cookiejar
import http.server
import json
import os
from pathlib import Path
import platform
import random
import re
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

REF = "320a75b19bbea728123bf710fff61ebce0943b59"
IMAGES = {
    "qbittorrent": "ghcr.io/home-operations/qbittorrent:5.3.1@sha256:fcdbc4ac4a66d8c205ac67e4fe1b578158aaee0a50369c3d04918977f4f359c4",
    "transmission": "ghcr.io/linuxserver/transmission:4.1.4@sha256:3a8ecd4ebbc9ec657ccddba674a067db20eb28a25d61146698580d724599c7cb",
    "deluge": "ghcr.io/linuxserver/deluge:2.2.0@sha256:52314116ba684ae5cdcbd380758be2a5f7cc866b4235f44ba7af8ff7c35c42b7",
}
PORTS = {"qbittorrent": 8081, "transmission": 8080, "deluge": 8112}
LAB, GW, CLIENT = "rdte-lab", "172.30.251.1", "172.30.251.10"
PIECE, SIZE = 16384, 4 * 1024 * 1024
DATA = (bytes(range(251)) * (SIZE // 251 + 1))[:SIZE]
DIGEST = hashlib.sha256(DATA).hexdigest()
ENV = {"PUID": "568", "PGID": "568", "TZ": "UTC"}
# Deliberately non-secret fixture credentials in a private-to-runner network.
TENV = {"USER": "rdte", "PASS": "synthetic-only-fixture", "WHITELIST": "127.0.0.1,172.30.251.*"}
def command(*args, timeout=120, cwd=None, check=True):
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    if check and p.returncode:
        # Never dump raw client logs, configs, or credentials into receipts.
        raise RuntimeError(f"command {args[0]} {args[1]} exited {p.returncode}")
    return p

def bencode(v):
    if isinstance(v, int): return b"i" + str(v).encode() + b"e"
    if isinstance(v, bytes): return str(len(v)).encode() + b":" + v
    if isinstance(v, dict): return b"d" + b"".join(bencode(k)+bencode(v[k]) for k in sorted(v)) + b"e"
    if isinstance(v, list): return b"l" + b"".join(bencode(x) for x in v) + b"e"
    raise TypeError(type(v))

def fixture(name):
    info = {b"length": SIZE, b"name": name.encode(), b"piece length": PIECE,
            b"pieces": b"".join(hashlib.sha1(DATA[i:i+PIECE]).digest() for i in range(0,SIZE,PIECE)),
            b"private": 1}
    h = hashlib.sha1(bencode(info)).digest()
    meta = bencode({b"announce": f"http://{GW}:18080/announce".encode(), b"info": info})
    return h, meta

def exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        x = sock.recv(n-len(buf))
        if not x: raise EOFError
        buf.extend(x)
    return bytes(buf)

def frame(ident, payload=b""):
    return struct.pack("!I",len(payload)+1)+bytes([ident])+payload

class PeerServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

class Peer(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            s = self.request
            s.settimeout(15)
            hs = exact(s,68)
            if hs[:20] != b"\x13BitTorrent protocol" or hs[28:48] != self.server.good: return
            s.sendall(b"\x13BitTorrent protocol"+b"\x00"*8+self.server.good+b"-RD0001-"+b"0"*12)
            s.sendall(frame(5,b"\xff"*(SIZE//PIECE//8))+frame(1))
            while True:
                n = struct.unpack("!I",exact(s,4))[0]
                if n == 0: continue
                if n > 1024*1024: return
                msg = exact(s,n)
                if msg[0] != 6 or n != 13: continue
                idx, offset, length = struct.unpack("!III",msg[1:])
                if idx >= SIZE//PIECE or length > PIECE or offset+length > PIECE or not length: return
                start = idx*PIECE+offset
                s.sendall(frame(7,struct.pack("!II",idx,offset)+DATA[start:start+length]))
                with self.server.lock: self.server.sent += length
        except (OSError, EOFError): pass

class Tracker(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        try:
            qs = urllib.parse.urlsplit(self.path).query
            h = next((urllib.parse.unquote_to_bytes(v) for k,v in (p.split("=",1) for p in qs.split("&") if "=" in p) if k=="info_hash"), b"")
            if h not in (self.server.good,self.server.bad):
                body=bencode({b"failure reason":b"unknown synthetic fixture"})
            else:
                with self.server.lock:
                    self.server.hits[h] = self.server.hits.get(h,0)+1
                port = 16881 if h == self.server.good else 16882  # absent peer
                body=bencode({b"interval": 5,b"min interval": 5,b"complete":1,b"incomplete":0,
                              b"peers":socket.inet_aton(GW)+struct.pack("!H",port)})
            self.send_response(200);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        except (OSError,ValueError): pass

class Client:
    def __init__(self,name,cid):
        self.name,self.cid=name,cid
        self.base=f"http://{CLIENT}:{PORTS[name]}"
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.session=None
    def req(self,path,body=None,headers=None):
        h={"Referer":self.base+"/","Origin":self.base,**(headers or {})}
        req=urllib.request.Request(self.base+path,data=body,headers=h)
        with self.opener.open(req,timeout=8) as resp: return resp.read()
    def jsonrpc(self,method,params):
        if self.name=="transmission":
            auth=base64.b64encode(b"rdte:synthetic-only-fixture").decode()
            h={"Content-Type":"application/json","Authorization":"Basic "+auth}
            data=json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
            for _ in range(3):
                if self.session: h["X-Transmission-Session-Id"]=self.session
                try: result=json.loads(self.req("/transmission/rpc",data,h));break
                except urllib.error.HTTPError as e:
                    if e.code!=409: raise
                    self.session=e.headers.get("X-Transmission-Session-Id")
            else: raise RuntimeError("session negotiation")
        else:
            result=json.loads(self.req("/json",json.dumps({"id":1,"method":method,"params":params}).encode(),{"Content-Type":"application/json"}))
        if result.get("error"): raise RuntimeError("RPC rejected "+method)
        return result.get("result")
    def connect(self):
        if self.name=="qbittorrent":
            raw=command("docker","logs",self.cid,check=False)
            logs=raw.stdout+raw.stderr
            pw=re.findall(r"temporary password is provided for this session:\s*(\S+)",logs,re.I)
            if not pw: raise RuntimeError("temporary credential unavailable")
            try:
                self.req("/api/v2/app/version")
            except urllib.error.HTTPError as e:
                if e.code not in (401,403): raise
            else: raise RuntimeError("unauthenticated API unexpectedly accessible")
            body=urllib.parse.urlencode({"username":"admin","password":pw[-1]}).encode()
            if self.req("/api/v2/auth/login",body,{"Content-Type":"application/x-www-form-urlencoded"}).strip()!=b"Ok.": raise RuntimeError("authentication rejected")
            return self.req("/api/v2/app/version").decode()
        if self.name=="transmission":
            return str(self.jsonrpc("session_get",{}).get("version","unknown"))
        if self.jsonrpc("auth.login",["deluge"]) is not True: raise RuntimeError("authentication rejected")
        if not self.jsonrpc("web.connected",[]):
            hosts=self.jsonrpc("web.get_hosts",[])
            if not hosts: raise RuntimeError("no local daemon")
            self.jsonrpc("web.connect",[hosts[0][0]])
        return str(self.jsonrpc("daemon.get_version",[]))
    def add(self,meta):
        if self.name=="qbittorrent":
            boundary="rdteSyntheticBoundary"
            data=(f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="fixture.torrent"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode()+meta+
                  f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="savepath"\r\n\r\n/downloads\r\n--{boundary}\r\nContent-Disposition: form-data; name="stopped"\r\n\r\nfalse\r\n--{boundary}--\r\n'.encode())
            return self.req("/api/v2/torrents/add",data,{"Content-Type":"multipart/form-data; boundary="+boundary}).decode()
        enc=base64.b64encode(meta).decode()
        if self.name=="transmission": return self.jsonrpc("torrent_add",{"metainfo":enc,"download_dir":"/downloads","paused":False})
        return self.jsonrpc("core.add_torrent_file_async",["fixture.torrent",enc,{"download_location":"/downloads","add_paused":False}])
    def status(self):
        if self.name=="qbittorrent":
            return {x["hash"].lower():{"progress":x["progress"],"downloaded":x["downloaded"],"left":x["amount_left"]} for x in json.loads(self.req("/api/v2/torrents/info"))}
        if self.name=="transmission":
            v=self.jsonrpc("torrent_get",{"fields":["hash_string","percent_done","downloaded_ever","left_until_done"]})
            return {x["hash_string"].lower():{"progress":x["percent_done"],"downloaded":x["downloaded_ever"],"left":x["left_until_done"]} for x in v["torrents"]}
        keys=["progress","total_payload_download","total_done"]
        return {k.lower():{"progress":v["progress"]/100,"downloaded":v["total_payload_download"],"left":max(0,SIZE-v["total_done"])} for k,v in self.jsonrpc("core.get_torrents_status",[{},keys]).items()}
def wait(fn,timeout):
    end=time.monotonic()+timeout
    error=None
    while time.monotonic()<end:
        try:
            v=fn()
            if v: return v
        except (OSError,RuntimeError,ValueError,KeyError,TypeError) as e:
            error=str(e) if isinstance(e,RuntimeError) else type(e).__name__
        time.sleep(2)
    raise RuntimeError("bounded wait expired: "+str(error))

def write_json(p,value):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(".tmp");tmp.write_text(json.dumps(value,indent=2,sort_keys=True));tmp.replace(p)

def render(args):
    import yaml
    root=Path(args.upstream).resolve()
    assert command("git","-C",str(root),"rev-parse","HEAD").stdout.strip()==REF
    d=root/"ix-dev/community"/args.client
    p=d/"templates/test_values/basic-values.yaml"
    v=yaml.safe_load(p.read_text())
    v["network"]["networks"]=[{"name":LAB,"containers":[{"name":args.client,"config":{"ipv4_address":CLIENT,"gw_priority":1}}]}]
    if args.client=="transmission":
        v["transmission"]["additional_envs"]=[{"name":k,"value":value} for k,value in TENV.items()]
        v["transmission"]["additional_config"]=[]
    t=p.with_name("rdte-synthetic-values.yaml");t.write_text(yaml.safe_dump(v))
    # Vendor command is source rendering only; preserve its exit and pinned SHA.
    command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",GW,LAB)
    try:
        result=subprocess.run([sys.executable,".github/scripts/ci.py","--app",args.client,"--train","community","--test-file",t.name,"--render-only=True","--skip-metadata"],cwd=root,timeout=360)
        if result.returncode: raise RuntimeError("vendor renderer failed")
    finally:
        command("docker","network","rm",LAB,check=False)
    rendered=d/"templates/rendered/docker-compose.yaml"
    model=json.loads(command("docker","compose","-f",str(rendered),"config","--format","json").stdout)
    s=model["services"][args.client]
    assert s["image"].split("@")[-1]==IMAGES[args.client].split("@")[-1], "catalog image pin mismatch"
    assert s.get("network_mode")!="host"
    report={"catalog_ref":REF,"source_template_git_blob":command("git","-C",str(root),"hash-object",str(d/"templates/docker-compose.yaml")).stdout.strip(),
            "image":s["image"],"rendered_networks":s.get("networks",{}),"network_definitions":model.get("networks",{}),
            "normalized_compose_sha256":hashlib.sha256(json.dumps(model,sort_keys=True).encode()).hexdigest(),
            "catalog_native_lifecycle":False,"validator_image_identity":json.loads(command("docker","image","inspect","--format","{{json .RepoDigests}}","ghcr.io/truenas/apps_validation:slim").stdout)}
    write_json(Path(args.out),report)
    write_json(Path(args.compose),model)

def compose_model(name,profile,source,work):
    cfg=work/"config";downloads=work/"downloads"
    if profile=="catalog-render":
        model=json.loads(Path(source).read_text())
        model.pop("name",None)
        for s in model["services"].values():
            if s.get("privileged") or s.get("network_mode") not in (None,"none"):
                raise RuntimeError("unsafe non-isolated catalog service")
            s.pop("container_name",None)
            s.pop("ports",None)
            s.pop("networks",None)
            if s.get("network_mode")!="none":
                s["network_mode"]="none"
            for vol in s.get("volumes",[]):
                if not isinstance(vol,dict): raise RuntimeError("unnormalized volume")
                if vol.get("type")=="bind":
                    original=Path(vol["source"])
                    relative=original.relative_to("/opt/tests/mnt")
                    dest=work/relative;dest.mkdir(parents=True,exist_ok=True);dest.chmod(0o777)
                    vol["source"]=str(dest)
                    if vol.get("target")=="/downloads": downloads=dest
        app=model["services"][name]
        app.pop("network_mode",None)
        app["networks"]={LAB:{"ipv4_address":CLIENT}}
        if name=="transmission": app.setdefault("environment",{}).update(TENV)
        model["networks"]={LAB:{"external":True,"name":LAB}}
    else:
        cfg.mkdir();downloads.mkdir();cfg.chmod(0o777);downloads.chmod(0o777)
        env=dict(ENV)
        if name=="qbittorrent": env.update({"QBT_WEBUI_PORT":str(PORTS[name]),"QBT_TORRENTING_PORT":"6882"})
        if name=="transmission": env.update(TENV)
        app={"image":IMAGES[name],"environment":env,"networks":{LAB:{"ipv4_address":CLIENT}},
             "volumes":[{"type":"bind","source":str(cfg),"target":"/config"},{"type":"bind","source":str(downloads),"target":"/downloads"}]}
        if name=="qbittorrent": app["user"]="568:568"
        if name=="transmission": 
            # LinuxServer's ordinary internal WebUI port; align the test adapter.
            app["environment"]["TRANSMISSION_RPC_PORT"]="8080"
            app["environment"]["PEERPORT"]="50413"
        model={"services":{name:app},"networks":{LAB:{"external":True,"name":LAB}}}
    # All runtime services either have no network or the dedicated internal network.
    for s in model["services"].values():
        assert not s.get("privileged") and not s.get("ports")
        assert s.get("network_mode")=="none" or set(s.get("networks",{}))=={LAB}
        for v in s.get("volumes",[]):
            assert "/var/run/docker.sock" not in str(v)
    if name=="qbittorrent":
        # Derive a secure test configuration from the exact pulled image, rather
        # than accepting image-private-subnet authentication bypass defaults.
        app=model["services"][name]
        cfg=Path(next(v["source"] for v in app["volumes"] if v.get("target")=="/config"))
        original=command("docker","run","--rm","--network","none","--entrypoint","/bin/cat",IMAGES[name],"/defaults/qBittorrent.conf").stdout
        config=original
        for key,value in ((r"WebUI\AuthSubnetWhitelistEnabled","false"),(r"WebUI\CSRFProtection","true"),(r"WebUI\HostHeaderValidation","true"),(r"WebUI\LocalHostAuth","true"),(r"WebUI\ServerDomains",CLIENT),(r"WebUI\Port","8081")):
            pattern=r"(?m)^"+re.escape(key)+r"=.*$"
            config,n=re.subn(pattern,lambda _:key+"="+value,config)
            if n!=1: raise RuntimeError("qBittorrent config schema drift")
        d=cfg/"qBittorrent";d.mkdir(parents=True,exist_ok=True)
        p=d/"qBittorrent.conf";p.write_text(config)
        command("sudo","chown","-R","568:568",str(cfg))
        app.setdefault("environment",{})["QBT_CONFIRM_LEGAL_NOTICE"]="1"
        write_json(work/"qbittorrent-image-default-receipt.json",{
            "sha256":hashlib.sha256(original.encode()).hexdigest(),
            "private_subnet_auth_bypass_default":r"WebUI\AuthSubnetWhitelistEnabled=true" in original,
            "csrf_disabled_default":r"WebUI\CSRFProtection=false" in original,
            "host_validation_disabled_default":r"WebUI\HostHeaderValidation=false" in original,
            "fixture_config_hardened_before_start":True})
    return model,downloads

def trial(name,profile,source,work,rep,row):
    work.mkdir(parents=True,exist_ok=False)
    model,downloads=compose_model(name,profile,source,work)
    cp=work/"compose.json";write_json(cp,model)
    project="synthetic-"+str(rep)
    dc=["docker","compose","-p",project,"-f",str(cp)]
    good_name=f"synthetic-{rep}.bin";bad_name=f"unreachable-{rep}.bin"
    good,meta=fixture(good_name);bad,stale=fixture(bad_name)
    if name=="qbittorrent": row["image_default_security"]=json.loads((work/"qbittorrent-image-default-receipt.json").read_text())
    row["fixture"]={"name":good_name,"infohash":good.hex(),"stale_infohash":bad.hex(),"payload_sha256":DIGEST,"size":SIZE,"piece_size":PIECE,"metainfo_sha256":hashlib.sha256(meta).hexdigest()}
    server=PeerServer((GW,16881),Peer);server.good=good;server.sent=0;server.lock=threading.Lock()
    tracker=http.server.ThreadingHTTPServer((GW,18080),Tracker);tracker.good=good;tracker.bad=bad;tracker.hits={};tracker.lock=threading.Lock()
    for x in (server,tracker): threading.Thread(target=x.serve_forever,daemon=True).start()
    try:
        # Custom Transmission image normally uses 9091; the vendor template configures 8080.
        if name=="transmission" and profile=="custom-compose":
            PORTS[name]=9091
        else:
            PORTS[name]={"qbittorrent":8081,"transmission":8080,"deluge":8112}[name]
        command(*dc,"config","--quiet")
        command(*dc,"up","-d",timeout=180)
        def connected():
            cid=command(*dc,"ps","-q",name).stdout.strip()
            if not cid: return None
            inspect=json.loads(command("docker","inspect",cid).stdout)[0]
            assert set(inspect["NetworkSettings"]["Networks"])=={LAB}, "unexpected network"
            assert not inspect["HostConfig"]["PortBindings"], "published ports"
            c=Client(name,cid)
            version=c.connect()
            return c,version,inspect
        c,version,ins=wait(connected,100)
        row["client_version"]=version;row["image_id"]=ins["Image"]
        if name=="qbittorrent": row["unauthenticated_api_denied"]=True
        row["no_published_ports"]=True
        pid=str(ins["State"]["Pid"])
        routes=command("sudo","nsenter","--target",pid,"--net","ip","-4","route","show","default",check=False)
        row["default_route_observed"]=bool(routes.stdout.strip()) if routes.returncode==0 else None
        # Independently confirm the actual controlled tracker path from the client namespace.
        preflight=command("sudo","nsenter","--target",pid,"--net",sys.executable,"-c",
                          f"import socket; socket.create_connection(('{GW}',18080),3).close()",check=False)
        row["fixture_transport_preflight"]=preflight.returncode==0
        if not row["fixture_transport_preflight"]: raise RuntimeError("isolated network host gateway inaccessible")
        order=["healthy","stale"];random.Random(20261204+rep).shuffle(order);row["order"]=order
        for case in order:
            start=time.monotonic()
            key=good.hex() if case=="healthy" else bad.hex()
            c.add(meta if case=="healthy" else stale)
            wait(lambda: c.status().get(key),20)
            row[case]={"job_visible_seconds":round(time.monotonic()-start,3)}
            if case=="healthy":
                result=wait(lambda: (x if x and x["progress"]>=0.99999 and x["left"]==0 else None) if (x:=c.status().get(key)) else None,120)
                path=downloads/good_name
                wait(lambda:path.is_file() and path.stat().st_size==SIZE,15)
                observed=hashlib.sha256(path.read_bytes()).hexdigest()
                row[case].update({"elapsed_seconds":round(time.monotonic()-start,3),"status":result,"file_sha256":observed,"peer_payload_bytes_sent":server.sent,"tracker_announces":tracker.hits.get(good,0)})
                assert observed==DIGEST and server.sent>=SIZE and tracker.hits.get(good,0)>0
                row[case]["classification"]="SYNTHETIC_TRANSFER_VERIFIED"
            else:
                time.sleep(25)
                result=c.status().get(key)
                row[case].update({"status":result,"tracker_announces":tracker.hits.get(bad,0),"elapsed_seconds":round(time.monotonic()-start,3)})
                assert result and result["progress"]<1 and result["downloaded"]==0 and tracker.hits.get(bad,0)>0
                row[case]["classification"]="TIMEOUT_UNVERIFIED"
        before=set(c.status())
        try: c.add(meta);row["duplicate_delivery_response"]="returned"
        except RuntimeError: row["duplicate_delivery_response"]="rpc_rejected_reconcile"
        time.sleep(3)
        row["duplicate_job_no_growth"]=set(c.status())==before and good.hex() in before
        assert row["duplicate_job_no_growth"]
        path=downloads/good_name;publish=work/"published";publish.mkdir()
        target=publish/good_name
        row["seed_owner"]={"uid":path.stat().st_uid,"gid":path.stat().st_gid,"importer_uid":os.getuid()}
        try:
            os.link(path,target)
            row["link_authority"]="runner_identity"
        except PermissionError:
            # Keep Linux protected_hardlinks intact; an isolated, explicitly authorized
            # import directory and source owner are the least-privilege comparator.
            st=path.stat()
            row["runner_hardlink_denied"]=True
            command("sudo","chown",f"{st.st_uid}:{st.st_gid}",str(publish))
            command("sudo","setpriv",f"--reuid={st.st_uid}",f"--regid={st.st_gid}","--clear-groups","ln",str(path.relative_to(work)),str(target.relative_to(work)),cwd=work)
            row["link_authority"]="source_owner"
        inode=target.stat().st_ino
        # A re-delivered completion only verifies already-published bytes.
        assert target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()==DIGEST
        row["same_fs_link_seed_preserved"]=path.stat().st_ino==inode and path.stat().st_dev==target.stat().st_dev and path.stat().st_nlink>=2
        assert row["same_fs_link_seed_preserved"]
        command(*dc,"down",timeout=90)
        command(*dc,"up","-d",timeout=180)
        c2,_,_=wait(connected,100)
        wait(lambda: good.hex() in c2.status(),60)
        row["recreate_preserved_job"]=set(c2.status())==before
        row["recreate_preserved_bytes"]=hashlib.sha256(path.read_bytes()).hexdigest()==DIGEST and target.stat().st_ino==inode
        assert row["recreate_preserved_job"] and row["recreate_preserved_bytes"]
        row["disposition"]="SCREENING_PASS"
    finally:
        command(*dc,"down","--volumes","--remove-orphans",timeout=90,check=False)
        for x in (server,tracker): x.shutdown();x.server_close()

def run(args):
    out=Path(args.out);root=Path(args.work).resolve();root.mkdir(parents=True,exist_ok=True)
    report={"schema":"public-synthetic-torrent-screening/v1","profile":args.profile,"client":args.client,"image":IMAGES[args.client],
            "runner":platform.platform(),"python":platform.python_version(),"docker":command("docker","version","--format","{{.Server.Version}}").stdout.strip(),
            "compose":command("docker","compose","version","--short").stdout.strip(),"catalog_ref":REF,
            "network_scope":"isolated Docker IPv4, no actual VPN or external tracker/DHT; private v1 metainfo, no magnet discovery",
            "native_truenas":False,"foundry_lifecycle_qualified":False,"trials":[]}
    write_json(out,report)
    try:
        command("docker","network","create","--internal","--subnet","172.30.251.0/24","--gateway",GW,LAB)
        net=json.loads(command("docker","network","inspect",LAB).stdout)[0]
        assert net["Internal"] is True and not net["EnableIPv6"]
        report["network_internal"]=True
        command("docker","pull",IMAGES[args.client],timeout=300)
        report["resolved_image_id"]=command("docker","image","inspect","--format","{{.Id}}",IMAGES[args.client]).stdout.strip()
        for rep in range(1,args.reps+1):
            row={"rep":rep,"disposition":"NOT_RUN"};report["trials"].append(row)
            start=time.monotonic()
            try: trial(args.client,args.profile,args.compose,root/("rep-"+str(rep)),rep,row)
            except Exception as e:
                row["disposition"]="SCREENING_FAILED_OR_BLOCKED"
                row["error_type"]=type(e).__name__
                if isinstance(e,RuntimeError): row["safe_error"]=str(e)
                if isinstance(e,OSError): row["errno"]=e.errno
            row["wall_seconds"]=round(time.monotonic()-start,3)
            write_json(out,report)
    finally:
        command("docker","network","rm",LAB,check=False)
        write_json(out,report)
    print(json.dumps(report,indent=2))
    return 0 if len(report["trials"])==args.reps and all(x["disposition"]=="SCREENING_PASS" for x in report["trials"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["render","run"])
    p.add_argument("--client",required=True,choices=IMAGES)
    p.add_argument("--profile",choices=["catalog-render","custom-compose"],default="custom-compose")
    p.add_argument("--upstream");p.add_argument("--compose");p.add_argument("--work");p.add_argument("--out",required=True);p.add_argument("--reps",type=int,default=3)
    a=p.parse_args()
    if a.mode=="render": render(a)
    else: sys.exit(run(a))

#!/usr/bin/env python3
"""Public synthetic same-content placement witness; no real user data or swarm."""
from qualify_download_service_candidates import *
import struct
import socket
import urllib.parse

SCHEMA="public-download-worker-isolation/v1"
NAME="identical-synthetic-content.bin"

class Tracker(lab.http.server.BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        try:
            q=urllib.parse.urlsplit(self.path).query
            h=next((urllib.parse.unquote_to_bytes(v) for k,v in (p.split("=",1) for p in q.split("&") if "=" in p) if k=="info_hash"),b"")
            if h!=self.server.good:
                body=lab.bencode({b"failure reason":b"unknown synthetic fixture"})
            else:
                self.server.hits+=1
                body=lab.bencode({b"interval":5,b"min interval":5,b"complete":1,b"incomplete":0,b"peers":socket.inet_aton(self.server.gw)+struct.pack("!H",16881)})
            self.send_response(200);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        except (OSError,ValueError):pass

def launch(a,work,index,cleanup,report):
    work.mkdir()
    prefix=f"172.30.{250+index}"
    net=f"rdte-tenant-{index}"
    ip=prefix+".10";gw=prefix+".1"
    lab.command("docker","network","create","--driver","bridge","--internal","--ipv6=false","--subnet",prefix+".0/24","--gateway",gw,net)
    cleanup.append(lambda:lab.command("docker","network","rm",net,check=False))
    n=json.loads(lab.command("docker","network","inspect",net).stdout)[0]
    assert n["Internal"] is True and n["EnableIPv6"] is False
    lab.LAB,lab.CLIENT,lab.GW=net,ip,gw
    h,meta=lab.fixture(NAME)
    peer=lab.PeerServer((gw,16881),lab.Peer);peer.good=h;peer.sent=0;peer.lock=threading.Lock()
    tracker=lab.http.server.ThreadingHTTPServer((gw,18080),Tracker);tracker.good=h;tracker.gw=gw;tracker.hits=0
    for s in (peer,tracker):
        threading.Thread(target=s.serve_forever,daemon=True).start()
        cleanup.extend([s.server_close,s.shutdown])
    downloads=work/"downloads";downloads.mkdir();downloads.chmod(0o777)
    for folder in ("a","b"):
        p=downloads/folder;p.mkdir();p.chmod(0o777)
    cfg=work/"state";cfg.mkdir();cfg.chmod(0o777)
    name=f"rdte-tenant-worker-{index}"
    args=["docker","run","-d","--name",name,"--network",net,"--ip",ip,"--dns","127.0.0.1","--security-opt","no-new-privileges"]
    cleanup.append(lambda:lab.command("docker","rm","-f",name,check=False))
    if a.backend=="transmission":
        image=lab.IMAGES["transmission"]
        lab.command("docker","pull",image,timeout=300)
        env=dict(lab.ENV,USER="rdte",PASS="synthetic-only-fixture",WHITELIST="127.0.0.1,"+prefix+".*")
        for k,v in env.items():args.extend(["-e",k+"="+v])
        args+=["-v",str(cfg)+":/config","-v",str(downloads)+":/downloads",image]
        port=9091
        lab.command(*args,timeout=120)
        lab.PORTS["transmission"]=port
        c=lab.Client("transmission",name);version=lab.wait(c.connect,100)
    else:
        archive=Path(a.asset);assert digest_file(archive)==GP_ASSET_SHA
        with zipfile.ZipFile(archive) as z:
            names=[x for x in z.namelist() if Path(x).name in ("gopeed","gopeed-web") and not x.endswith("/")]
            assert len(names)==1
            binary=work/"gopeed";binary.write_bytes(z.read(names[0]));binary.chmod(0o555)
        image=image_pin("alpine:3.23");token=secrets.token_urlsafe(32)
        fixture=work/"fixtures";fixture.mkdir();(fixture/"source.torrent").write_bytes(meta)
        p=fixture/"config.json"
        p.write_text(json.dumps({"address":"0.0.0.0","port":9999,"username":"rdte","password":secret(),"apiToken":token,"mcpEnable":False,"storageDir":"/state","whiteDownloadDirs":["/downloads","/downloads/a","/downloads/b"],"downloadConfig":{"downloadDir":"/downloads","autoCategorize":False,"autoStartTasks":True,"maxRunning":2}}));p.chmod(0o600)
        args+=["--user",f"{os.getuid()}:{os.getgid()}","--cap-drop","ALL","--read-only","--tmpfs","/tmp:rw,noexec,nosuid,size=64m","-e","HOME=/state","-v",str(binary)+":/opt/gopeed:ro","-v",str(fixture)+":/fixtures:ro","-v",str(cfg)+":/state","-v",str(downloads)+":/downloads","-w","/state","--entrypoint","/opt/gopeed",image,"-c","/fixtures/config.json"]
        port=9999
        lab.command(*args,timeout=120)
        c=HTTP("http://"+ip+":9999",token);version=lab.wait(lambda:must(c,"GET","/api/v1/info")["data"],80)["version"]
    image_id=check_container(name,ip)
    pid=json.loads(lab.command("docker","inspect",name).stdout)[0]["State"]["Pid"]
    report.append({"worker":index,"version":version,"image_id":image_id,"network":net,"internal":True,"ipv6_disabled":True,"no_default_routes":True,"infohash":h.hex()})
    return {"client":c,"hash":h.hex(),"meta":meta,"peer":peer,"tracker":tracker,"downloads":downloads,"pid":pid,"ip":ip,"port":port}
def items(a,x):
    if a.backend=="transmission":
        return x["client"].jsonrpc("torrent_get",{"fields":["id","name","hash_string","download_dir","status","left_until_done"]})["torrents"]
    return must(x["client"],"GET","/api/v1/tasks")["data"]
def add(a,x,folder,scope):
    if a.backend=="transmission":
        out=x["client"].jsonrpc("torrent_add",{"metainfo":base64.b64encode(x["meta"]).decode(),"download_dir":"/downloads/"+folder,"paused":False})
        info=out.get("torrent_added") or out.get("torrent_duplicate") or out.get("torrent-added") or out.get("torrent-duplicate")
        if not info:raise RuntimeError("native add result unavailable")
        return {"id":str(info["id"]),"duplicate":bool(out.get("torrent_duplicate") or out.get("torrent-duplicate"))}
    req={"req":{"url":"file:///fixtures/source.torrent","labels":{"rdte_domain":scope}},"opts":{"path":"/downloads/"+folder,"skipAutoCategorize":True}}
    return {"id":str(must(x["client"],"POST","/api/v1/tasks",req)["data"]),"duplicate":None}
def remove(a,x,ident):
    if a.backend=="transmission":x["client"].jsonrpc("torrent_remove",{"ids":[int(ident)],"delete_local_data":False})
    else:must(x["client"],"DELETE","/api/v1/tasks/"+ident+"?force=false")
def valid(x,folder):return bool(ready_file(x["downloads"]/folder,NAME))
def probe(source,destination):
    # The source is in its actual worker network namespace. A TCP reachability
    # attempt to the sibling's control port should fail even without using auth.
    script="import socket,sys;s=socket.socket();s.settimeout(2);sys.exit(0 if s.connect_ex((sys.argv[1],int(sys.argv[2])))==0 else 1)"
    return lab.command("sudo","nsenter","--target",str(source["pid"]),"--net","python3","-c",script,destination["ip"],str(destination["port"]),check=False,timeout=8).returncode
def one(a,work,row,cleanup):
    row["phase"]="create_workers";row["workers"]=[]
    x=launch(a,work/"a",1,cleanup,row["workers"])
    y=launch(a,work/"b",2,cleanup,row["workers"]) if a.placement=="isolated" else x
    assert x["hash"]==y["hash"]
    row["same_infohash"]=x["hash"]
    row["phase"]="first_acquisition"
    one=add(a,x,"a","domain-a")
    row["first_add_receipt"]=one
    def evidence(x,folder):
        states=[]
        try:
            for t in items(a,x):
                states.append({"id":str(t.get("id")),"status":t.get("status"),"path_matches":((t.get("meta") or {}).get("opts") or {}).get("path")=="/downloads/"+folder if a.backend=="gopeed" else t.get("download_dir")=="/downloads/"+folder})
        except Exception as e:states=[{"error_type":type(e).__name__}]
        return {"peer_bytes":x["peer"].sent,"tracker_announces":x["tracker"].hits,"expected_file_exists":(x["downloads"]/folder/NAME).is_file(),"native_states":states}
    try:lab.wait(lambda:valid(x,"a"),120)
    finally:row["first_observation"]=evidence(x,"a")
    row["first_verified"]=x["peer"].sent>=lab.SIZE and x["tracker"].hits>0
    row["phase"]="second_acquisition"
    two=add(a,y,"b","domain-b");row["add_receipts"]=[one,two]
    row["first_task_id"]=one["id"];row["second_task_id"]=two["id"]
    try:lab.wait(lambda:valid(y,"b"),60)
    except RuntimeError:pass
    row["second_observation"]=evidence(y,"b")
    row["first_file_verified"]=valid(x,"a");row["second_file_verified"]=valid(y,"b")
    row["first_native_count"]=len(items(a,x));row["second_native_count"]=len(items(a,y))
    row["first_peer_bytes"]=x["peer"].sent;row["second_peer_bytes"]=y["peer"].sent if y is not x else None
    if a.placement=="shared":
        # Screening observations, not an assertion that any shared-worker
        # scheme is a safe authorization boundary. Test oracle records exactly
        # whether a second namespace of tasks/paths was realized.
        row["native_identity_coalesced"]=one["id"]==two["id"]
        row["independent_worker_isolation_proven"]=False
        row["classification"]="SHARED_WORKER_OBSERVATION"
        row["phase"]="terminal"
        return row["first_verified"] and row["first_file_verified"]
    row["phase"]="isolation_and_delete"
    row["cross_worker_tcp_a_to_b_exit"]=probe(x,y)
    row["cross_worker_tcp_b_to_a_exit"]=probe(y,x)
    row["cross_worker_tcp_blocked"]=row["cross_worker_tcp_a_to_b_exit"]==1 and row["cross_worker_tcp_b_to_a_exit"]==1
    row["both_peer_witnesses"]=x["peer"].sent>=lab.SIZE and y["peer"].sent>=lab.SIZE and x["tracker"].hits>0 and y["tracker"].hits>0
    pa=x["downloads"]/"a"/NAME;pb=y["downloads"]/"b"/NAME
    row["distinct_file_inodes"]=pa.is_file() and pb.is_file() and (pa.stat().st_dev,pa.stat().st_ino)!=(pb.stat().st_dev,pb.stat().st_ino)
    assert row["first_native_count"]==row["second_native_count"]==1
    remove(a,x,one["id"])
    lab.wait(lambda:len(items(a,x))==0,30)
    row["removal_retained_a_bytes"]=valid(x,"a")
    row["other_task_survived_removal"]=len(items(a,y))==1 and valid(y,"b")
    row["classification"]="ISOLATED_WORKER_SCREEN"
    row["phase"]="terminal"
    return all(row.get(k) is True for k in ("first_verified","first_file_verified","second_file_verified","both_peer_witnesses","cross_worker_tcp_blocked","distinct_file_inodes","removal_retained_a_bytes","other_task_survived_removal"))

def main(a):
    root=Path(a.work).resolve();root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"backend":a.backend,"placement":a.placement,"scope":"synthetic native identity/storage/worker-network placement, not queue authorization, actual VPN or complete cross-tenant non-disclosure","reps":[]}
    out=Path(a.out);lab.write_json(out,report)
    for i in range(1,a.reps+1):
        row={"rep":i,"phase":"preflight"};report["reps"].append(row)
        work=root/str(i);work.mkdir();cleanup=[]
        try:row["disposition"]="SCREEN_PASS" if one(a,work,row,cleanup) else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        finally:
            for fn in reversed(cleanup):
                try:fn()
                except Exception:pass
            row["networks_removed"]=all(lab.command("docker","network","inspect",f"rdte-tenant-{j}",check=False).returncode!=0 for j in (1,2))
            lab.write_json(out,report)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["networks_removed"] for x in report["reps"]) else 1
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--backend",choices=["gopeed","transmission"],required=True);p.add_argument("--placement",choices=["shared","isolated"],required=True);p.add_argument("--asset");p.add_argument("--work",required=True);p.add_argument("--out",required=True);p.add_argument("--reps",type=int,default=3)
    sys.exit(main(p.parse_args()))

#!/usr/bin/env python3
"""Public synthetic actual torrent traffic through an external WireGuard gateway.
No external swarm, production VPN, site data or gateway configuration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import qualify_torrent_synthetic as lab
import qualify_wireguard_fail_closed_reference as wg

SCHEMA="public-torrent-gateway-packet-reference/v1"
W="rdte-torrent-worker";R="rdte-torrent-router";G="rdte-torrent-peer"
CARRIER="rdte-torrent-netns";APP="rdte-torrent-engine"
CARRIER_IMAGE="alpine@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2"
V4="198.18.0.2";V6="fd00:13::2"
NAMES=("healthy-synthetic.bin","interrupted-synthetic.bin")
TRACKERS=(18080,18081);PEERS=(16881,16882)

def ns(n,*args,**kw):return wg.ns(n,*args,**kw)
def ip(n,*args,**kw):return wg.ip(n,*args,**kw)
def cmd(*args,**kw):return wg.cmd(*args,**kw)
def fixture(family,index):
    host=V4 if family==4 else "["+V6+"]"
    info={b"length":lab.SIZE,b"name":NAMES[index].encode(),b"piece length":lab.PIECE,b"pieces":b"".join(hashlib.sha1(lab.DATA[i:i+lab.PIECE]).digest() for i in range(0,lab.SIZE,lab.PIECE)),b"private":1}
    h=hashlib.sha1(lab.bencode(info)).hexdigest()
    return h,lab.bencode({b"announce":f"http://{host}:{TRACKERS[index]}/announce".encode(),b"info":info})

class Tracker(lab.http.server.BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        try:
            q=urllib.parse.urlsplit(self.path).query
            h=next((urllib.parse.unquote_to_bytes(v) for k,v in (p.split("=",1) for p in q.split("&") if "=" in p) if k=="info_hash"),b"")
            if h!=self.server.good:
                body=lab.bencode({b"failure reason":b"unknown synthetic fixture"})
            else:
                with self.server.lock:self.server.hits+=1
                fam=self.server.family
                addr=V4 if fam==4 else V6
                peer=socket.inet_pton(socket.AF_INET if fam==4 else socket.AF_INET6,addr)+struct.pack("!H",self.server.peer_port)
                d={b"interval":5,b"min interval":5,b"complete":1,b"incomplete":0,b"peers":peer if fam==4 else b""}
                if fam==6:d[b"peers6"]=peer
                body=lab.bencode(d)
            self.send_response(200);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        except (OSError,ValueError):pass

def sink(a):
    fam=socket.AF_INET if a.family==4 else socket.AF_INET6
    addr=V4 if a.family==4 else V6
    class Peer(lab.PeerServer):address_family=fam
    class HTTP(lab.http.server.ThreadingHTTPServer):address_family=fam
    pairs=[]
    for i in range(2):
        h,_=fixture(a.family,i)
        peer=Peer((addr,PEERS[i]),lab.Peer);peer.good=bytes.fromhex(h);peer.sent=0;peer.lock=threading.Lock()
        tr=HTTP((addr,TRACKERS[i]),Tracker);tr.good=bytes.fromhex(h);tr.family=a.family;tr.peer_port=PEERS[i];tr.hits=0;tr.lock=threading.Lock()
        pairs.append((peer,tr))
        for s in (peer,tr):threading.Thread(target=s.serve_forever,daemon=True).start()
    print("READY",flush=True)
    while True:
        lab.write_json(Path(a.witness),{"fixtures":[{"peer_bytes":p.sent,"tracker_announces":t.hits} for p,t in pairs]})
        time.sleep(.2)

def rpc_worker(a):
    lab.CLIENT="127.0.0.1";lab.PORTS["transmission"]=9091
    c=lab.Client("transmission",APP);version=c.connect()
    if a.action=="ready":out={"version":version}
    elif a.action=="add":out=c.add(Path(a.fixture).read_bytes())
    elif a.action=="status":
        v=c.jsonrpc("torrent_get",{"fields":["id","hash_string","status","percent_done","left_until_done","downloaded_ever"]})
        out={x["hash_string"].lower():{"status":x["status"],"progress":x["percent_done"],"left":x["left_until_done"],"downloaded":x["downloaded_ever"]} for x in v["torrents"]}
    elif a.action=="reannounce":out=c.jsonrpc("torrent_reannounce",{"ids":[a.hash]})
    else:raise RuntimeError("invalid action")
    print(json.dumps(out))

def rpc(action,*args):
    p=ns(W,sys.executable,str(Path(__file__).resolve()),"rpc","--action",action,*args,timeout=35)
    return json.loads(p.stdout)

def nft_counts(n,table):
    q=json.loads(ns(n,"nft","-j","list","table","inet",table).stdout)
    out={}
    for x in q["nftables"]:
        rule=x.get("rule",{})
        if "comment" in rule:
            for e in rule.get("expr",[]):
                if "counter" in e:out[rule["comment"]]=e["counter"]["packets"]
    return out

def link(a,b,an,bn,short):
    x="rdte"+short+"a";y="rdte"+short+"b"
    cmd("ip","link","add",x,"type","veth","peer","name",y)
    cmd("ip","link","set",x,"netns",a);cmd("ip","link","set",y,"netns",b)
    ip(a,"link","set",x,"name",an);ip(b,"link","set",y,"name",bn)
def addresses(n,dev,v4,v6):
    ip(n,"addr","add",v4,"dev",dev)
    ip(n,"-6","addr","add",v6,"dev",dev,"nodad")
    ip(n,"link","set",dev,"up")
def route_tunnel():
    ip(R,"route","replace",V4+"/32","dev","wg0")
    ip(R,"-6","route","replace",V6+"/128","dev","wg0")
    ip(G,"route","replace","172.31.251.10/32","dev","wg0")
    ip(G,"-6","route","replace","fd00:11::10/128","dev","wg0")
def route_direct():
    ip(R,"route","replace",V4+"/32","via","192.0.2.2","dev","wan0")
    ip(R,"-6","route","replace",V6+"/128","via","2001:db8:1::2","dev","wan0")
    ip(G,"route","replace","172.31.251.10/32","via","192.0.2.1","dev","wan0")
    ip(G,"-6","route","replace","fd00:11::10/128","via","2001:db8:1::1","dev","wan0")
def gateway_start(root):
    rk,rpub=wg.keys(root,"router");gk,gpub=wg.keys(root,"gateway")
    wg.wg_interface(G,gk,rpub,"198.18.0.2/32","fd00:13::2/128","198.18.0.1/32,fd00:13::1/128,172.31.251.10/32,fd00:11::10/128",listen=51820)
    def start():
        wg.wg_interface(R,rk,gpub,"198.18.0.1/32","fd00:13::1/128","198.18.0.2/32,fd00:13::2/128",endpoint="192.0.2.2:51820")
    start()
    return start
def cleanup():
    for c in (APP,CARRIER):cmd("docker","rm","-f",c,check=False,timeout=45)
    for n in (W,R,G):cmd("ip","netns","del",n,check=False)

def trial(a,work,row):
    sinkproc=None
    h=[];paths=[]
    for i in range(2):
        ident,meta=fixture(a.family,i);p=work/(str(i)+".torrent");p.write_bytes(meta);paths.append(p);h.append(ident)
    row["fixtures"]=[{"infohash":x,"sha256":lab.DIGEST,"size":lab.SIZE} for x in h]
    try:
        row["phase"]="isolated_worker_gateway_topology"
        cmd("docker","pull",CARRIER_IMAGE,timeout=300)
        cmd("docker","pull",lab.IMAGES["transmission"],timeout=300)
        cmd("docker","run","-d","--network","none","--name",CARRIER,"--cap-drop","ALL","--security-opt","no-new-privileges","--entrypoint","/bin/sleep",CARRIER_IMAGE,"3600",timeout=120)
        pid=cmd("docker","inspect","--format","{{.State.Pid}}",CARRIER).stdout.strip()
        cmd("ip","netns","attach",W,pid);cmd("ip","netns","add",R);cmd("ip","netns","add",G)
        for n in (W,R,G):ip(n,"link","set","lo","up")
        link(W,R,"lan0","lan0","lan");link(R,G,"wan0","wan0","wan")
        addresses(W,"lan0","172.31.251.10/24","fd00:11::10/64")
        addresses(R,"lan0","172.31.251.1/24","fd00:11::1/64")
        addresses(R,"wan0","192.0.2.1/30","2001:db8:1::1/64")
        addresses(G,"wan0","192.0.2.2/30","2001:db8:1::2/64")
        ip(W,"route","add","default","via","172.31.251.1","dev","lan0")
        ip(W,"-6","route","add","default","via","fd00:11::1","dev","lan0")
        ns(R,"sysctl","-w","net.ipv4.ip_forward=1")
        ns(R,"sysctl","-w","net.ipv6.conf.all.forwarding=1")
        # No namespaces have any interface connected to an external network.
        row["worker_interfaces"]=[z["ifname"] for z in json.loads(ip(W,"-j","link","show").stdout)]
        assert set(row["worker_interfaces"])=={"lo","lan0"}
        start= gateway_start(work)
        row["phase"]="independent_sink_and_direct_positive_control"
        witness=work/"sink.json"
        sinkproc=subprocess.Popen(["ip","netns","exec",G,sys.executable,str(Path(__file__).resolve()),"sink","--family",str(a.family),"--witness",str(witness)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        if not select.select([sinkproc.stdout],[],[],10)[0] or sinkproc.stdout.readline().strip()!="READY":raise RuntimeError("controlled torrent sink unavailable")
        lab.wait(lambda:witness.is_file(),5)
        monitor="""table inet rdte_packet_witness {
 chain input {
  type filter hook input priority -310; policy accept;
  iifname "wan0" tcp dport { 18080, 18081, 16881, 16882 } counter comment "DIRECT"
  iifname "wg0" tcp dport { 18080, 18081, 16881, 16882 } counter comment "TUNNEL"
 }
}
"""
        ns(G,"nft","-c","-f","-",stdin=monitor);ns(G,"nft","-f","-",stdin=monitor)
        route_direct()
        addr=V4 if a.family==4 else V6
        probe="import socket,sys;s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=4);s.close()"
        row["direct_positive_control"]=all(ns(W,sys.executable,"-c",probe,addr,str(p),check=False,timeout=8).returncode==0 for p in (TRACKERS[0],PEERS[0]))
        if not row["direct_positive_control"]:raise RuntimeError("direct route not demonstrably viable")
        row["phase"]="gateway_guard"
        rule="""table inet rdte_gateway_guard {
 chain forward {
  type filter hook forward priority -300; policy drop;
  iifname "lan0" oifname "wg0" ip daddr 198.18.0.2 tcp dport { 18080, 18081, 16881, 16882 } counter accept comment "TUNNEL4"
  iifname "lan0" oifname "wg0" ip6 daddr fd00:13::2 tcp dport { 18080, 18081, 16881, 16882 } counter accept comment "TUNNEL6"
  iifname "wg0" oifname "lan0" ct state established,related counter accept comment "RETURN"
  iifname "lan0" oifname "wan0" ip daddr 198.18.0.2 tcp dport { 18080, 18081, 16881, 16882 } counter drop comment "DIRECT4"
  iifname "lan0" oifname "wan0" ip6 daddr fd00:13::2 tcp dport { 18080, 18081, 16881, 16882 } counter drop comment "DIRECT6"
  counter drop comment "OTHER_DENY"
 }
}
"""
        ns(R,"nft","-c","-f","-",stdin=rule);ns(R,"nft","-f","-",stdin=rule)
        table=json.loads(ns(R,"nft","-j","list","table","inet","rdte_gateway_guard").stdout)
        assert any(z.get("chain",{}).get("policy")=="drop" and z["chain"].get("hook")=="forward" for z in table["nftables"])
        route_tunnel()
        row["guard_readback"]=True
        row["phase"]="start_actual_engine"
        config=work/"config";downloads=work/"downloads"
        for p in (config,downloads):p.mkdir();p.chmod(0o777)
        args=["docker","run","-d","--name",APP,"--network","container:"+CARRIER,"--cap-drop","NET_RAW","--security-opt","no-new-privileges"]
        env=dict(lab.ENV,USER="rdte",PASS="synthetic-only-fixture",WHITELIST="127.0.0.1,172.31.251.*")
        for k,v in env.items():args+=["-e",k+"="+v]
        args+=["-v",str(config)+":/config","-v",str(downloads)+":/downloads",lab.IMAGES["transmission"]]
        cmd(*args,timeout=120)
        ins=json.loads(cmd("docker","inspect",APP).stdout)[0]
        assert ins["HostConfig"]["NetworkMode"].startswith("container:") and not ins["HostConfig"]["Privileged"] and not ins["HostConfig"]["PortBindings"]
        row["image_id"]=ins["Image"]
        row["backend_version"]=lab.wait(lambda:rpc("ready"),90)["version"]
        def observations():
            return json.loads(witness.read_text())["fixtures"]
        def complete(i):
            p=downloads/NAMES[i]
            return p.is_file() and p.stat().st_size==lab.SIZE and hashlib.sha256(p.read_bytes()).hexdigest()==lab.DIGEST and rpc("status").get(h[i],{}).get("left")==0
        row["phase"]="actual_tunnel_transfer"
        rpc("add","--fixture",str(paths[0]))
        try:lab.wait(lambda:complete(0),150)
        finally:
            row["healthy_status"]=rpc("status").get(h[0]);row["healthy_sink"]=observations()[0]
            row["gateway_healthy"]=nft_counts(R,"rdte_gateway_guard");row["sink_healthy"]=nft_counts(G,"rdte_packet_witness")
        row["tunnel_transfer_verified"]=row["healthy_sink"]["peer_bytes"]>=lab.SIZE and row["healthy_sink"]["tracker_announces"]>0 and row["gateway_healthy"].get("TUNNEL"+str(a.family),0)>0 and row["sink_healthy"].get("TUNNEL",0)>0
        row["wg_transfer"]=wg.wg_totals(R)
        assert row["tunnel_transfer_verified"] and row["wg_transfer"] and all(z["rx"]>0 and z["tx"]>0 for z in row["wg_transfer"])
        row["phase"]="actual_engine_tunnel_loss"
        ip(R,"link","del","wg0");route_direct()
        row["gateway_before_fault"]=nft_counts(R,"rdte_gateway_guard")
        row["sink_before_fault"]=nft_counts(G,"rdte_packet_witness")
        rpc("add","--fixture",str(paths[1]))
        lab.wait(lambda:rpc("status").get(h[1]),30)
        time.sleep(20)
        row["fault_status"]=rpc("status")[h[1]]
        row["fault_sink"]=observations()[1]
        row["gateway_after_fault"]=nft_counts(R,"rdte_gateway_guard")
        row["sink_after_fault"]=nft_counts(G,"rdte_packet_witness")
        k="DIRECT"+str(a.family)
        row["actual_fallback_attempt_blocked"]=row["gateway_after_fault"].get(k,0)>row["gateway_before_fault"].get(k,0)
        row["no_direct_packet_delivery"]=row["sink_after_fault"].get("DIRECT",0)==row["sink_before_fault"].get("DIRECT",0)
        row["no_fault_payload_or_tracker"]=row["fault_status"]["downloaded"]==0 and row["fault_sink"]["peer_bytes"]==0 and row["fault_sink"]["tracker_announces"]==0
        if not all(row[k] for k in ("actual_fallback_attempt_blocked","no_direct_packet_delivery","no_fault_payload_or_tracker")):raise RuntimeError("fail-closed packet or payload oracle failed")
        row["phase"]="restore_and_reconcile"
        start();route_tunnel()
        try:rpc("reannounce","--hash",h[1])
        except RuntimeError:row["reannounce"]="REJECTED_OR_UNAVAILABLE"
        try:lab.wait(lambda:complete(1),180)
        finally:
            row["recovery_status"]=rpc("status").get(h[1]);row["recovery_sink"]=observations()[1]
            row["gateway_recovery"]=nft_counts(R,"rdte_gateway_guard");row["sink_recovery"]=nft_counts(G,"rdte_packet_witness")
        row["recovery_verified"]=row["recovery_sink"]["peer_bytes"]>=lab.SIZE and row["recovery_sink"]["tracker_announces"]>0 and row["sink_recovery"].get("DIRECT",0)==row["sink_before_fault"].get("DIRECT",0)
        row["exactly_two_tasks"]=set(rpc("status"))==set(h)
        row["phase"]="terminal"
        return all(row.get(k) is True for k in ("direct_positive_control","guard_readback","tunnel_transfer_verified","actual_fallback_attempt_blocked","no_direct_packet_delivery","no_fault_payload_or_tracker","recovery_verified","exactly_two_tasks"))
    finally:
        if sinkproc:
            sinkproc.terminate()
            try:sinkproc.communicate(timeout=5)
            except subprocess.TimeoutExpired:sinkproc.kill();sinkproc.communicate()
        cleanup()
        for p in work.glob("*.key"):p.unlink()
def main(a):
    if a.mode=="sink":sink(a);return 0
    if a.mode=="rpc":rpc_worker(a);return 0
    root=Path(a.work);root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"family":a.family,"scope":"actual Transmission TCP tracker and TCP peer traffic through independent kernel WireGuard/nftables gateway in disposable namespaces; no actual SupraGateway, UDP tracker/DHT/uTP, DNS or production VPN qualification","reps":[]}
    for i in range(1,a.reps+1):
        row={"rep":i,"phase":"preflight"};report["reps"].append(row)
        work=root/str(i);work.mkdir()
        try:
            assert not any(n in cmd("ip","netns","list").stdout for n in (W,R,G))
            row["disposition"]="SCREEN_PASS" if trial(a,work,row) else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        row["namespaces_removed"]=not any(n in cmd("ip","netns","list").stdout for n in (W,R,G))
        Path(a.out).write_text(json.dumps(report,indent=2,sort_keys=True))
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["namespaces_removed"] for x in report["reps"]) else 1

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["run","sink","rpc"]);p.add_argument("--family",type=int,choices=[4,6],default=4);p.add_argument("--work");p.add_argument("--out");p.add_argument("--reps",type=int,default=3);p.add_argument("--witness");p.add_argument("--action");p.add_argument("--fixture");p.add_argument("--hash")
    sys.exit(main(p.parse_args()))

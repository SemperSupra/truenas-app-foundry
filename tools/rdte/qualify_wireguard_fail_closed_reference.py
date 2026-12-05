#!/usr/bin/env python3
"""Disposable namespace-only WireGuard enforcement experiment. No external traffic."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

SCHEMA="public-wireguard-fail-closed-reference/v1"
W="rdte-wg-worker";G="rdte-wg-gateway"
V4="198.18.0.2";V6="fd00:13::2";PORT=19001
def cmd(*args,stdin=None,check=True,timeout=20):
    p=subprocess.run(args,input=stdin,text=True,capture_output=True,timeout=timeout)
    if check and p.returncode:raise RuntimeError("bounded command failed: "+args[0]+" "+args[1]+" exit="+str(p.returncode))
    return p
def ns(n,*args,**kw):return cmd("ip","netns","exec",n,*args,**kw)
def ip(n,*args,**kw):return cmd("ip","-n",n,*args,**kw)
def keys(root,which):
    private=cmd("wg","genkey").stdout.strip()
    public=cmd("wg","pubkey",stdin=private+"\n").stdout.strip()
    p=root/(which+".key");p.write_text(private+"\n");p.chmod(0o600)
    return p,public
def wg_interface(n,key,peer,addr4,addr6,allowed,endpoint=None,listen=None):
    ip(n,"link","add","wg0","type","wireguard")
    args=["wg","set","wg0","private-key",str(key)]
    if listen:args+=["listen-port",str(listen)]
    args+=["peer",peer,"allowed-ips",allowed]
    if endpoint:args+=["endpoint",endpoint,"persistent-keepalive","5"]
    ns(n,*args)
    ip(n,"addr","add",addr4,"dev","wg0")
    ip(n,"-6","addr","add",addr6,"dev","wg0","nodad")
    ip(n,"link","set","wg0","up")
def route_tunnel():
    ip(W,"route","replace",V4+"/32","dev","wg0")
    ip(W,"-6","route","replace",V6+"/128","dev","wg0")
def route_direct():
    ip(W,"route","replace",V4+"/32","via","192.0.2.2","dev","wan0")
    ip(W,"-6","route","replace",V6+"/128","via","2001:db8:1::2","dev","wan0")
def sink(path):
    lock=threading.Lock()
    sockets=[]
    def record(data,proto,fam):
        msg=data.decode("ascii",errors="ignore")
        # Only emitted synthetic markers are allowed in public receipt.
        if len(msg)>80 or not msg.startswith("RDTE-"):return
        with lock:
            with open(path,"a") as f:f.write(json.dumps({"marker":msg,"family":fam,"protocol":proto})+"\n")
    def serve(s,proto,fam):
        while True:
            if proto=="tcp":
                c,_=s.accept()
                with c:
                    c.settimeout(2)
                    try:
                        b=c.recv(256);record(b,proto,fam);c.sendall(b)
                    except OSError:pass
            else:
                b,a=s.recvfrom(256);record(b,proto,fam);s.sendto(b,a)
    for fam,addr in ((socket.AF_INET,V4),(socket.AF_INET6,V6)):
        for typ,proto in ((socket.SOCK_STREAM,"tcp"),(socket.SOCK_DGRAM,"udp")):
            s=socket.socket(fam,typ)
            if fam==socket.AF_INET6:s.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1)
            s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind((addr,PORT))
            if proto=="tcp":s.listen(16)
            sockets.append(s);threading.Thread(target=serve,args=(s,proto,4 if fam==socket.AF_INET else 6),daemon=True).start()
    print("READY",flush=True)
    threading.Event().wait()
def client(fam,proto,marker):
    family=socket.AF_INET if fam=="4" else socket.AF_INET6
    s=socket.socket(family,socket.SOCK_STREAM if proto=="tcp" else socket.SOCK_DGRAM);s.settimeout(2)
    try:
        s.connect((V4 if fam=="4" else V6,PORT));data=marker.encode();s.sendall(data)
        return 0 if s.recv(256)==data else 1
    except OSError:return 1
    finally:s.close()
def probes(phase):
    def one(case):
        fam,proto=case;marker=f"RDTE-{phase}-{fam}-{proto}"
        p=ns(W,sys.executable,str(Path(__file__).resolve()),"client","--family",str(fam),"--protocol",proto,"--marker",marker,check=False,timeout=8)
        return {"family":fam,"protocol":proto,"success":p.returncode==0,"exit":p.returncode,"marker":marker}
    cases=[(4,"tcp"),(4,"udp"),(6,"tcp"),(6,"udp")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:return list(pool.map(one,cases))
def counters():
    obj=json.loads(ns(W,"nft","-j","list","table","inet","rdte_guard").stdout)
    counters={}
    for x in obj["nftables"]:
        rule=x.get("rule",{})
        if "comment" not in rule:continue
        for e in rule.get("expr",[]):
            if "counter" in e:counters[rule["comment"]]=e["counter"]["packets"]
    return counters
def wg_totals(n):
    rows=ns(n,"wg","show","wg0","transfer").stdout.splitlines()
    return [{"rx":int(s.split()[1]),"tx":int(s.split()[2])} for s in rows]
def teardown():
    for n in (W,G):cmd("ip","netns","del",n,check=False)
def trial(root,row):
    sinkproc=None
    row["phase"]="namespaces"
    try:
        cmd("ip","netns","add",W);cmd("ip","netns","add",G)
        cmd("ip","link","add","rdte-vw","type","veth","peer","name","rdte-vg")
        cmd("ip","link","set","rdte-vw","netns",W);cmd("ip","link","set","rdte-vg","netns",G)
        for n,old,v4,v6 in ((W,"rdte-vw","192.0.2.1/30","2001:db8:1::1/64"),(G,"rdte-vg","192.0.2.2/30","2001:db8:1::2/64")):
            ip(n,"link","set","lo","up");ip(n,"link","set",old,"name","wan0")
            ip(n,"addr","add",v4,"dev","wan0");ip(n,"-6","addr","add",v6,"dev","wan0","nodad");ip(n,"link","set","wan0","up")
        row["phase"]="real_wireguard"
        wk,wp=keys(root,"worker");gk,gp=keys(root,"gateway")
        wg_interface(G,gk,wp,"198.18.0.2/32","fd00:13::2/128","198.18.0.1/32,fd00:13::1/128",listen=51820)
        wg_interface(W,wk,gp,"198.18.0.1/32","fd00:13::1/128","198.18.0.2/32,fd00:13::2/128",endpoint="192.0.2.2:51820")
        ip(G,"route","replace","198.18.0.1/32","dev","wg0")
        ip(G,"-6","route","replace","fd00:13::1/128","dev","wg0")
        path=root/"sink.jsonl"
        sinkproc=subprocess.Popen(["ip","netns","exec",G,sys.executable,str(Path(__file__).resolve()),"sink","--log",str(path)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        # Bounded readiness via subprocess pipe select.
        import select
        if not select.select([sinkproc.stdout],[],[],10)[0] or sinkproc.stdout.readline().strip()!="READY":raise RuntimeError("controlled sink unavailable")
        row["phase"]="direct_positive_control"
        route_direct()
        row["direct_positive"]=probes("direct-control")
        if not all(x["success"] for x in row["direct_positive"]):raise RuntimeError("fallback positive control failed")
        row["phase"]="guard_and_tunnel"
        route_tunnel()
        rule="""table inet rdte_guard {
  chain output {
    type filter hook output priority -300; policy drop;
    oifname "lo" accept
    oifname "wg0" counter accept comment "TUNNEL"
    oifname "wan0" ip daddr 192.0.2.2 udp dport 51820 counter accept comment "OUTER"
    ip6 nexthdr ipv6-icmp icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert } accept
    counter drop comment "DENY"
  }
}
"""
        ns(W,"nft","-c","-f","-",stdin=rule)
        ns(W,"nft","-f","-",stdin=rule)
        tab=json.loads(ns(W,"nft","-j","list","table","inet","rdte_guard").stdout)
        assert any(z.get("chain",{}).get("policy")=="drop" and z["chain"].get("hook")=="output" for z in tab["nftables"])
        row["guard_readback"]=True
        # The gateway peer must stay reachable, but traffic payload only
        # travels on wg0. Require actual request/response and transport counts.
        row["tunnel_positive"]=probes("tunnel")
        row["wg_transfer"]=wg_totals(W);row["guard_before_fault"]=counters()
        if not all(x["success"] for x in row["tunnel_positive"]):raise RuntimeError("tunnel positive control failed")
        row["phase"]="tunnel_loss_fallback"
        ip(W,"link","del","wg0");route_direct()
        row["fallback_negative"]=probes("fault")
        row["guard_after_fault"]=counters()
        row["phase"]="restore_tunnel"
        wg_interface(W,wk,gp,"198.18.0.1/32","fd00:13::1/128","198.18.0.2/32,fd00:13::2/128",endpoint="192.0.2.2:51820")
        route_tunnel()
        row["recovery_positive"]=probes("recovered")
        row["guard_after_recovery"]=counters()
        observed=[json.loads(line) for line in path.read_text().splitlines()]
        row["sink_markers"]=sorted(set(x["marker"] for x in observed))
        row["no_fallback_sink_delivery"]=not any(x.startswith("RDTE-fault-") for x in row["sink_markers"])
        row["all_expected_positive_sink_delivery"]=all(x["marker"] in row["sink_markers"] for key in ("direct_positive","tunnel_positive","recovery_positive") for x in row[key])
        row["fallback_blocked"]=all(not x["success"] and x["exit"]==1 for x in row["fallback_negative"])
        row["drop_counter_increased"]=row["guard_after_fault"].get("DENY",0)>row["guard_before_fault"].get("DENY",0)
        row["actual_encrypted_tunnel_bytes"]=bool(row["wg_transfer"] and all(z["rx"]>0 and z["tx"]>0 for z in row["wg_transfer"]))
        row["phase"]="terminal"
        return all(row.get(k) is True for k in ("guard_readback","no_fallback_sink_delivery","all_expected_positive_sink_delivery","fallback_blocked","drop_counter_increased","actual_encrypted_tunnel_bytes")) and all(z["success"] for z in row["recovery_positive"])
    finally:
        if sinkproc:
            sinkproc.terminate()
            try:sinkproc.communicate(timeout=5)
            except subprocess.TimeoutExpired:sinkproc.kill();sinkproc.communicate()
        teardown()
        for p in root.glob("*.key"):p.unlink()
def main(a):
    if a.mode=="sink":sink(a.log);return 0
    if a.mode=="client":return client(a.family,a.protocol,a.marker)
    root=Path(a.work);root.mkdir(parents=True,exist_ok=False)
    report={"schema":SCHEMA,"scope":"real WireGuard/nftables isolated namespaces, synthetic TCP/UDP IPv4/IPv6 payload, not actual SupraGateway or torrent client on VPN","reps":[]}
    for i in range(1,a.reps+1):
        row={"rep":i,"phase":"preflight"};report["reps"].append(row)
        work=root/str(i);work.mkdir()
        try:
            assert all(x not in cmd("ip","netns","list").stdout for x in (W,G))
            row["disposition"]="SCREEN_PASS" if trial(work,row) else "SCREEN_NEGATIVE_OR_PARTIAL"
        except Exception as e:
            row["disposition"]="FAILED_OR_BLOCKED";row["error_type"]=type(e).__name__
            if isinstance(e,RuntimeError):row["safe_error"]=str(e)
        row["namespaces_removed"]=all(x not in cmd("ip","netns","list").stdout for x in (W,G))
        Path(a.out).write_text(json.dumps(report,indent=2,sort_keys=True))
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if all(x["disposition"]=="SCREEN_PASS" and x["namespaces_removed"] for x in report["reps"]) else 1
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["run","sink","client"]);p.add_argument("--work");p.add_argument("--out");p.add_argument("--reps",type=int,default=3);p.add_argument("--log");p.add_argument("--family",choices=["4","6"]);p.add_argument("--protocol",choices=["tcp","udp"]);p.add_argument("--marker")
    sys.exit(main(p.parse_args()))

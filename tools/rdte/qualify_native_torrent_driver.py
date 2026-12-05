#!/usr/bin/env python3
"""Run the native screening inside an exact fresh disposable guest via ephemeral SSH key."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import yaml
from truenas_middleware_ddp_probe import WebSocket,ddp_call,wait_for

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--port",type=int,required=True);p.add_argument("--tls",action="store_true");p.add_argument("--password-file",required=True)
    p.add_argument("--out",required=True);p.add_argument("--ssh-port",type=int,required=True);p.add_argument("--upstream",required=True)
    a=p.parse_args()
    base=Path(__file__).resolve().parent
    out=Path(a.out);out.parent.mkdir(parents=True,exist_ok=True)
    result={"schema":"public-native-synthetic-driver/v1","native_workload_executed":False}
    phase="guest_identity"
    ws=None
    try:
        password=Path(a.password_file).read_text().strip()
        ws=WebSocket("127.0.0.1",a.port,timeout=15,tls=a.tls)
        ws.send_json({"msg":"connect","version":"1","support":["1"]})
        assert wait_for(ws,lambda m:m.get("msg") in ("connected","failed"))["msg"]=="connected"
        seq=0
        def call(method,params):
            nonlocal seq
            seq+=1
            return ddp_call(ws,str(seq),method,params)
        assert call("auth.login_ex",[{"mechanism":"PASSWORD_PLAIN","username":"truenas_admin","password":password}])["response_type"]=="SUCCESS"
        assert call("system.version",[])=="TrueNAS-25.10.7"
        assert call("pool.query",[[["name","=","rdtepool"]],{"get":True}])["name"]=="rdtepool"
        phase="ephemeral_ssh_key"
        key=out.parent/"ephemeral-native-lab-key"
        subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True,capture_output=True)
        pub=Path(str(key)+".pub").read_text().strip()
        u=call("user.query",[[["username","=","truenas_admin"]],{"get":True}])
        choices=call("user.shell_choices",[])
        shell=next((x for x in ("/usr/bin/bash","/bin/bash","/usr/bin/sh","/bin/sh") if x in choices),None)
        if not shell: raise RuntimeError("no authorized guest shell choice")
        update={"sshpubkey":pub,"shell":shell,"ssh_password_enabled":False,
                "sudo_commands_nopasswd":["/usr/bin/python3 /tmp/rdte_native_guest.py"]}
        if u.get("home") in (None,"","/var/empty","/nonexistent"):
            update["home"]="/mnt/rdtepool/rdte-ssh-home";update["home_create"]=True
        call("user.update",[u["id"],update])
        call("ssh.update",[{"passwordauth":False,"password_login_groups":[]}])
        call("service.start",["ssh"])
        ssh=["ssh","-i",str(key),"-p",str(a.ssh_port),"-o","BatchMode=yes","-o","ConnectTimeout=5","-o","StrictHostKeyChecking=accept-new","-o",f"UserKnownHostsFile={key}.known_hosts","truenas_admin@127.0.0.1"]
        for _ in range(20):
            c=subprocess.run(ssh+["true"],capture_output=True,timeout=10)
            if c.returncode==0:break
            time.sleep(2)
        else:raise RuntimeError("ephemeral guest SSH login did not become available")
        phase="fixture_upload"
        upstream=Path(a.upstream)
        assert subprocess.check_output(["git","-C",str(upstream),"rev-parse","HEAD"],text=True).strip()=="320a75b19bbea728123bf710fff61ebce0943b59"
        fixtures={n:yaml.safe_load((upstream/"ix-dev/community"/n/"templates/test_values/basic-values.yaml").read_text()) for n in ("qbittorrent","transmission","deluge")}
        for local,remote in [(base/"qualify_torrent_synthetic.py","/tmp/qualify_torrent_synthetic.py"),(base/"qualify_native_torrent_guest.py","/tmp/rdte_native_guest.py")]:
            x=subprocess.run(ssh+[f"umask 077; cat > {remote}"],input=local.read_bytes(),capture_output=True,timeout=30)
            if x.returncode:raise RuntimeError("public fixture script transfer failed")
        x=subprocess.run(ssh+["umask 077; cat > /tmp/rdte-native-catalog-values.json"],input=json.dumps(fixtures).encode(),capture_output=True,timeout=30)
        if x.returncode:raise RuntimeError("public fixture values transfer failed")
        phase="guest_native_matrix"
        x=subprocess.run(ssh+["sudo -n /usr/bin/python3 /tmp/rdte_native_guest.py"],capture_output=True,text=True,timeout=4800)
        if x.returncode:raise RuntimeError("guest native probe exited "+str(x.returncode))
        r=json.loads(x.stdout)
        if r.get("schema")!="public-native-synthetic-client-screening/v1":raise RuntimeError("invalid guest receipt")
        result["native_workload_executed"]=bool(r.get("rows"));result["guest_receipt"]=r
    except Exception as e:
        result["blocked_phase"]=phase;result["error_type"]=type(e).__name__
        if isinstance(e,RuntimeError):result["safe_error"]=str(e)
    finally:
        if ws:ws.close()
        # The underlying disposable VM cleanup trap destroys guest state and
        # the private key is never included in the upload path.
        for suffix in ("",".pub",".known_hosts"):
            f=out.parent/("ephemeral-native-lab-key"+suffix)
            if f.exists():f.unlink()
        out.write_text(json.dumps(result,indent=2,sort_keys=True))
    print(json.dumps(result,indent=2,sort_keys=True))
if __name__=="__main__":main()

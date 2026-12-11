#!/usr/bin/env python3
"""Measure the exact archived GARM appliance on disposable public hosted Docker.

This is NOT native TrueNAS, an admission budget, production TLS proof, or a
runner-registration test. No host ports, external network inside containers,
site data, or registry publication. All configuration is disposable.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent/"vendor/truenas-kvm/scripts"))
import garm_f0f5_strict_observation as obs
import truenas_middleware_garm_f0_f5_strict_probe as probe

LIMIT = 4 * 2**30
SEED_LIMIT = 512 * 2**20
REPS = 3
C_GROUP = Path("/sys/fs/cgroup")


class Refused(RuntimeError):
    pass


def run(argv, *, timeout=30, check=True):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise Refused("HOST_COMMAND_UNVERIFIED") from None
    if check and p.returncode:
        raise Refused("HOST_COMMAND_REFUSED")
    return p


def docker(*args, timeout=30, check=True):
    return run(["docker", *args], timeout=timeout, check=check)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_control(archive, root):
    if sha(archive.read_bytes()) != obs.EXPORT_ZIP_SHA256:
        raise Refused("CONTROL_ARCHIVE_DRIFT")
    with zipfile.ZipFile(archive) as z:
        if len(z.namelist()) != 3 or set(z.namelist()) != set(obs.CONTROL_FILES) or z.testzip() is not None:
            raise Refused("CONTROL_INVENTORY_DRIFT")
        for name in obs.CONTROL_FILES:
            (root/name).write_bytes(z.read(name))
    _, compose=probe.load_control(root,obs.FOUNDRY_REF,obs.TARGET,obs.SYSTEM_VERSION,
                                  obs.MIDDLEWARE,obs.PROFILE,obs.PROFILE_BLOB)
    return compose


def exact_config(compose):
    services=compose["services"]
    for service, memory, cpus in (("garm",LIMIT,2),("garm-config-seed",SEED_LIMIT,1)):
        row=services[service]
        limits=row["deploy"]["resources"]["limits"]
        if (row["image"]!=obs.IMAGE or row["user"]!="0:0" or row["group_add"]!=["568"]
                or row["cap_drop"]!=["ALL"] or row["security_opt"]!=["no-new-privileges=true"]
                or str(limits["memory"])!=str(memory) or limits["cpus"]!=cpus):
            raise Refused("EXACT_CONTAINER_PROFILE_DRIFT")
    seed=services["garm-config-seed"]
    if seed.get("entrypoint")!=["/bin/sh"] or seed.get("network_mode")!="none":
        raise Refused("SEED_PROFILE_DRIFT")
    if type(seed.get("command")) is not list or len(seed["command"])!=2 or seed["command"][0]!="-ec":
        raise Refused("SEED_COMMAND_DRIFT")
    return seed["command"]


def create(name, state, limits, mounts, command=(), entrypoint=None):
    argv=["create","--name",name,"--pull","never","--platform","linux/amd64",
          "--network","none","--user","0:0","--group-add","568",
          "--cap-drop","ALL","--security-opt","no-new-privileges=true",
          "--memory",str(limits[0]),"--cpus",str(limits[1]),
          "--mount",f"type=bind,src={state},dst=/etc/garm"]
    for path,destination in mounts:
        argv+=["--mount",f"type=bind,src={path},dst={destination},readonly"]
    if entrypoint:
        argv+=["--entrypoint",entrypoint]
    result=docker(*argv,obs.IMAGE,*command).stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{64}",result):
        raise Refused("CONTAINER_ID_UNVERIFIED")
    return result


def inspect(container):
    r=json.loads(docker("inspect",container).stdout)
    if type(r) is not list or len(r)!=1 or r[0]["Id"]!=container:
        raise Refused("CONTAINER_ID_UNVERIFIED")
    return r[0]


def profile(container, memory, cpus, image_id):
    r=inspect(container)
    h=r["HostConfig"]
    if (r["Config"]["Image"]!=obs.IMAGE or r["Image"]!=image_id
            or h["Memory"]!=memory or h["NanoCpus"]!=cpus*10**9
            or h["Privileged"] is not False or h["NetworkMode"]!="none"
            or h.get("PortBindings") not in ({},None)
            or set(h.get("CapDrop") or [])!={"ALL"}):
        raise Refused("EFFECTIVE_PROFILE_DRIFT")
    return r


def cgroup_for(pid):
    if type(pid) is not int or pid<=0:
        raise Refused("CONTAINER_PROCESS_UNVERIFIED")
    lines=[line[3:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines() if line.startswith("0::")]
    if len(lines)!=1:
        raise Refused("CGROUP_V2_UNVERIFIED")
    root=C_GROUP.resolve()
    target=(root/lines[0].lstrip("/")).resolve()
    if target==root or root not in target.parents or not target.is_dir():
        raise Refused("CGROUP_V2_UNVERIFIED")
    return target


def number(path):
    v=path.read_text().strip()
    if not v.isdecimal():
        raise Refused("CGROUP_METRIC_UNVERIFIED")
    return int(v)


def measure(container,image_id):
    r=profile(container,LIMIT,2,image_id)
    if r["State"]["Running"] is not True:
        raise Refused("CONTROLLER_NOT_RUNNING")
    pid=r["State"]["Pid"]
    group=cgroup_for(pid)
    if number(group/"memory.max")!=LIMIT:
        raise Refused("CGROUP_MEMORY_LIMIT_DRIFT")
    parts=(group/"cpu.max").read_text().split()
    if len(parts)!=2 or not all(v.isdecimal() for v in parts) or int(parts[0])!=2*int(parts[1]):
        raise Refused("CGROUP_CPU_LIMIT_DRIFT")
    usage={}
    for line in (group/"cpu.stat").read_text().splitlines():
        p=line.split()
        if len(p)==2 and p[1].isdecimal():
            usage[p[0]]=int(p[1])
    current=number(group/"memory.current")
    peak=number(group/"memory.peak") if (group/"memory.peak").is_file() else None
    if current<=0 or (peak is not None and peak<current) or "usage_usec" not in usage:
        raise Refused("CGROUP_METRIC_UNVERIFIED")
    after=inspect(container)
    if after["State"]["Running"] is not True or after["State"]["Pid"]!=pid:
        raise Refused("CONTAINER_PROCESS_CHANGED")
    return {"current_bytes":current,"lifetime_peak_bytes":peak,"cpu_usage_usec":usage["usage_usec"],
            "observed_ns":time.monotonic_ns()}


def clean(ids):
    ok=True
    for cid in reversed(ids):
        if docker("rm","-f",cid,check=False).returncode:
            ok=False
        if docker("inspect",cid,check=False).returncode==0:
            ok=False
    return ok


def trial(root,compose,image_id,index):
    command=exact_config(compose)
    runtime,_=probe.build_ephemeral_runtime_compose(compose)
    configs=runtime["configs"]
    config=root/"config.toml";cert=root/"tls.crt";key=root/"tls.key"
    for path,source in ((config,probe.BOOTSTRAP_CONFIG),(cert,probe.TLS_CERT_CONFIG),(key,probe.TLS_KEY_CONFIG)):
        path.write_text(configs[source]["content"],encoding="utf-8");path.chmod(0o400)
    state=root/"state";state.mkdir()
    prefix="foundry-garm-resource-"+uuid.uuid4().hex[:16]
    ids=[]
    result={"trial":index,"classification":"HOSTED_DOCKER_UNVERIFIED"}
    started=time.monotonic()
    try:
        seed=create(prefix+"-seed",state,(SEED_LIMIT,1),[(config,"/seed/config.toml")],command,"/bin/sh")
        ids.append(seed)
        profile(seed,SEED_LIMIT,1,image_id)
        t=time.monotonic()
        docker("start",seed)
        # Exact short-lived seed; do not pretend its transient peak was observed.
        exit_code=docker("wait",seed,timeout=45).stdout.strip()
        seed_seconds=round(time.monotonic()-t,3)
        if exit_code!="0" or not (state/"config.toml").is_file() or sha((state/"config.toml").read_bytes())!=sha(config.read_bytes()):
            raise Refused("SEED_UNVERIFIED")
        controller=create(prefix+"-controller",state,(LIMIT,2),[(cert,"/garm-tls.crt"),(key,"/garm-tls.key")])
        ids.append(controller)
        profile(controller,LIMIT,2,image_id)
        t=time.monotonic();docker("start",controller)
        ready=None
        while time.monotonic()-t<45:
            if docker("exec",controller,"wget","--quiet","--no-check-certificate","-O","/dev/null",
                      "https://127.0.0.1:8080/ui/",timeout=5,check=False).returncode==0:
                ready=round(time.monotonic()-t,3);break
            time.sleep(1)
        if ready is None:
            raise Refused("CONTROLLER_READINESS_UNVERIFIED")
        samples=[]
        for i in range(6):
            samples.append(measure(controller,image_id))
            if i<5:time.sleep(1)
        if any(b["cpu_usage_usec"]<a["cpu_usage_usec"] or b["observed_ns"]<=a["observed_ns"]
               for a,b in zip(samples,samples[1:])):
            raise Refused("SAMPLE_CHRONOLOGY_UNVERIFIED")
        peaks=[s["lifetime_peak_bytes"] for s in samples]
        result.update({"classification":"HOSTED_DOCKER_MEASURED_NOT_ADMITTED",
            "seed_elapsed_seconds":seed_seconds,"seed_memory_peak_bytes":None,
            "controller_readiness_seconds":ready,"sample_count":len(samples),
            "controller_current_max_bytes":max(s["current_bytes"] for s in samples),
            "controller_cgroup_lifetime_peak_bytes":max(peaks) if all(p is not None for p in peaks) else None,
            "controller_cpu_usage_delta_usec":samples[-1]["cpu_usage_usec"]-samples[0]["cpu_usage_usec"],
            "controller_sample_interval_seconds":round((samples[-1]["observed_ns"]-samples[0]["observed_ns"])/1e9,3),
            "effective_memory_limit_bytes":LIMIT,"effective_cpu_limit":2,
            "controller_readiness_liveness_only":True})
    except Exception:
        result["classification"]="HOSTED_DOCKER_UNVERIFIED"
    finally:
        try:
            result["owned_containers_removed"]=clean(ids) and len(ids)>0
        except Exception:
            result["owned_containers_removed"]=False
        if not result["owned_containers_removed"]:
            result["classification"]="HOSTED_DOCKER_UNVERIFIED"
        result["elapsed_seconds"]=round(time.monotonic()-started,3)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    a=p.parse_args()
    # Restrict execution to the public hosted experiment; no local/site fallback.
    if (os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or os.environ.get("RUNNER_OS")!="Linux" or os.environ.get("RUNNER_ARCH")!="X64"
            or os.environ.get("GITHUB_REPOSITORY")!="SemperSupra/truenas-app-foundry"):
        raise Refused("HOSTED_EXPERIMENT_REQUIRED")
    receipt={"classification":"HOSTED_DOCKER_UNVERIFIED","appliance":obs.IMAGE,
             "control_zip_sha256":obs.EXPORT_ZIP_SHA256,"trials":[],
             "native_guest_executed":False,"resource_admission_inferred":False,
             "release_authority":False,"production_tls_identity_verified":False,
             "seed_memory_peak_measured":False}
    try:
        with tempfile.TemporaryDirectory(prefix="garm-hosted-resource-") as td:
            root=Path(td);control=root/"control";control.mkdir()
            compose=read_control(a.archive,control)
            docker("pull",obs.IMAGE,timeout=180)
            data=json.loads(docker("image","inspect",obs.IMAGE).stdout)
            if len(data)!=1 or obs.IMAGE not in data[0]["RepoDigests"] or data[0]["Architecture"]!="amd64":
                raise Refused("IMAGE_IDENTITY_UNVERIFIED")
            image_id=data[0]["Id"]
            if not re.fullmatch(r"sha256:[a-f0-9]{64}",image_id):
                raise Refused("IMAGE_IDENTITY_UNVERIFIED")
            receipt["image_config_id"]=image_id
            receipt["image_uncompressed_bytes"]=data[0]["Size"]
            for i in range(REPS):
                trial_root=root/str(i);trial_root.mkdir()
                r=trial(trial_root,compose,image_id,i+1);receipt["trials"].append(r)
                if r["classification"]!="HOSTED_DOCKER_MEASURED_NOT_ADMITTED":break
            if len(receipt["trials"])==REPS and all(r["classification"]=="HOSTED_DOCKER_MEASURED_NOT_ADMITTED" for r in receipt["trials"]):
                receipt["classification"]="HOSTED_DOCKER_MEASURED_NOT_ADMITTED"
    except Exception:
        pass
    a.out.write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n")
    print(receipt["classification"],len(receipt["trials"]),"trials")
    return 0 if receipt["classification"]=="HOSTED_DOCKER_MEASURED_NOT_ADMITTED" else 2


if __name__=="__main__":
    sys.exit(main())

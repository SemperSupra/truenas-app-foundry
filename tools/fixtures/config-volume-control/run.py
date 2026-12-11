#!/usr/bin/env python3
"""Public hosted Docker fixture only; no TrueNAS API, credentials, or native launch."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
HELPER = "ixsystems/container-utils@sha256:46eba20714c1cc6784f60e245c32c33a2d9f616e47d804694a9854248c89a992"
UID = 65532
MARKER = b"public-volume-fixture\n"
# Directory ownership is an independent prerequisite for populated volumes.
# The pinned helper deliberately skips nonempty paths even when ownership is wrong.
# Empty initialization is tested separately; it must not imply file provisioning.
CASES = (
    ("owned_read_only", UID, UID, 0o400, True, False, "PASS"),
    ("populated_wrong_directory", 0, UID, 0o400, True, False, "DIRECTORY_METADATA"),
    ("foreign_file_owner", UID, 0, 0o400, True, False, "FILE_METADATA"),
    ("wrong_file_mode", UID, UID, 0o440, True, False, "FILE_METADATA"),
    ("writable_mount", UID, UID, 0o400, False, False, "MOUNT_WRITABLE"),
    ("empty_directory", 0, None, 0o400, True, False, "FILE_METADATA"),
    ("failed_preparation", UID, UID, 0o400, True, True, "NOT_STARTED"),
)
ACTION = {
    "read_only": False, "mount_path": "/mnt/permission/config",
    "is_temporary": False, "identifier": "config", "recursive": False,
    "mode": "check", "uid": UID, "gid": UID, "chmod": "0700",
}

def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)

def run(*args, check=True, timeout=90, env=None):
    r = subprocess.run(args, text=True, capture_output=True, timeout=timeout, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"{args[0]} failed ({r.returncode}): {(r.stderr or r.stdout)[-1000:]}")
    return r

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")

def inspect(cid):
    rows = json.loads(run("docker","inspect",cid).stdout)
    require(len(rows) == 1 and rows[0]["Id"] == cid, "inspect identity mismatch")
    return rows[0]

def cap_names(values):
    # Docker Engine may return capability names with the explicit CAP_ prefix.
    # This is representation normalization, never a broader allowed set.
    if not isinstance(values, list):
        return None
    names = [v.removeprefix("CAP_") for v in values if isinstance(v,str)]
    if len(names) != len(values) or len(set(names)) != len(names):
        return None
    return set(names)

def mount(path, dest, ro):
    return {"type":"bind","source":str(path),"target":dest,"read_only":ro,
            "bind":{"create_host_path":False,"propagation":"rprivate"}}

def expected_stat(path, expected):
    value = run("sudo","-n","stat","-c","%u:%g:%a",str(path)).stdout.strip()
    require(value == expected, "owned fixture stat mismatch")

def case(work, image, item):
    name, directory_uid, file_uid, mode, readonly, fail_helper, expected = item
    root = work / name
    root.mkdir(mode=0o700)
    config = root / "config"
    config.mkdir(mode=0o755)
    marker = config / "marker.txt"
    if file_uid is not None:
        marker.write_bytes(MARKER)
        marker.chmod(mode)
        run("sudo","-n","chown",f"{file_uid}:{UID}",str(marker))
    directory_mode = "700" if directory_uid == UID else "755"
    run("sudo","-n","chown",f"{directory_uid}:{directory_uid}",str(config))
    run("sudo","-n","chmod",directory_mode,str(config))
    actions = root / "actions.json"
    write_json(actions,[ACTION])
    actions.chmod(0o644)
    project = "cfgvol-" + uuid.uuid4().hex[:16]
    compose = root / "compose.json"
    security = {"privileged":False,"network_mode":"none","cap_drop":["ALL"],
                "security_opt":["no-new-privileges:true"],"restart":"no"}
    spec = {"services":{
        "prepare":{**security,"image":HELPER,"user":"0:0","group_add":["568"],
                   "cap_add":["CHOWN","FOWNER","DAC_OVERRIDE"],"cpus":2.0,"mem_limit":"1024m",
                   "entrypoint":["python3","-c","raise SystemExit(17)"] if fail_helper else ["python3","/script/permissions.py"],
                   "volumes":[mount(config,"/mnt/permission/config",False),mount(actions,"/script/actions.json",True)]},
        "probe":{**security,"image":image,"user":f"{UID}:{UID}","group_add":["568"],
                 "read_only":True,"cpus":0.5,"mem_limit":"128m",
                 "depends_on":{"prepare":{"condition":"service_completed_successfully"}},
                 "volumes":[mount(config,"/config",readonly)]}
    }}
    write_json(compose,spec)
    cmd = ["docker","compose","-p",project,"-f",str(compose)]
    cleanup = False
    observed = None
    try:
        run(*cmd,"config","--quiet")
        up = run(*cmd,"up","-d",check=False,timeout=120)
        prep_id = run(*cmd,"ps","-a","-q","prepare").stdout.strip()
        require(bool(re.fullmatch(r"[a-f0-9]{64}",prep_id)), "missing exact helper identity")
        run("docker","wait",prep_id,timeout=90)
        prep = inspect(prep_id)
        logs = run("docker","logs",prep_id,check=False)
        print(json.dumps({"case":name,"helper_exit":prep["State"]["ExitCode"],
                          "helper_log":(logs.stdout+logs.stderr)[-3000:],
                          "helper_entrypoint":prep["Config"]["Entrypoint"],
                          "helper_mounts":[{"target":m["Destination"],"rw":m["RW"]} for m in prep["Mounts"]]},sort_keys=True),flush=True)
        probe_id = run(*cmd,"ps","-a","-q","probe").stdout.strip()
        if fail_helper:
            require(up.returncode != 0 and prep["State"]["ExitCode"] == 17, "controlled preparation failure not witnessed")
            if probe_id:
                require(bool(re.fullmatch(r"[a-f0-9]{64}",probe_id)), "invalid probe identity")
                pr = inspect(probe_id)
                require(pr["State"]["Status"] == "created" and pr["State"]["StartedAt"].startswith("0001-"), "probe started after failed preparation")
            observed = "NOT_STARTED"
        else:
            require(up.returncode == 0 and prep["State"]["ExitCode"] == 0, "preparation failed")
            require(bool(re.fullmatch(r"[a-f0-9]{64}",probe_id)), "missing exact probe identity")
            run("docker","wait",probe_id,timeout=90)
            pr = inspect(probe_id)
            ph = prep["HostConfig"]
            print(json.dumps({"case":name,"helper_observed":{k:ph.get(k) for k in ("Privileged","NetworkMode","CapDrop","CapAdd")}},sort_keys=True),flush=True)
            require(ph["Privileged"] is False and ph["NetworkMode"] == "none"
                    and cap_names(ph["CapDrop"]) == {"ALL"} and cap_names(ph["CapAdd"]) == {"CHOWN","FOWNER","DAC_OVERRIDE"}, "helper scope")
            require(prep["State"]["FinishedAt"] <= pr["State"]["StartedAt"], "preparation order")
            hc = pr["HostConfig"]
            require(hc["Privileged"] is False and hc["NetworkMode"] == "none" and hc["ReadonlyRootfs"] is True, "probe isolation")
            print(json.dumps({"case":name,"probe_observed":{k:hc.get(k) for k in ("Privileged","NetworkMode","CapDrop","CapAdd","GroupAdd","ReadonlyRootfs","SecurityOpt")}},sort_keys=True),flush=True)
            require(cap_names(hc["CapDrop"]) == {"ALL"} and not hc.get("CapAdd") and hc.get("GroupAdd") == ["568"], "probe groups/caps")
            require(pr["Config"]["User"] == f"{UID}:{UID}" and "no-new-privileges:true" in hc["SecurityOpt"], "probe identity/security")
            mounts = pr["Mounts"]
            require(len(mounts) == 1 and mounts[0]["Destination"] == "/config" and mounts[0]["Source"] == str(config)
                    and mounts[0]["RW"] is (not readonly), "independent mount observation")
            report = json.loads(run("docker","logs",probe_id).stdout)
            observed = report["status"]
            print(json.dumps({"case":name,"probe_result":report,"exit_code":pr["State"]["ExitCode"],
                              "directory_stat":run("sudo","-n","stat","-c","%u:%g:%a",str(config)).stdout.strip(),
                              "file_stat":run("sudo","-n","stat","-c","%u:%g:%a",str(marker)).stdout.strip() if file_uid is not None else "ABSENT"},sort_keys=True),flush=True)
            require(report["uid"] == UID and report["gid"] == UID and 568 in report["groups"]
                    and set(report["groups"]) <= {568,UID}, "observed execution identity")
            require(pr["State"]["ExitCode"] == (0 if expected == "PASS" else 2), "probe exit disposition")
            if file_uid is None:
                expected_stat(config,f"{UID}:{UID}:700")
                require(run("sudo","-n","test","!","-e",str(marker),check=False).returncode == 0,"empty fixture unexpectedly populated")
            else:
                require("Path is not empty, no changes will be applied" in logs.stdout+logs.stderr,"expected nonempty skip not witnessed")
                expected_stat(config,f"{directory_uid}:{directory_uid}:{directory_mode}")
                expected_stat(marker,f"{file_uid}:{UID}:{mode:o}")
                require(run("sudo","-n","sha256sum",str(marker)).stdout.split()[0] == hashlib.sha256(MARKER).hexdigest(), "fixture changed")
            require(run("sudo","-n","test","!","-e",str(config/".readonly-check"),check=False).returncode == 0,"write residue")
        require(observed == expected, f"unexpected case verdict {name}: {observed}")
    finally:
        down = run(*cmd,"down","--remove-orphans",check=False,timeout=120)
        filter_arg = "label=com.docker.compose.project="+project
        empty = all(not run("docker", *what,"--filter",filter_arg).stdout.strip() for what in
                    (("ps","-a","-q"),("network","ls","-q"),("volume","ls","-q")))
        cleanup = down.returncode == 0 and empty
        # Never remove a path while a run-owned container may still use it.
        if cleanup:
            run("sudo","-n","rm","-rf","--",str(root))
            require(not root.exists(),"fixture residue")
        require(cleanup,"compose cleanup unverified")
    return {"case":name,"expected":expected,"observed":observed,"cleanup":cleanup}

def main():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "hosted CI only")
    tmp = Path(os.environ["RUNNER_TEMP"]).resolve()
    out = tmp / "config-volume-evidence"
    out.mkdir(mode=0o700)
    work = Path(tempfile.mkdtemp(prefix="config-volume-",dir=tmp))
    image = "foundry-config-volume-control:"+uuid.uuid4().hex[:16]
    receipt = {"schema":"public.config-volume-control-receipt/v1","classification":"FAIL",
               "cases":[],"native_truenas_tested":False,"private_product_tested":False,
               "deployment_accepted":False,"provider_admitted":False}
    try:
        source = run("git","-C",str(HERE),"rev-parse","HEAD").stdout.strip()
        require(bool(re.fullmatch(r"[a-f0-9]{40}",source)),"invalid exact source")
        receipt["source_sha"] = source
        receipt["go_version"] = run("go","version").stdout.strip()
        receipt["compose_version"] = run("docker","compose","version","--short").stdout.strip()
        env = {**os.environ,"CGO_ENABLED":"0","GOOS":"linux","GOARCH":"amd64","GOTOOLCHAIN":"local"}
        run("go","build","-trimpath","-buildvcs=false","-o",str(work/"probe"),str(HERE/"probe.go"),env=env,timeout=180)
        (work/"Dockerfile").write_text("FROM scratch\nCOPY probe /probe\nUSER 65532:65532\nENTRYPOINT [\"/probe\"]\n")
        run("docker","build","--network","none","-t",image,str(work),timeout=180)
        run("docker","pull","--platform","linux/amd64",HELPER,timeout=180)
        image_id = json.loads(run("docker","image","inspect",image).stdout)[0]["Id"]
        helper_id = json.loads(run("docker","image","inspect",HELPER).stdout)[0]["Id"]
        require(all(re.fullmatch(r"sha256:[a-f0-9]{64}",x) for x in (image_id,helper_id)),"invalid image identity")
        for item in CASES:
            receipt["cases"].append(case(work,image,item))
        archive = out/"probe-image.tar"
        run("docker","image","save","-o",str(archive),image,timeout=90)
        require(0 < archive.stat().st_size <= 16*1024*1024,"bounded archive size")
        control = {"schema":"public.config-volume-control/v1","state":"PREPARED_NOT_ADMITTED",
                   "source_sha":source,"image":{"format":"docker-save","id":image_id,
                   "tag":image,"archive":"probe-image.tar","archive_sha256":digest(archive),
                   "archive_bytes":archive.stat().st_size},"helper":{"reference":HELPER,"image_id":helper_id},
                   "fixture":{"uid":UID,"gid":UID,"supplementary_groups":[568],"directory_mode":"0700",
                   "file_mode":"0400","marker_sha256":hashlib.sha256(MARKER).hexdigest(),"permission_action":ACTION},
                   "proposed_capsule_budget":{"cpus":3,"memory_mib":1536,"minutes":10},
                   "required_cases":[{"case":c[0],"expected":c[-1]} for c in CASES],
                   "populated_directory_requires_independent_custody":True,
                   "native_provider":None,"native_target_qualified":False}
        write_json(out/"control.json",control)
        receipt["classification"]="PUBLIC_DOCKER_CONTROL_PASS"
    finally:
        # Cleanup only the unique locally built image and owned work directory.
        removed = run("docker","image","rm",image,check=False).returncode == 0
        if not removed and run("docker","image","inspect",image,check=False).returncode != 0:
            removed = True
        # A nonempty work directory can mean a failed cleanup: preserve it until runner retirement.
        remaining = [p for p in work.iterdir() if p.name not in {"probe","Dockerfile"}]
        if not remaining:
            shutil.rmtree(work)
        receipt["local_image_removed"] = removed
        receipt["work_directory_removed"] = not work.exists()
        if not removed or work.exists():
            receipt["classification"]="FAIL_CLEANUP"
        write_json(out/"receipt.json",receipt)
        require(receipt["classification"] == "PUBLIC_DOCKER_CONTROL_PASS", "control or cleanup not qualified")

if __name__ == "__main__":
    main()

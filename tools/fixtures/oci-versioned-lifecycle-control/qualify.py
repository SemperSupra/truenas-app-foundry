#!/usr/bin/env python3
"""Public GHCR + Foundry source-contract + actual Compose lifecycle control.

No private image, native TrueNAS mutation, or promotion authority. The only
registry write is two unique, versioned tags of this public synthetic source.
"""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "tools"))
import package_truenas_deployment_artifact as package
import foundry_lifecycle as lifecycle
import truenas_target_profile as target

IMAGE = "ghcr.io/sempersupra/foundry-oci-lifecycle-control"
REGISTRY_PATH = IMAGE.split("/", 1)[1]
VERSIONS = ("0.1.0-rc.1", "0.1.1-rc.1")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
ACCEPT = ", ".join(("application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json"))

class Failure(Exception):
    pass

def sha(data):
    return hashlib.sha256(data).hexdigest()

def dump(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")

def command(args, *, env=None, data=None, timeout=180, allowed=(0,)):
    p = subprocess.run(args, input=data, capture_output=True, env=env, timeout=timeout)
    if p.returncode not in allowed:
        # Never retain raw command output or credential-containing arguments.
        msg = p.stderr.lower()
        category = "registry_permission" if any(v in msg for v in (b"denied",b"unauthorized",b"forbidden")) else "command_failed"
        raise Failure(category + ":" + Path(args[0]).name + ":" + str(p.returncode))
    return p.stdout

def get(url, headers):
    if not url.startswith("https://ghcr.io/"):
        raise Failure("registry_origin")
    req = urllib.request.Request(url, headers=headers)
    # No redirect of registry credentials to another origin.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        data = resp.read(2*1024*1024+1)
        if len(data)>2*1024*1024: raise Failure("registry_response_limit")
        return data, resp.headers

def registry_headers():
    basic = base64.b64encode((os.environ["GITHUB_ACTOR"]+":"+os.environ["GHCR_TOKEN"]).encode()).decode()
    url = "https://ghcr.io/token?" + urllib.parse.urlencode({"service":"ghcr.io","scope":"repository:"+REGISTRY_PATH+":pull"})
    body,_=get(url,{"Authorization":"Basic "+basic})
    token=json.loads(body).get("token")
    if not isinstance(token,str) or not token: raise Failure("registry_token_missing")
    return {"Authorization":"Bearer "+token,"Accept":ACCEPT}

def manifest(tag, headers):
    data,h=get("https://ghcr.io/v2/"+REGISTRY_PATH+"/manifests/"+tag,headers)
    digest=h.get("Docker-Content-Digest")
    if digest!="sha256:"+sha(data) or not DIGEST_RE.fullmatch(digest):
        raise Failure("manifest_digest_mismatch")
    return digest

def exercise(root,out,report):
    revision=os.environ["GITHUB_SHA"]
    suffix="-r"+os.environ["GITHUB_RUN_ID"]+"."+os.environ["GITHUB_RUN_ATTEMPT"]
    project="oci-rc-"+os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"]
    docker_config=root/"docker-config";docker_config.mkdir(mode=0o700)
    env=dict(os.environ,DOCKER_CONFIG=str(docker_config),GOTOOLCHAIN="local",
             GOPROXY="off",GOSUMDB="off",CGO_ENABLED="0",GOOS="linux",GOARCH="amd64")
    # Child processes do not inherit registry-write token. Docker receives it
    # once via protected stdin, never argv. Temporary Docker config is removed.
    env.pop("GHCR_TOKEN",None)
    def docker(*args,timeout=180,data=None):
        return command(["docker",*args],env=env,timeout=timeout,data=data)
    def check(label,ok):
        report["checks"][label]="PASS" if ok else "FAIL"
        if not ok: raise Failure(label)
    state=root/"retained";state.mkdir(mode=0o755)
    witness="public-synthetic-"+secrets.token_hex(16)
    (state/"witness").write_text(witness)
    (state/"witness").chmod(0o644)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    compose_paths={}
    records={}
    used=[]
    try:
        report["stage"]="publish"
        check("revision_exact",bool(re.fullmatch(r"[a-f0-9]{40}",revision)))
        docker("login","ghcr.io","-u",os.environ["GITHUB_ACTOR"],"--password-stdin",
               data=os.environ["GHCR_TOKEN"].encode())
        for version in VERSIONS:
            tag=version+suffix
            ref=IMAGE+":"+tag
            context=root/version;context.mkdir()
            shutil.copyfile(HERE/"Dockerfile",context/"Dockerfile")
            binary=context/"control"
            command(["go","build","-trimpath","-ldflags","-s -w -X main.version="+version,
                     "-o",str(binary),str(HERE/"main.go")],env=env)
            binary.chmod(0o755)
            docker("build","--platform","linux/amd64","--build-arg","VERSION="+version,
                   "--build-arg","REVISION="+revision,"--tag",ref,str(context))
            used.append(ref)
            # Unique run+attempt tags; do not overwrite a prior run's version.
            docker("push",ref,timeout=180)
            headers=registry_headers()
            digest=manifest(tag,headers)
            records[version]={"tag":tag,"digest":digest,"image":IMAGE+"@"+digest,
                              "binary_sha256":sha(binary.read_bytes())}
            check("registry_manifest_"+version,True)
        report["images"]=records
        report["stage"]="discover"
        headers=registry_headers()
        raw,h=get("https://ghcr.io/v2/"+REGISTRY_PATH+"/tags/list?n=100",headers)
        tags=json.loads(raw).get("tags")
        check("bounded_registry_tag_list",isinstance(tags,list) and not h.get("Link"))
        observed=[]
        for tag in tags:
            m=re.fullmatch(r"(\d+)\.(\d+)\.(\d+)-rc\.1"+re.escape(suffix),tag)
            if m:
                observed.append((tuple(map(int,m.groups())),tag))
        observed.sort()
        check("registry_discovered_two_versions",len(observed)==2 and
              [x[1] for x in observed]==[records[v]["tag"] for v in VERSIONS])
        check("update_discovered_by_semver",observed[-1][0]>observed[0][0])
        check("update_digest_changed",records[VERSIONS[0]]["digest"]!=records[VERSIONS[1]]["digest"])
        # Exact digest pull; no mutable tag used in runtime deployment.
        for version,rec in records.items():
            docker("image","rm",IMAGE+":"+rec["tag"],timeout=30)
            docker("pull","--platform","linux/amd64",rec["image"],timeout=180)
            used.append(rec["image"])
            meta=json.loads(docker("image","inspect",rec["image"]))[0]
            labels=meta["Config"]["Labels"]
            check("pulled_labels_"+version,labels["org.opencontainers.image.version"]==version and
                  labels["org.opencontainers.image.revision"]==revision and meta["Config"]["User"]=="65532:65532")
            rec["uncompressed_image_bytes"]=meta["Size"]
            check("slim_image_"+version,0<meta["Size"]<12*1024*1024)
            compose={"services":{"control":{"image":rec["image"],"user":"65532:65532",
                    "read_only":True,"cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],
                    "ports":[f"127.0.0.1:{port}:8080"],"volumes":[{"type":"bind",
                    "source":str(state),"target":"/state","read_only":True,
                    "bind":{"create_host_path":False}}]}}}
            path=root/(version+".json");dump(path,compose);compose_paths[version]=path
            normalized=json.loads(docker("compose","-p",project,"-f",str(path),"config","--format","json"))
            check("normalized_immutable_image_"+version,normalized["services"]["control"]["image"]==rec["image"])
            artifact=package.build_artifact("oci-lifecycle-control",normalized,
                       {"scope":"public-synthetic-control","version":version,"source_sha":revision,
                        "image":rec["image"]})
            rec["materialization_identity"]=artifact["materialization_identity"]
            rec["artifact_sha256"]=artifact["artifact_sha256"]
            dump(out/(version+"-artifact.json"),artifact)
        check("materialization_identity_changes",records[VERSIONS[0]]["materialization_identity"]!=records[VERSIONS[1]]["materialization_identity"])

        report["stage"]="lifecycle"
        registry=target.load_registry(REPO/".foundry/truenas-target-tracks.json")
        profile=next(t for t in registry["targets"] if t["version"]=="25.10.7")
        # Actual registry remains unchanged. This synthetic test-only in-memory
        # qualification bit exercises the existing planner; never a site grant.
        test_registry=copy.deepcopy(registry)
        next(t for t in test_registry["targets"] if t["version"]=="25.10.7")["apply_qualified"]=True
        report["planner_scope"]="synthetic_observation_test_registry_only"
        def compose(version,*args):
            return docker("compose","-p",project,"-f",str(compose_paths[version]),*args,timeout=90)
        def observed():
            ids=docker("ps","-aq","--filter","label=com.docker.compose.project="+project).decode().split()
            if len(ids)>1: raise Failure("unexpected_project_containers")
            if not ids: present=False;v=None;running=False
            else:
                meta=json.loads(docker("inspect",ids[0]))[0]
                present=True
                v=next((v for v,r in records.items() if meta["Config"]["Image"]==r["image"]),None)
                if v is None or meta["Config"]["Labels"].get("com.docker.compose.project")!=project:
                    raise Failure("foreign_container")
                running=meta["State"]["Running"] is True
            return {"schema_version":1,"system":{"version":"TrueNAS-25.10.7","platform":"synthetic-compose-observer"},
                    "capabilities":{"methods":profile["profile_contract"]["required_public_methods"]},
                    "ownership":{"state":"owned" if present else "absent"},
                    "app":{"name":"oci-lifecycle-control","present":present,
                           "state":"RUNNING" if running else "STOPPED" if present else "ABSENT",
                           "custom_app":True if present else None,
                           "materialization_identity":records[v]["materialization_identity"] if present else "",
                           "active_workloads":int(running)},
                    "operation":{"state":"stable","completed_tokens":[]}},ids
        def desired(version):
            return json.loads((out/(version+"-artifact.json")).read_text())
        def plan(version,action):
            obs,_=observed()
            got=target.plan(obs,desired(version),test_registry)
            check("planner_"+action+"_"+version+"_"+str(len(report["checks"])),
                  got["status"]=="READY" and got["action"]==action)
        def life(version,operation,action,token=None,done=False):
            obs,_=observed()
            intent={"schema":lifecycle.SCHEMA,"operation":operation,"adapter":"foundry-custom",
                    "app_name":"oci-lifecycle-control","materialization_identity":records[version]["materialization_identity"]}
            if operation in ("ENSURE_ABSENT","REINSTALL"): intent["delete_policy"]="retain-data"
            if token: intent["operation_token"]=token
            if done: obs["operation"]["completed_tokens"]=[token]
            got=lifecycle.plan(obs,intent,test_registry)
            check("lifecycle_"+operation+"_"+action+"_"+str(len(report["checks"])),
                  got["status"]=="READY" and got["action"]==action)
        def ready(version,label,screenshot=False):
            endpoint=f"http://127.0.0.1:{port}"
            for _ in range(60):
                try:
                    with urllib.request.urlopen(endpoint+"/healthz",timeout=1) as resp:
                        value=json.load(resp)
                    if value=={"status":"ready","version":version,"uid":65532,"witness":witness}:
                        obs,ids=observed()
                        if ids:
                            st=json.loads(docker("inspect",ids[0]))[0]
                            if st["State"].get("Health",{}).get("Status")=="healthy": break
                except (OSError,ValueError):
                    pass
                time.sleep(.5)
            else: raise Failure("readiness_timeout_"+label)
            check(label+"_actual_health_and_state",True)
            check(label+"_foundry_verify",target.verify(obs,desired(version),test_registry)["status"]=="VERIFIED")
            check(label+"_runtime_readonly_nonroot",st["HostConfig"]["ReadonlyRootfs"] is True and
                  not st["HostConfig"]["Privileged"] and "ALL" in st["HostConfig"]["CapDrop"] and
                  st["Config"]["User"]=="65532:65532")
            check(label+"_retained_bytes",(state/"witness").read_text()==witness)
            if screenshot:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=os.environ["CHROME_BIN"],headless=True)
                    page=browser.new_page(viewport={"width":1100,"height":700})
                    page.goto(endpoint,wait_until="networkidle")
                    check(label+"_actual_browser",page.locator("h2").inner_text()=="Version "+version)
                    page.screenshot(path=str(out/(label+".png")),full_page=True)
                    browser.close()
            return ids[0]
        v1,v2=VERSIONS
        obs,_=observed()
        check("real_25_10_7_registry_hold",target.plan(obs,desired(v1),registry)["status"]=="BLOCKED")
        plan(v1,"CREATE")
        compose(v1,"up","-d","--no-build")
        first=ready(v1,"create_v1",True)
        plan(v1,"NOOP")
        compose(v1,"up","-d","--no-build")
        check("actual_noop_same_container",ready(v1,"noop_v1")==first)
        life(v1,"ENSURE_STOPPED","STOP");compose(v1,"stop")
        check("actual_stopped",observed()[0]["app"]["state"]=="STOPPED")
        life(v1,"ENSURE_RUNNING","START");compose(v1,"start");ready(v1,"start_v1")
        plan(v2,"UPDATE");compose(v2,"up","-d","--no-build")
        second=ready(v2,"update_v2",True)
        check("actual_update_replaced_container",second!=first)
        plan(v2,"NOOP")
        life(v2,"REDEPLOY","REDEPLOY",token="redeploy-1")
        compose(v2,"up","-d","--force-recreate","--no-build")
        check("actual_redeploy_replaced_container",ready(v2,"redeploy_v2")!=second)
        life(v2,"REDEPLOY","NOOP",token="redeploy-1",done=True)
        obs,_=observed();obs["operation"]["state"]="ambiguous"
        intent={"schema":lifecycle.SCHEMA,"operation":"ENSURE_STOPPED","adapter":"foundry-custom",
                "app_name":"oci-lifecycle-control","materialization_identity":records[v2]["materialization_identity"]}
        check("ambiguous_lifecycle_blocks_retry",lifecycle.plan(obs,intent,test_registry)["status"]=="BLOCKED")
        plan(v1,"UPDATE");compose(v1,"up","-d","--no-build")
        ready(v1,"rollback_v1",True)
        life(v1,"ENSURE_ABSENT","DELETE");compose(v1,"down","--remove-orphans")
        check("actual_remove_retains_data",not observed()[1] and (state/"witness").read_text()==witness)
        life(v1,"REINSTALL","CREATE_HANDOFF",token="reinstall-1")
        plan(v1,"CREATE");compose(v1,"up","-d","--no-build")
        ready(v1,"reinstall_v1")
        life(v1,"REINSTALL","NOOP",token="reinstall-1",done=True)
        compose(v1,"down","--remove-orphans")
        check("actual_final_remove_retains_data",not observed()[1] and (state/"witness").read_text()==witness)
        report["cleanup"]["compose_absent"]=not observed()[1]
    finally:
        if compose_paths:
            try: docker("compose","-p",project,"-f",str(next(iter(compose_paths.values()))),"down","--remove-orphans",timeout=45)
            except Exception: pass
        try:
            report["cleanup"]["compose_absent"]=not docker("ps","-aq","--filter","label=com.docker.compose.project="+project).strip()
            docker("logout","ghcr.io",timeout=30)
        except Exception:
            report["cleanup"]["registry_logout"]=False
        else:
            report["cleanup"]["registry_logout"]=True
        report["publication_retained"]=True

def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted" or os.geteuid()==0:
        raise SystemExit("ordinary disposable GitHub runner required")
    out=Path(sys.argv[1])
    if out.parent!=Path(os.environ["RUNNER_TEMP"]) or out.exists():raise SystemExit("invalid output")
    out.mkdir(mode=0o700)
    report={"schema":"public.foundry-oci-lifecycle-control/v1","status":"FAIL","product_tested":False,
            "native_truenas_tested":False,"checks":{},"cleanup":{},"images":{},"stage":"admission"}
    try:
        with tempfile.TemporaryDirectory(prefix="oci-lifecycle-") as tmp:
            exercise(Path(tmp),out,report)
        report["cleanup"]["owned_scratch_removed"]=not Path(tmp).exists()
        if not all(report["cleanup"].values()): raise Failure("cleanup")
        report["status"]="PASS_PUBLIC_GHCR_COMPOSE_CONTROL_ONLY"
    except Exception as exc:
        report["failure_class"]=type(exc).__name__
        if isinstance(exc,Failure): report["first_failure"]=str(exc)
    report["screenshots"]={p.name:{"sha256":sha(p.read_bytes()),"bytes":p.stat().st_size} for p in sorted(out.glob("*.png"))}
    dump(out/"report.json",report)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["status"]=="PASS_PUBLIC_GHCR_COMPOSE_CONTROL_ONLY" else 1

if __name__=="__main__":
    raise SystemExit(main())

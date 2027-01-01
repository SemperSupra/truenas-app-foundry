#!/usr/bin/env python3
"""Rehydrate one pinned, already-built public synthetic fixture, not a product."""
import hashlib,json,os,pathlib,re,shutil,subprocess,sys,zipfile
from tools.foundry_retained_state import inspect_layout, state_contract
from tools.foundry_workload_artifact import canonical_digest

def check(v,label):
    if not v:raise ValueError(label)
def digest(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def main():
    d=pathlib.Path(sys.argv[1]).resolve()
    pin=json.loads(pathlib.Path(__file__).with_name("replay-input.json").read_text())
    check(pin["schema"]=="public-fixture-replay/v1" and pin["repository"]=="SemperSupra/truenas-app-foundry","public fixture pin")
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_REPOSITORY"]==pin["repository"],"runner scope")
    check(d.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve(),"owned artifact directory")
    check(d.is_dir() and not any(d.iterdir()),"nonempty replay destination")
    api=f"repos/{pin['repository']}/actions/artifacts/{pin['artifact_id']}"
    meta=json.loads(subprocess.check_output(["gh","api",api]))
    check(meta["id"]==pin["artifact_id"] and not meta["expired"] and meta["name"]=="debian-storage-substrate-system","artifact metadata")
    check(meta["digest"]=="sha256:"+pin["archive_sha256"] and meta["size_in_bytes"]==pin["archive_bytes"],"archive identity metadata")
    check(meta["workflow_run"]["id"]==pin["run_id"] and meta["workflow_run"]["head_sha"]==pin["head_sha"],"producer identity")
    archive=d.parent/"pinned-stock-fixture.zip"
    try:
        check(not archive.exists(),"preexisting archive")
        with archive.open("xb") as f:subprocess.run(["gh","api",api+"/zip"],stdout=f,check=True,timeout=180)
        check(archive.stat().st_size==pin["archive_bytes"] and digest(archive)==pin["archive_sha256"],"independent ZIP SHA256")
        allowed={"system.qcow2","system.sha256","base.sha256","tcrypt-vectors.sha256","package-versions.txt","image-info.json","direct-boot.txt","artifact-contract.json"}
        with zipfile.ZipFile(archive) as z:
            files=[i for i in z.infolist() if not i.is_dir()]
            check(len(files)==len(allowed),"artifact member count")
            names=set()
            for i in files:
                parts=pathlib.PurePosixPath(i.filename).parts
                check(len(parts)==1 or (len(parts)==2 and parts[0]=="native-image"),"member path")
                name=parts[-1]
                check(name in allowed and name not in names,"unexpected member")
                check(i.file_size<=(2*1024**3 if name=="system.qcow2" else 65536),"member size")
                with z.open(i) as src,(d/name).open("xb") as dst:shutil.copyfileobj(src,dst,1024*1024)
                names.add(name)
            check(names==allowed,"missing members")
        check(digest(d/"system.qcow2")==pin["system_sha256"]==(d/"system.sha256").read_text().strip(),"QCOW2 SHA256")
        info=json.loads((d/"image-info.json").read_text())
        check(info["format"]=="qcow2" and info["virtual-size"]==6*1024**3 and not info.get("backing-filename"),"standalone fixture image")
        original=json.loads((d/"artifact-contract.json").read_text())
        envelope=original["envelope"];layout=state_contract(original["retained_layout"])
        check(original["scope"]=="synthetic-native-vm-substrate-only" and original["classification"]=="SOURCE_CONSISTENT_ONLY","fixture only")
        check(envelope["artifact"]=={"format":"qcow2","sha256":"sha256:"+pin["system_sha256"]},"original image envelope")
        check(inspect_layout(envelope,layout)["materialization_identity"]==pin["materialization_identity"],"original materialization identity")
        nonce="fdy"+str(pin["run_id"])
        check(re.fullmatch(r"FOUNDRY_FIXTURE "+nonce+r" [0-9a-f-]{36} BASE LOCKED",(d/"direct-boot.txt").read_text().strip()),"original independent boot")
        spec={}
        for name,mb in (("config",16),("dataa",32),("datab",48)):
            size=mb*1024*1024
            data=hashlib.shake_256(("foundry-fixture-"+name).encode()).digest(size)
            (d/(name+".raw")).write_bytes(data)
            spec[name]={"size":size,"sha256":hashlib.sha256(data).hexdigest()}
        check(layout["configuration_recipe_sha256"]==canonical_digest(spec),"sentinel contract")
        (d/"fixture-nonce").write_text(nonce+"\n")
        (d/"fixture-retained.json").write_text(json.dumps(spec,sort_keys=True)+"\n")
        (d/"replay-source.json").write_text(json.dumps(pin,sort_keys=True,indent=2)+"\n")
        print("PINNED_PUBLIC_FIXTURE_ZIP_AND_QCOW2_VERIFIED "+pin["system_sha256"])
    finally:
        if archive.exists():archive.unlink()
if __name__=="__main__":main()

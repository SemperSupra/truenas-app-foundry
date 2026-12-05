#!/usr/bin/env python3
"""Read the exact existing public OCI image without Docker or host mounts."""
import base64,hashlib,json,os,pathlib,re,shutil,subprocess,sys,tarfile,urllib.parse,urllib.request

REPO="sempersupra/foundry-native-vm-fixture"
MANIFEST="sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4"
SYSTEM="sha256:dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b"
SOURCE="5a91bac3795813f5b73ae1282e99cb31c791c8fb"
TAG="0.0.1-rdte.46445267839.1"
def need(ok,label):
    if not ok:raise ValueError(label)
def hashfile(p):
    with p.open("rb") as f:return "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()
class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urllib.parse.urlsplit(newurl)
        need(u.scheme=="https" and not u.username and not u.password,"unsafe redirect")
        target=super().redirect_request(req,fp,code,msg,headers,newurl)
        if target is not None and u.hostname!="ghcr.io":
            target.remove_header("Authorization")
        return target
opener=urllib.request.build_opener(SafeRedirect())
def get(url,auth,limit,accept=None):
    headers={"Authorization":auth,"Accept-Encoding":"identity"}
    if accept:headers["Accept"]=accept
    with opener.open(urllib.request.Request(url,headers=headers),timeout=60) as f:
        v=f.read(limit+1);need(len(v)<=limit,"bounded response");return v
def desc(x,limit):
    need(isinstance(x,dict) and isinstance(x.get("digest"),str) and re.fullmatch(r"sha256:[a-f0-9]{64}",x["digest"]),"OCI descriptor")
    need(type(x.get("size")) is int and 0<x["size"]<=limit,"descriptor size")
def main():
    need(os.name=="nt" and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REPOSITORY")=="SemperSupra/truenas-app-foundry","disposable public Windows only")
    w=pathlib.Path(sys.argv[1]).resolve();producer=pathlib.Path(sys.argv[2]).resolve()
    need(w.parent==pathlib.Path(os.environ["RUNNER_TEMP"]).resolve() and w.name=="portable-hyperv" and not w.exists(),"owned destination")
    need(subprocess.check_output(["git","-C",str(producer),"rev-parse","HEAD"],text=True).strip()==SOURCE,"exact producer")
    w.mkdir();bundle=w/"bundle";bundle.mkdir()
    token=os.environ.pop("GH_TOKEN")
    actor=os.environ["GITHUB_ACTOR"]
    basic="Basic "+base64.b64encode((actor+":"+token).encode()).decode();del token
    auth_url="https://ghcr.io/token?"+urllib.parse.urlencode({"service":"ghcr.io","scope":"repository:"+REPO+":pull"})
    token_response=json.loads(get(auth_url,basic,65536));del basic
    auth="Bearer "+token_response["token"];del token_response
    base="https://ghcr.io/v2/"+REPO
    m=get(base+"/manifests/"+MANIFEST,auth,262144,"application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json")
    need("sha256:"+hashlib.sha256(m).hexdigest()==MANIFEST,"manifest digest")
    manifest=json.loads(m);need(manifest["schemaVersion"]==2 and len(manifest["layers"])==1,"one exact scratch-image layer")
    c=manifest["config"];desc(c,1024**2)
    raw=get(base+"/blobs/"+c["digest"],auth,c["size"])
    need(len(raw)==c["size"] and "sha256:"+hashlib.sha256(raw).hexdigest()==c["digest"],"config digest")
    conf=json.loads(raw);need(conf["os"]=="linux" and conf["architecture"]=="amd64","platform")
    labels=conf["config"]["Labels"]
    need(labels["org.opencontainers.image.source"]=="https://github.com/SemperSupra/truenas-app-foundry" and labels["org.opencontainers.image.revision"]==SOURCE and labels["org.opencontainers.image.version"]==TAG,"producer labels")
    layer=manifest["layers"][0];desc(layer,2*1024**3)
    path=w/"layer.tar.gz"
    h=hashlib.sha256();n=0
    with opener.open(urllib.request.Request(base+"/blobs/"+layer["digest"],headers={"Authorization":auth,"Accept-Encoding":"identity"}),timeout=120) as src,path.open("xb") as dst:
        while True:
            b=src.read(1024*1024)
            if not b:break
            n+=len(b);need(n<=layer["size"],"layer size limit")
            h.update(b);dst.write(b)
    del auth
    need(n==layer["size"] and "sha256:"+h.hexdigest()==layer["digest"],"layer digest")
    allowed={"bundle/system.qcow2":1024**3,"bundle/release.json":65536,"bundle/packages.tsv":1024**2}
    seen=set()
    with tarfile.open(path,"r:*") as t:
        for member in t:
            name=member.name
            if name.startswith("./"):name=name[2:]
            name=name.rstrip("/")
            if member.isdir():
                need(name in ("",".","bundle"),"unexpected directory");continue
            need(member.isfile() and name in allowed and name not in seen and 0<member.size<=allowed[name],"unexpected member")
            with t.extractfile(member) as f,(bundle/pathlib.PurePosixPath(name).name).open("xb") as o:shutil.copyfileobj(f,o,1024*1024)
            seen.add(name)
    need(seen==set(allowed),"exact bundle members")
    path.unlink()
    need(hashfile(bundle/"system.qcow2")==SYSTEM,"SYSTEM digest")
    # The retained recipe hashes raw Git source bytes. Checkout filters on
    # Windows may materialize CRLF and change the recipe. Verify and consume
    # canonical objects from the exact pinned producer, not checkout text.
    canonical=w/"canonical-producer";canonical.mkdir()
    prefix="qualification/ghcr-vm-delivery/"
    recipe=("Dockerfile.rootfs","observe.sh","observe.service","build.sh","contract.py","publish.sh","consume.sh")
    files=[prefix+n for n in recipe]+[".foundry/native-compute/25.10.7-source.json","tools/foundry_workload_artifact.py","tools/foundry_retained_state.py"]
    census={"raw_git_objects_verified":0,"checkout_byte_differences":0,"newline_only_differences":0}
    for path in files:
        raw=subprocess.check_output(["git","-C",str(producer),"cat-file","blob",SOURCE+":"+path])
        expected=subprocess.check_output(["git","-C",str(producer),"rev-parse",SOURCE+":"+path],text=True).strip()
        need(hashlib.sha1(("blob "+str(len(raw))+"\0").encode()+raw).hexdigest()==expected,"Git object identity")
        checkout=(producer/path).read_bytes()
        census["raw_git_objects_verified"]+=1
        if checkout!=raw:
            census["checkout_byte_differences"]+=1
            if checkout.replace(b"\r\n",b"\n")==raw:census["newline_only_differences"]+=1
        dest=canonical/path;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
    (w/"source-observation.json").write_text(json.dumps(census,sort_keys=True)+"\n")
    print(json.dumps(census,sort_keys=True),flush=True)
    contract=canonical/prefix/"contract.py"
    retained=w/"retained"
    env={**os.environ,"PYTHONPATH":str(canonical)}
    subprocess.run([sys.executable,str(contract),"spec",str(retained)],cwd=canonical,env=env,check=True,timeout=60)
    subprocess.run([sys.executable,str(contract),"verify",str(bundle),str(retained/"spec.json"),TAG,SOURCE],cwd=canonical,env=env,check=True,timeout=60,stdout=subprocess.DEVNULL)
    q=shutil.which("qemu-img") or str(pathlib.Path(os.environ["ProgramFiles"])/"qemu"/"qemu-img.exe")
    need(pathlib.Path(q).is_file(),"qemu-img available")
    def command(*args):subprocess.run([q,*map(str,args)],check=True,timeout=240)
    for name,p,fmt in [("system",bundle/"system.qcow2","qcow2"),*((k,retained/(k+".raw"),"raw") for k in ("config","dataa","datab"))]:
        v=w/(name+".vhdx")
        command("convert","-f",fmt,"-O","vhdx",p,v)
        command("compare","-f",fmt,"-F","vhdx",p,v)
    need(hashfile(bundle/"system.qcow2")==SYSTEM,"immutable source")
    receipt={"manifest":MANIFEST,"system":SYSTEM,"producer":SOURCE,"tag":TAG,"oci_config":c["digest"],"oci_layer":layer["digest"],"converted_system":hashfile(w/"system.vhdx"),"disk_compare_passes":4,"canonical_source_observation":census,"qemu_img_version":subprocess.check_output([q,"--version"],text=True).splitlines()[0]}
    (w/"prepare.json").write_text(json.dumps(receipt,sort_keys=True)+"\n")
    print(json.dumps(receipt,sort_keys=True))
if __name__=="__main__":
    try:main()
    except Exception as e:
        print("PREPARE_FAILED "+type(e).__name__+((": "+str(e)) if type(e) is ValueError else ""),file=sys.stderr)
        raise SystemExit(1)

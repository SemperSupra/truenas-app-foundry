#!/usr/bin/env python3
"""Public synthetic delivery contract, using existing Foundry identity inspectors."""
import hashlib, json, os, pathlib, re, sys, tarfile
from tools.foundry_workload_artifact import canonical_digest
from tools.foundry_retained_state import state_contract, inspect_layout

REPO="ghcr.io/sempersupra/foundry-native-vm-fixture"
BASE="debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0"
PROFILE=pathlib.Path(".foundry/native-compute/25.10.7-source.json")
SOURCE_FILES=("Dockerfile.rootfs","observe.sh","observe.service","build.sh","contract.py","publish.sh","consume.sh")
def need(ok,msg):
    if not ok: raise ValueError(msg)
def read(p): return json.loads(p.read_text())
def write(p,x): p.write_text(json.dumps(x,indent=2,sort_keys=True)+"\n")
def sha(p):
    with p.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
def spec(d):
    # Fixed published synthetic compatibility vector, not a user volume.
    archive=pathlib.Path(os.environ["FDY_PUBLIC_VECTOR_ARCHIVE"])
    need(archive.is_file() and not archive.is_symlink(),"regular public vector archive")
    need(0 < archive.stat().st_size <= 64*1024**2,"bounded public vector archive")
    need(sha(archive)=="1ed3b775a6d93ed018299cd30877dc09144ec48791bf9e1c9c70a73ac0528a7f","exact public vector archive")
    member_name="tcrypt-images/vc_1-sha512-xts-aes-hidden"
    with tarfile.open(archive,mode="r:xz") as tar:
        matches=[m for m in tar if m.name.removeprefix("./")==member_name]
        need(len(matches)==1 and matches[0].isfile(),"exact outer-profile fixture member")
        m=matches[0]
        need(0 < m.size <= 64*1024**2 and m.size%512==0 and m.size not in (16*1024**2,48*1024**2),"bounded distinct retained size")
        f=tar.extractfile(m)
        need(f is not None,"public vector member")
        with f:
            encrypted=f.read(m.size+1)
        need(len(encrypted)==m.size,"exact public vector length")
        need(len(encrypted)==348160 and hashlib.sha256(encrypted).hexdigest()=="b0ca82746bb2cd0c1abd711293e2b3548e371f8311caf1284ee87be650a9c78d","exact outer fixture bytes and geometry")
    d.mkdir(parents=True,exist_ok=False)
    s={}
    for name,mb in (("config",16),("dataa",32),("datab",48)):
        data=encrypted if name=="dataa" else hashlib.shake_256(("foundry-fixture-"+name).encode()).digest(mb*1024*1024)
        s[name]={"size":len(data),"sha256":hashlib.sha256(data).hexdigest()}
        (d/(name+".raw")).write_bytes(data)
    write(d/"spec.json",s)
    (d/"spec.tsv").write_text("".join(f"{n} {v['size']} {v['sha256']}\n" for n,v in s.items()))
    return s
def layout(s):
    here=pathlib.Path(__file__).parent
    recipe=canonical_digest({n:sha(here/n) for n in SOURCE_FILES})
    return state_contract({"schema":"foundry-retained-state-contract/v1","runtime":{"policy":"disposable","rebuild_recipe_sha256":recipe},"scratch_policy":"disposable","secret_policy":"external-references-only","configuration_recipe_sha256":canonical_digest(s),"retained":[{"slot":n,"role":"user-config" if n=="config" else "user-files","ownership":"independent","retention":"retain-data","schema_sha256":canonical_digest(v)} for n,v in s.items()]})
def make(d,s,version,source):
    need(re.fullmatch(r"0\.0\.[12]-rdte\.[0-9]+\.[0-9]+",version),"version")
    need(re.fullmatch(r"[a-f0-9]{40}",source),"source")
    l=layout(s)
    disk=sha(d/"system.qcow2")
    packages=sha(d/"packages.tsv")
    e={"schema":"foundry-workload-artifact/v1","product_id":"linux-storage-fixture","kind":"vm","build_sha256":canonical_digest({"source":source,"version":version,"base":BASE,"packages":packages,"recipe":l["runtime"]["rebuild_recipe_sha256"]}),"target":{"adapter":"truenas-native-vm","platform":"truenas","version":"25.10.7","profile_sha256":canonical_digest(read(PROFILE))},"artifact":{"format":"qcow2","sha256":"sha256:"+disk},"data":{"policy":"retain-data","contract_sha256":canonical_digest(l)}}
    i=inspect_layout(e,l)
    write(d/"release.json",{"schema":"public-vm-oci-fixture/v1","scope":"synthetic-only","version":version,"source_sha":source,"base":BASE,"envelope":e,"retained_layout":l,"materialization_identity":i["materialization_identity"],"packages_sha256":packages,"disk_bytes":(d/"system.qcow2").stat().st_size,"virtual_bytes":6*1024**3})
def verify(d,s,version,source):
    need(set(p.name for p in d.iterdir())=={"system.qcow2","release.json","packages.tsv"},"unexpected bundle members")
    for p in d.iterdir(): need(p.is_file() and not p.is_symlink(),"regular file required")
    need((d/"release.json").stat().st_size<=65536 and (d/"packages.tsv").stat().st_size<=1024**2,"metadata size")
    x=read(d/"release.json")
    need(x["schema"]=="public-vm-oci-fixture/v1" and x["scope"]=="synthetic-only","fixture only")
    need(x["version"]==version and x["source_sha"]==source and x["base"]==BASE,"version/source/base")
    need(x["virtual_bytes"]==6*1024**3,"virtual size")
    need(x["disk_bytes"]==(d/"system.qcow2").stat().st_size<=1024**3,"disk size")
    need(sha(d/"system.qcow2")==x["envelope"]["artifact"]["sha256"].removeprefix("sha256:"),"disk checksum")
    need(sha(d/"packages.tsv")==x["packages_sha256"],"package inventory")
    need(state_contract(x["retained_layout"])==layout(s),"retained layout")
    e=x["envelope"]
    need(e["kind"]=="vm" and e["product_id"]=="linux-storage-fixture" and e["target"]=={"adapter":"truenas-native-vm","platform":"truenas","version":"25.10.7","profile_sha256":canonical_digest(read(PROFILE))},"native profile")
    need(inspect_layout(e,x["retained_layout"])["materialization_identity"]==x["materialization_identity"],"materialization identity")
    names={line.split("\t")[0] for line in (d/"packages.tsv").read_text().splitlines()}
    need(not names.intersection({"cloud-init","openssh-server","smbclient","gcc","make","veracrypt","veracrypt-console","samba-ad-dc"}),"prohibited package")
    need(len([n for n in names if re.fullmatch(r"linux-image-[0-9].*",n)])==1,"one kernel")
    return x
def main():
    op=sys.argv[1]
    if op=="spec": spec(pathlib.Path(sys.argv[2]));return
    d=pathlib.Path(sys.argv[2]); s=read(pathlib.Path(sys.argv[3]))
    if op=="make":make(d,s,sys.argv[4],sys.argv[5])
    elif op=="verify": print(json.dumps(verify(d,s,sys.argv[4],sys.argv[5]),sort_keys=True))
    else: raise ValueError(op)
if __name__=="__main__":main()

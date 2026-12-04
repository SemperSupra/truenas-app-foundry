#!/usr/bin/env python3
"""Bind a separately derived two-version encrypted fixture to the proven native lifecycle."""
import pathlib,subprocess,sys
p=pathlib.Path(sys.argv[1])
assert subprocess.check_output(["git","hash-object",str(p)],text=True).strip()=="93fceff5223ee155fb9becea1a0f802160bd2ab5"
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1,a
    s=s.replace(a,b)
replace('    registry_path=d/"registry-replay.json"','''    pair=json.loads((d/"derived-pair.json").read_text())
    check(pair["schema"]=="public-native-encrypted-derived-pair/v1" and pair["originals_unchanged"] is True,"derived pair identity")
    registry_path=d/"registry-replay.json"
    check(not registry_path.exists(),"no registry claim for derived SYSTEMs")''')
replace('        releases=[(artifact,None,None,{"envelope":envelope,"retained_layout":layout})]','''        check(replay is None and pair["retained"]==spec,"exact common retained bytes")
        here=pathlib.Path(__file__).resolve().parents[1]/"native-encrypted-replacement"
        check("sha256:"+pair["guest_observer_sha256"]==sha(here/"guest.sh") and "sha256:"+pair["prepare_sha256"]==sha(here/"prepare-pair.py"),"exact derivation recipe")
        pins=[
            ("0.0.1-rdte.46445267839.1","sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4","dbf20c3b1a42d8491ec206435abc43cc31cf953f3c891af1893402592d2c226b"),
            ("0.0.2-rdte.46445267839.1","sha256:e06147721fb7fb11ebf7f7e46b0fb6946685b121018ef1171e184d90cc872303","f69e0c3debf2d204b1f7742e03940999e73fc1a8205a80559a67409c5af5cce5")]
        check(len(pair["versions"])==2,"two derived versions")
        releases=[]
        for i,(tag,manifest,base) in enumerate(pins,1):
            v=pair["versions"][i-1]
            art=d/("system.qcow2" if i==1 else "system2.qcow2")
            packages=d/("package-versions.txt" if i==1 else "package-versions2.txt")
            check((v["tag"],v["source_manifest"],v["base_sha256"])==(tag,manifest,base),"immutable base identity")
            check(sha(art)=="sha256:"+v["derived_system_sha256"] and sha(packages)=="sha256:"+v["package_inventory_sha256"],"derived image and packages")
            e={**envelope,"build_sha256":canonical_digest({"derived_pair":pair,"version":tag,"source_sha":os.environ["FIXTURE_SOURCE_SHA"]}),"artifact":{"format":"qcow2","sha256":sha(art)}}
            inspect_layout(e,layout)
            releases.append((art,tag,sha(art),{"envelope":e,"retained_layout":layout}))
        check(releases[0][2]!=releases[1][2],"distinct SYSTEMs")
        envelope=releases[0][3]["envelope"]''')
# The initial v1 nonce is generated from this run, not the original OCI producer.
replace('"scope":"synthetic-native-vm-substrate-only","target"','"scope":"synthetic-native-encrypted-system-replacement","target"')
replace('"registry_replay":registry,"version_observations":[]','"registry_replay":registry,"derived_pair":pair,"version_observations":[]')
replace('            if registry and phase=="update":','            if phase=="update":')
replace('        realize(1,"install");realize(2 if registry else 1,"update")\n        if registry:realize(1,"rollback")','        realize(1,"install");realize(2,"update");realize(1,"rollback")')
p.write_text(s)

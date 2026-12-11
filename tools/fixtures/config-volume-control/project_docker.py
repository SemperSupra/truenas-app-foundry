#!/usr/bin/env python3
"""Derive a closed Docker-load view of one verified public OCI graph."""
import argparse
import io
import json
from pathlib import Path
import tarfile
import project_oci as p


def project(root):
    raw, parent_proof = p.project(root)
    files = p.archive_files(raw,p.KEEP)
    # The original compatibility manifest was checked against the exact OCI
    # config, single layer, and tag by project_oci; retain its bytes unchanged.
    original = p.archive_files(p.read_parent(root)["probe-image.tar"],p.KEEP | p.OMIT)
    files["manifest.json"] = original["manifest.json"]
    out = io.BytesIO()
    with tarfile.open(fileobj=out,mode="w",format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(p.DIRS):
            info=tarfile.TarInfo(name); info.type=tarfile.DIRTYPE; info.mode=0o755
            tar.addfile(info)
        for name,data in sorted(files.items()):
            info=tarfile.TarInfo(name); info.size=len(data); info.mode=0o644
            tar.addfile(info,io.BytesIO(data))
    derived=out.getvalue()
    readback=p.archive_files(derived,p.KEEP | {"manifest.json"})
    p.require(readback == files,"Docker projection readback mismatch")
    p.verify_closed({k:v for k,v in readback.items() if k != "manifest.json"})
    p.require(readback["manifest.json"] == original["manifest.json"],"compatibility manifest changed")
    proof={**parent_proof,"schema":"public.config-volume-docker-projection/v1",
           "strict_oci_archive_sha256":p.sha(raw),
           "derived_archive_sha256":p.sha(derived),"derived_archive_bytes":len(derived),
           "retained_members":{k:p.sha(v) for k,v in sorted(readback.items())},
           "omitted_docker_compatibility_members":{k:p.sha(original[k]) for k in sorted(p.OMIT-{"manifest.json"})}}
    return derived,proof


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    raw,proof=project(args.parent)
    p.require(project(args.parent)==(raw,proof),"nondeterministic projection")
    args.output.mkdir(mode=0o700,exist_ok=False)
    (args.output/"probe.docker.tar").write_bytes(raw)
    (args.output/"projection.json").write_text(json.dumps(proof,indent=2,sort_keys=True)+"\n")
    print(json.dumps(proof,sort_keys=True))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Bounded negative controls against the original exact public artifact."""
import pathlib
import shutil
import sys
import tempfile
import project_oci as p

root = pathlib.Path(sys.argv[1])
raw, proof = p.project(root)
assert p.project(root) == (raw, proof)
assert proof["derived_archive_sha256"] == "d525f0c95a8efb62d5d00097ce583471898150a45f611a989eb53240dc094fff"
files = p.archive_files(raw,p.KEEP)
passed = []

def refuse(name, fn):
    try:
        fn()
    except (ValueError, KeyError):
        passed.append(name)
    else:
        raise AssertionError(name)

for target in p.PARENT:
    with tempfile.TemporaryDirectory() as temp:
        t = pathlib.Path(temp)
        for n in p.PARENT:
            shutil.copyfile(root/n,t/n)
        data = (t/target).read_bytes()
        (t/target).write_bytes(bytes([data[0]^1])+data[1:])
        refuse("changed_"+target,lambda: p.project(t))
refuse("legacy_blob",lambda:p.verify_closed({**files,p.BLOB+p.LEGACY:b"legacy"}))
refuse("missing_layer",lambda:p.verify_closed({k:v for k,v in files.items() if k!=p.BLOB+p.LAYER}))
refuse("changed_blob",lambda:p.verify_closed({**files,p.BLOB+p.CONFIG:b"changed"}))
refuse("wrong_index_size",lambda:p.verify_closed({**files,"index.json":files["index.json"].replace(b'"size":400',b'"size":401')}))
with tempfile.TemporaryDirectory() as temp:
    t = pathlib.Path(temp)
    for n in p.PARENT:
        shutil.copyfile(root/n,t/n)
    (t/"extra").touch()
    refuse("extra_parent_file",lambda:p.project(t))
assert len(passed)==8
print("8/8 negative integrity controls PASS; deterministic exact projection")

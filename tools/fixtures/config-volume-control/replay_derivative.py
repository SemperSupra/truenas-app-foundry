#!/usr/bin/env python3
"""Replay the already-qualified synthetic fixture using the exact imported archive.
Standard public hosted Docker only. No TrueNAS API, registry push or private data.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import run as fixture
import project_docker as projection

PARENT_SHA = "3127c4b2dd9540eb6ee0af89d60166dc97faad4e"
ARCHIVE = "6165946d3bc1315b211ef1bc2f4d93f3cd15d4e88195820914af05a2e29bb1ef"
IMPORT_SHA = "fe1fce6c2c1a2149015d5f13bf33cf36d7a33480e25425ef9b4f04b7e746e8f6"
IMAGE = "sha256:67defdf6ff45d222ad5ed6373fb8dddf3d32c006f96f04dd0d1a3ddde1d95b73"
HELPER_ID = "sha256:cae7b55f7b2669a9faf19fe0fe6ffbc74246b98e133c13fdc322dd03e78244d6"
TAG = "foundry-config-volume-control:afbb5d919a1b4de9"
DIFF = "sha256:a2bfe04968cc743a254a11fb75e52817d0773c29eadc249803773da7aff32e8c"
SOURCE_BLOBS = {"run.py":"6183bf4178f6f4d54e6000d3fbb230f8c923ffb4",
                "probe.go":"c3838802f4fece2dc55347794863957fc29ef66b",
                "project_oci.py":"cd5c30dbe983eff9176eedf50fdfc579c6c0c3f5",
                "project_docker.py":"3c8849dba4caca4b34384a8c1d31f20771fd7da7"}
HERE = Path(__file__).resolve().parent


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def source_check():
    for name, expected in SOURCE_BLOBS.items():
        data = (HERE / name).read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        require(blob == expected, "fixture source drift: " + name)


def bind(parent, transport):
    source_check()
    # Recreate from the exact original bytes; do not rely on claimed import
    # status or a mutable tag. The original source-bound case manifest is data.
    raw, proof = projection.project(parent)
    path = transport / "docker-view" / "probe.docker.tar"
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == len(raw), "transport archive shape")
    require(path.read_bytes() == raw and sha(raw) == ARCHIVE, "transport bytes mismatch")
    saved = transport / "docker-view" / "projection.json"
    require(saved.is_file() and not saved.is_symlink() and saved.stat().st_size < 8192, "projection receipt shape")
    require(json.loads(saved.read_bytes()) == proof, "projection binding mismatch")
    ip = transport / "import.json"
    require(ip.is_file() and not ip.is_symlink() and ip.stat().st_size < 8192, "import receipt shape")
    receipt = ip.read_bytes()
    require(sha(receipt) == IMPORT_SHA, "prior import receipt mismatch")
    rows = json.loads(receipt)["rows"]
    require([(r["format"], r["imported"], r["identity_verified"], r["cleanup"]) for r in rows] ==
            [("original_docker_save",True,True,True),("strict_oci",False,False,True),("closed_docker",True,True,True)],
            "prior comparison mismatch")
    return path


def local_image(ref):
    r = fixture.run("docker","image","inspect",ref,check=False)
    if r.returncode != 0:
        return None
    rows = json.loads(r.stdout)
    require(len(rows) == 1, "image inspect cardinality")
    return rows[0]


def verify_image():
    image = local_image(TAG)
    require(image is not None and image["Id"] == IMAGE and image["RootFS"]["Layers"] == [DIFF], "imported image identity")
    require(image["Config"]["User"] == "65532:65532" and image["Config"]["Entrypoint"] == ["/probe"], "imported runtime identity")
    helper = local_image(fixture.HELPER)
    require(helper is not None and helper["Id"] == HELPER_ID, "helper identity mismatch")


def replay(parent, transport, out):
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "hosted CI only")
    archive = bind(parent,transport)
    out.mkdir(mode=0o700,exist_ok=False)
    report = {"schema":"public.config-volume-imported-effects/v1","classification":"FAIL",
              "source_sha":PARENT_SHA,"archive_sha256":ARCHIVE,"image_id":IMAGE,"helper_id":HELPER_ID,
              "rebuilt":False,"cases":[],"image_observations":[],
              "native_truenas_tested":False,"private_product_tested":False,"provider_admitted":False}
    work = None
    owns_probe = False
    original_inspect = fixture.inspect
    try:
        # Never take ownership of an existing tag or an unrelated image.
        require(local_image(TAG) is None and local_image(IMAGE) is None, "fresh image namespace required")
        fixture.run("docker","pull","--platform","linux/amd64",fixture.HELPER,timeout=180)
        owns_probe = True
        fixture.run("docker","load","-i",str(archive),timeout=90)
        verify_image()
        work = Path(tempfile.mkdtemp(prefix="config-volume-replay-",dir=os.environ["RUNNER_TEMP"]))

        def exact_inspect(cid):
            obj = original_inspect(cid)
            service = obj["Config"]["Labels"]["com.docker.compose.service"]
            expected = {"prepare":HELPER_ID,"probe":IMAGE}.get(service)
            require(expected is not None and obj["Image"] == expected, "actual container image drift")
            report["image_observations"].append({"service":service,"image_id":expected})
            return obj

        fixture.inspect = exact_inspect
        for item in fixture.CASES:
            verify_image()
            report["cases"].append(fixture.case(work,TAG,item))
            verify_image()
        require(len(report["cases"]) == 7, "case inventory")
        report["classification"] = "PUBLIC_IMPORTED_CONTROL_PASS"
    finally:
        fixture.inspect = original_inspect
        removed = False
        if owns_probe:
            # Remove only the preflight-absent expected local image.
            present = local_image(TAG)
            if present is not None and present["Id"] == IMAGE:
                fixture.run("docker","image","rm",TAG,check=False)
            if local_image(IMAGE) is not None:
                fixture.run("docker","image","rm",IMAGE,check=False)
            removed = local_image(TAG) is None and local_image(IMAGE) is None
        if work is not None and not any(work.iterdir()):
            work.rmdir()
        report["local_image_removed"] = removed
        report["owned_workdir_removed"] = work is not None and not work.exists()
        if not removed or not report["owned_workdir_removed"]:
            report["classification"] = "FAIL_CLEANUP"
        fixture.write_json(out/"replay.json",report)
    require(report["classification"] == "PUBLIC_IMPORTED_CONTROL_PASS","imported control not qualified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent",type=Path,required=True)
    parser.add_argument("--transport",type=Path,required=True)
    parser.add_argument("--out",type=Path)
    args = parser.parse_args()
    if args.out is None:
        bind(args.parent,args.transport)
        print("Exact public source/parent/transport binding PASS; no execution")
    else:
        replay(args.parent,args.transport,args.out)


if __name__ == "__main__":
    main()

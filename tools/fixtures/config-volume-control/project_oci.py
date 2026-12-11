#!/usr/bin/env python3
"""One exact public control: project Docker-save into a closed OCI archive.
No extraction of image payload, network, registry publication, or native execution.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile

SOURCE = "3127c4b2dd9540eb6ee0af89d60166dc97faad4e"
PARENT = {"probe-image.tar": (2935296, "c34be023b6d904539da6608425ff92744f7bed1d230f532bc43538269cccf52c"),
          "control.json": (2053, "d7f991ca58cd00fcdd2c4255ccaf657ea9813f854e83feee7a537172887ebe95"),
          "receipt.json": (1435, "579f414acac8b73eec010741083f8174fb8510fa156bf222dd1dc61c84598d6c")}
CONFIG = "67defdf6ff45d222ad5ed6373fb8dddf3d32c006f96f04dd0d1a3ddde1d95b73"
MANIFEST = "80f2ee4f646fe8dcd9fde01ff8a91ce36761c067eb3f46f3c12bc5f764b5c8bf"
LAYER = "a2bfe04968cc743a254a11fb75e52817d0773c29eadc249803773da7aff32e8c"
LEGACY = "12e1698f2decad423540ba20f19d92ca3ea93f73b257867560c698f0fab53ea8"
TAG = "foundry-config-volume-control:afbb5d919a1b4de9"
BLOB = "blobs/sha256/"
KEEP = {"index.json", "oci-layout", BLOB + CONFIG, BLOB + MANIFEST, BLOB + LAYER}
OMIT = {"manifest.json", "repositories", BLOB + LEGACY}
DIRS = {"blobs", "blobs/sha256"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_parent(root):
    require(root.is_dir() and not root.is_symlink(), "parent directory required")
    require({p.name for p in root.iterdir()} == set(PARENT), "parent inventory mismatch")
    result = {}
    for name, (size, digest) in PARENT.items():
        path = root / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size == size, "parent shape mismatch")
        data = path.read_bytes()
        require(sha(data) == digest, "parent digest mismatch")
        result[name] = data
    return result


def archive_files(raw, expected):
    require(len(raw) <= 4 * 1024 * 1024, "archive size limit")
    files = {}
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for member in tar:
            name = member.name
            require(name not in seen, "duplicate tar member")
            seen.add(name)
            if member.isdir():
                require(name in DIRS, "unexpected directory")
                continue
            require(member.isfile() and name in expected, "unexpected archive member")
            require(member.size <= 4 * 1024 * 1024, "member size limit")
            files[name] = tar.extractfile(member).read()
    require(set(files) == expected, "file inventory mismatch")
    return files


def verify_closed(files):
    require(set(files) == KEEP, "OCI closure mismatch")
    for name in KEEP - {"index.json", "oci-layout"}:
        require(sha(files[name]) == name.rsplit("/", 1)[1], "OCI blob digest mismatch")
    require(json.loads(files["oci-layout"]) == {"imageLayoutVersion": "1.0.0"}, "layout version")
    idx = json.loads(files["index.json"])
    manifest = json.loads(files[BLOB + MANIFEST])
    config = json.loads(files[BLOB + CONFIG])
    def descriptor(row, digest, media):
        require(row["digest"] == "sha256:" + digest and row["size"] == len(files[BLOB + digest]) and row["mediaType"] == media, "descriptor mismatch")
    require(idx["schemaVersion"] == 2 and len(idx["manifests"]) == 1, "index shape")
    descriptor(idx["manifests"][0], MANIFEST, "application/vnd.oci.image.manifest.v1+json")
    require(idx["manifests"][0]["annotations"]["org.opencontainers.image.ref.name"] == TAG.split(":")[1], "tag mismatch")
    require(manifest["schemaVersion"] == 2 and len(manifest["layers"]) == 1, "manifest shape")
    descriptor(manifest["config"], CONFIG, "application/vnd.oci.image.config.v1+json")
    descriptor(manifest["layers"][0], LAYER, "application/vnd.oci.image.layer.v1.tar")
    require(config["os"] == "linux" and config["architecture"] == "amd64", "platform mismatch")
    require(config["rootfs"] == {"type": "layers", "diff_ids": ["sha256:" + LAYER]}, "uncompressed layer identity")
    require(config["config"]["User"] == "65532:65532" and config["config"]["Entrypoint"] == ["/probe"], "runtime identity")


def project(root):
    parent = read_parent(root)
    control, receipt = (json.loads(parent[k]) for k in ("control.json", "receipt.json"))
    require(control["source_sha"] == receipt["source_sha"] == SOURCE, "source mismatch")
    require(control["image"]["id"] == "sha256:" + CONFIG and control["image"]["tag"] == TAG, "image mismatch")
    require(receipt["classification"] == "PUBLIC_DOCKER_CONTROL_PASS" and len(receipt["cases"]) == 7 and all(c["expected"] == c["observed"] and c["cleanup"] is True for c in receipt["cases"]), "parent qualification missing")
    files = archive_files(parent["probe-image.tar"], KEEP | OMIT)
    legacy = json.loads(files[BLOB + LEGACY])
    require(sha(files[BLOB + LEGACY]) == LEGACY and legacy["config"]["User"] == "65532:65532" and legacy["config"]["Entrypoint"] == ["/probe"], "legacy identity mismatch")
    docker = json.loads(files["manifest.json"])
    require(len(docker) == 1 and docker[0]["Config"] == BLOB + CONFIG and docker[0]["Layers"] == [BLOB + LAYER] and docker[0]["RepoTags"] == [TAG], "Docker view mismatch")
    require(json.loads(files["repositories"]) == {TAG.split(":")[0]: {TAG.split(":")[1]: LAYER}}, "legacy tag mismatch")
    closed = {name: files[name] for name in KEEP}
    verify_closed(closed)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(DIRS):
            entry = tarfile.TarInfo(name)
            entry.type = tarfile.DIRTYPE
            entry.mode = 0o755
            tar.addfile(entry)
        for name, data in sorted(closed.items()):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o644
            tar.addfile(entry, io.BytesIO(data))
    raw = out.getvalue()
    require(archive_files(raw, KEEP) == closed, "derived bytes differ")
    verify_closed(archive_files(raw, KEEP))
    proof = {"schema": "public.config-volume-oci-projection/v1", "state": "PREPARED_NOT_ADMITTED",
             "parent_artifact": 16509871011, "parent_source": SOURCE,
             "parent_archive_sha256": sha(parent["probe-image.tar"]),
             "parent_control_sha256": sha(parent["control.json"]), "parent_receipt_sha256": sha(parent["receipt.json"]),
             "derived_archive_sha256": sha(raw), "derived_archive_bytes": len(raw),
             "image_id": "sha256:" + CONFIG, "manifest": "sha256:" + MANIFEST, "diff_id": "sha256:" + LAYER,
             "retained_members": {k: sha(v) for k, v in sorted(closed.items())},
             "omitted_docker_compatibility_members": {k: sha(files[k]) for k in sorted(OMIT)},
             "original_preserved": True, "docker_import_tested": False,
             "native_truenas_tested": False, "provider_admitted": False}
    return raw, proof


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--parent", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    raw, proof = project(args.parent)
    args.output.mkdir(mode=0o700, exist_ok=False)
    (args.output / "probe.oci.tar").write_bytes(raw)
    (args.output / "projection.json").write_text(json.dumps(proof, sort_keys=True, indent=2) + "\n")
    print(json.dumps(proof, sort_keys=True))


if __name__ == "__main__":
    main()

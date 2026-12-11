"""Pure mapping of TrueNAS 25.04.2.6 readbacks into BCE retention observations.

Pinned source: truenas/middleware 244b717370fe35fb9eefc3096acfbc25f12b57b6.
pool.dataset.query: plugins/pool_/dataset.py; filesystem.stat/statfs:
plugins/filesystem.py and api/v25_04_2/filesystem.py. No API invocation.
The mounted-session identity is intentionally NOT a ZFS GUID or persistent
cross-boot identity. Missing birth time or mount provenance fails closed.
Neither a self-reported session identifier nor these metadata checks establish
collector independence, admission, or byte identity of the password.
"""
from __future__ import annotations

import hashlib
import json
import math
import stat

import bce_native_consumer as bce
import bce_native_retention as retention

MIDDLEWARE = "244b717370fe35fb9eefc3096acfbc25f12b57b6"
OWNER_PROPERTY = "org.sempersupra:rdte-owner"


def exact_int(value, name, minimum=0):
    bce.require(type(value) is int and value >= minimum, "invalid " + name)
    return value


def positive_time(value):
    bce.require(type(value) in (float, int) and math.isfinite(value) and value > 0,
                "birth time unavailable")
    return value


def identity(parts):
    return "sha256:" + hashlib.sha256(
        json.dumps(parts, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def native_stat(row, path, kind, is_mountpoint):
    bce.require(isinstance(row, dict), "missing stat row")
    bce.require(row.get("realpath") == path and row.get("type") == kind,
                "path or type mismatch")
    bce.require(row.get("is_mountpoint") is is_mountpoint and
                row.get("is_ctldir") is False, "mount boundary mismatch")
    mode = exact_int(row.get("mode"), "mode")
    bce.require((stat.S_ISDIR(mode) if kind == "DIRECTORY" else stat.S_ISREG(mode)),
                "mode/type mismatch")
    return {"dev": exact_int(row.get("dev"), "device"),
            "mount_id": exact_int(row.get("mount_id"), "mount", 1),
            "inode": exact_int(row.get("inode"), "inode", 1),
            "btime": positive_time(row.get("btime"))}


def map_readbacks(*, dataset_rows, root_stat, root_statfs, file_stats,
                  graph_sha256, observed_target, session_identity, observation_id):
    bce.require(observed_target in (bce.TARGET, "TrueNAS-" + bce.TARGET),
                "wrong observed target")
    bce.require(retention.nonempty(session_identity) and
                retention.nonempty(observation_id), "missing observation binding")
    bce.require(isinstance(dataset_rows, list) and len(dataset_rows) == 1 and
                isinstance(dataset_rows[0], dict), "missing or ambiguous dataset")
    ds = dataset_rows[0]
    bce.require(ds.get("id") == bce.DATASET and ds.get("name") == bce.DATASET and
                ds.get("type") == "FILESYSTEM" and ds.get("mountpoint") == bce.MOUNT,
                "dataset name/type/mount drift")
    props = ds.get("user_properties")
    owner = props.get(OWNER_PROPERTY) if isinstance(props, dict) else None
    bce.require(isinstance(owner, dict) and owner.get("value") == bce.OWNER and
                owner.get("source") == "LOCAL", "local ownership marker not observed")
    root = native_stat(root_stat, bce.MOUNT, "DIRECTORY", True)
    bce.require(isinstance(root_statfs, dict) and
                root_statfs.get("fstype") == "zfs" and
                root_statfs.get("source") == bce.DATASET and
                root_statfs.get("dest") == bce.MOUNT and
                retention.nonempty(root_statfs.get("fsid")), "wrong mounted filesystem")
    dataset_identity = identity({"scope": "same_mounted_session_only",
                                 "session": session_identity,
                                 "dataset": bce.DATASET,
                                 "fsid": root_statfs["fsid"], "root": root})
    bce.require(isinstance(file_stats, dict) and
                set(file_stats) == {"password", "graph.json"}, "missing file stats")
    bce.require(isinstance(graph_sha256, str) and bce.SHA256.fullmatch(graph_sha256),
                "graph byte digest required")
    files = {}
    seen = set()
    for name in ("password", "graph.json"):
        row = file_stats[name]
        path = bce.MOUNT + "/" + name
        file_identity = native_stat(row, path, "FILE", False)
        bce.require(all(file_identity[k] == root[k] for k in ("dev", "mount_id")),
                    "foreign file mount")
        bce.require(exact_int(row.get("nlink"), "link count", 1) == 1,
                    "file has unexpected links")
        bce.require(file_identity["inode"] not in seen and
                    file_identity["inode"] != root["inode"], "ambiguous inode")
        seen.add(file_identity["inode"])
        normalized = {"realpath": path, "type": "FILE",
                      "uid": exact_int(row.get("uid"), "uid"),
                      "mode": format(stat.S_IMODE(row["mode"]), "04o"),
                      "acl": row.get("acl"),
                      "size": exact_int(row.get("size"), "size", 1),
                      "native_identity": identity({"dataset": dataset_identity,
                                                   "file": file_identity})}
        if name == "graph.json":
            normalized["sha256"] = graph_sha256
        files[name] = normalized
    observed = {"source_sha": bce.SOURCE, "target_version": bce.TARGET,
                "scope": "public_disposable_kvm_only",
                "session_identity": session_identity,
                "observation_id": observation_id,
                "dataset": {"id": bce.DATASET, "mountpoint": bce.MOUNT,
                            "owner_receipt": owner["value"],
                            "native_identity": dataset_identity}, "files": files}
    retention.normalized_state(observed, graph_sha256)
    return observed

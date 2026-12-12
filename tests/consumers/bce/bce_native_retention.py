"""Source-only BCE retention comparison using the existing native Foundry pattern.

No lifecycle decisions, guest API calls, dataset mutation or authorization. Inputs
are normalized synthetic observations; a future registered collector must bind them
to actual independent native queries. Never retain a password or its digest.
"""
from __future__ import annotations

import bce_native_consumer as bce


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def normalized_state(observed, expected_graph_sha):
    bce.require(isinstance(observed, dict), "missing retained-state observation")
    bce.require(isinstance(expected_graph_sha, str) and
                bce.SHA256.fullmatch(expected_graph_sha), "expected graph digest required")
    bce.require(observed.get("target_version") == bce.TARGET and
                observed.get("scope") == "public_disposable_kvm_only" and
                observed.get("source_sha") == bce.SOURCE, "wrong target/source/scope")
    bce.require(nonempty(observed.get("session_identity")), "missing owned session identity")
    dataset = observed.get("dataset")
    bce.require(isinstance(dataset, dict), "missing dataset observation")
    bce.require(dataset.get("id") == bce.DATASET and dataset.get("mountpoint") == bce.MOUNT and
                dataset.get("owner_receipt") == bce.OWNER and
                nonempty(dataset.get("native_identity")), "unbound dataset identity")
    files = observed.get("files")
    bce.require(isinstance(files, dict) and set(files) == {"password", "graph.json"},
                "missing or unexpected retained files")
    state = {"session_identity": observed["session_identity"],
             "dataset_identity": dataset["native_identity"], "files": {}}
    for name in ("password", "graph.json"):
        row = files[name]
        bce.require(isinstance(row, dict), "missing file observation")
        bce.require(row.get("realpath") == bce.MOUNT + "/" + name and
                    row.get("type") == "FILE", "wrong file path/type")
        bce.require(type(row.get("uid")) is int and row["uid"] == 65532 and
                    row.get("mode") == "0400" and row.get("acl") is False,
                    "file ownership/mode/ACL invalid")
        bce.require(type(row.get("size")) is int and row["size"] > 0 and
                    nonempty(row.get("native_identity")), "missing file identity or size")
        # No password material or password digest in accepted evidence.
        bce.require(set(row) == {"realpath", "type", "uid", "mode", "acl", "size",
                                 "native_identity"} | ({"sha256"} if name == "graph.json" else set()),
                    "unexpected file observation fields")
        if name == "graph.json":
            bce.require(row.get("sha256") == expected_graph_sha, "graph byte digest drift")
        state["files"][name] = dict(row)
    return state


def verify_retained(baseline, observed, expected_graph_sha):
    """Compare independently normalized pre/post state; not a native PASS."""
    before = normalized_state(baseline, expected_graph_sha)
    after = normalized_state(observed, expected_graph_sha)
    bce.require(before == after, "retained dataset or file identity drift")
    bce.require(nonempty(baseline.get("observation_id")) and
                nonempty(observed.get("observation_id")) and
                baseline["observation_id"] != observed["observation_id"],
                "missing distinct observations")
    return {"classification": "RETENTION_CONTRACT_MATCH",
            "native_F2_F6": "NOT_RUN", "side_effects": False}


def verify_cleanup(observed, expected_session):
    """Validate a normalized cleanup envelope only; collector/admission separate."""
    bce.require(isinstance(observed, dict) and nonempty(expected_session),
                "missing cleanup observation/session")
    bce.require(observed.get("session_identity") == expected_session and
                observed.get("target_version") == bce.TARGET and
                observed.get("scope") == "public_disposable_kvm_only" and
                observed.get("source_sha") == bce.SOURCE and
                nonempty(observed.get("observation_id")), "cleanup identity drift")
    for key in ("product_app_absent", "seed_app_absent", "owned_dataset_absent",
                "guest_registry_absent", "owned_forward_absent", "platform_healthy"):
        bce.require(observed.get(key) is True, "missing clean observation: " + key)
    return {"classification": "CLEANUP_CONTRACT_MATCH",
            "native_F2_F6": "NOT_RUN", "side_effects": False}

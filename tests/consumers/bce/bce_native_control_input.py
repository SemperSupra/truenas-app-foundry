"""Consume the exact frozen BCE control and prepare one synthetic seed input.

Source-only, no native connection, filesystem effects, launch or registration.
The existing Foundry Model Compass seeder pattern supplies the pinned public
image. This module never accepts arbitrary graph bytes, paths, or credentials.
An outer reviewed native harness must independently establish ownership,
resource admission, and actual seed/retirement readback before use.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import PurePosixPath
import tarfile
import zipfile

import bce_native_consumer as bce
import bce_native_observer as observer

CONTROL_ZIP_SHA = "dad08f4ab5f05437e099fcff2bc7da5920c7c74d59e741c9fa68bf69bd47c1a4"
PACK_SHA = "fb5370d0f3928bd2ff1a4e156838724f9a03be11b86b280c42fb2ebc6bc32a6d"
CONTROL_SHA = "6cc3bb197a7b9d3632e1f2fffdcdec8811961cdf248e3a9a8cc52a9832502ad0"
GRAPH_SHA = "63cbac6a07c307c5732a69e206e48ecf08c3f101f64585444da7dda1b0250375"
GRAPH_BLOB = "26b8becc73351d9f320b97cac03d465747fe20a6"
SOURCE_ZIP = "9d2e7374aeff10792215f129b816015c6134453ae4ff98817feaa625d1c88b49"
RUNNER_MANIFEST = "sha256:38d6b9068fe7683b9588f9bc89c97545caf63d02c747f370faf61342d2a2dda0"
SEED_APP = "rdte-bce-synthetic-seed"
SEED_IMAGE = "nginx@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10"
SEED_MEMORY = 64 * 1024 * 1024
SEED_PIDS = 32
# Same intentionally public, non-deployable credential as the qualified BCE
# fixture. Never use a real password or include password bytes in receipts.
SYNTHETIC_PASSWORD = "fixture-password-not-for-deployment"
PHASES = ["created", "stopped", "started", "updated", "rolled_back", "deleted", "reinstalled"]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_object(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            bce.require(key not in result, "duplicate JSON member")
            result[key] = value
        return result

    def reject_constant(value):
        raise bce.ContractError("nonfinite JSON value")

    doc = json.loads(raw, object_pairs_hook=pairs, parse_constant=reject_constant)
    bce.require(isinstance(doc, dict), "control object required")
    return doc


def read_control_tar(raw):
    bce.require(type(raw) is bytes and len(raw) == 10240 and sha(raw) == PACK_SHA,
                "frozen control tar identity drift")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = archive.getmembers()
        bce.require([m.name for m in members] == ["control.json", "fixtures/graph.json"],
                    "control member inventory drift")
        for member in members:
            bce.require(member.isfile() and 0 < member.size <= 32768 and member.uid == 0 and
                        member.gid == 0 and member.mtime == 0 and member.mode == 0o444,
                        "unexpected control member metadata")
        control_bytes, graph = (archive.extractfile(m).read() for m in members)
    bce.require(sha(control_bytes) == CONTROL_SHA and sha(graph) == GRAPH_SHA,
                "control member byte identity drift")
    blob = hashlib.sha1(b"blob " + str(len(graph)).encode() + b"\0" + graph).hexdigest()
    bce.require(blob == GRAPH_BLOB, "frozen graph blob drift")
    digest, parsed_graph = observer.graph_expectation(graph)
    bce.require(digest == GRAPH_SHA and parsed_graph.get("snapshot_id") == "synthetic-ui-fixture-only-001",
                "wrong synthetic graph")
    control = strict_object(control_bytes)
    bce.require(control.get("schema") == "bce-frozen-product-control/v1" and
                control.get("classification") == "PREPARED_ONLY" and
                control.get("scope") == "public_synthetic_product_control_only" and
                control.get("source_sha") == bce.SOURCE and
                control.get("native_target_requested") == bce.TARGET and
                control.get("admission") == "HELD" and
                control.get("provider_registered") is False and
                control.get("release_admitted") is False and
                control.get("native_registry_manifest") is None and
                control.get("native_guest_image_pull") == control.get("native_F2_F6") == "NOT_RUN",
                "control authority or target drift")
    expected_archive = {"repository": "mark-e-deyoung/bitmagnet-concept-explorer",
                        "run": 48747679898, "artifact": 16501779123,
                        "zip_sha256": SOURCE_ZIP, "tar_sha256": bce.ARCHIVE_SHA,
                        "image_config_id": bce.IMAGE_ID, "verified_layer_count": 2}
    bce.require(observer.json_identity(control.get("archive")) ==
                observer.json_identity(expected_archive), "frozen image reference drift")
    bce.require(observer.json_identity(control.get("graph")) == observer.json_identity({
        "path": "fixtures/graph.json", "git_blob": GRAPH_BLOB,
        "sha256": GRAPH_SHA, "bytes": len(graph)}), "graph reference drift")
    bce.require(control.get("runner_registry_manifest") == RUNNER_MANIFEST and
                control.get("runner_runtime_phases") == PHASES, "runner evidence drift")
    return control, graph


def read_control_zip(raw):
    bce.require(type(raw) is bytes and 0 < len(raw) <= 32768 and sha(raw) == CONTROL_ZIP_SHA,
                "original control ZIP identity drift")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        rows = archive.infolist()
        bce.require(len(rows) == 2, "control ZIP inventory drift")
        docs = {}
        for row in rows:
            path = PurePosixPath(row.filename)
            bce.require(not row.is_dir() and not path.is_absolute() and ".." not in path.parts and
                        path.name in {"bce-frozen-product-control.tar", "control-receipt.json"} and
                        path.name not in docs and 0 < row.file_size <= 32768,
                        "unexpected control ZIP member")
            docs[path.name] = archive.read(row)
    control, graph = read_control_tar(docs["bce-frozen-product-control.tar"])
    receipt = strict_object(docs["control-receipt.json"])
    bce.require(observer.json_identity(receipt) == observer.json_identity({
        "classification": "PREPARED_ONLY", "source_sha": bce.SOURCE,
        "control_sha256": CONTROL_SHA, "pack_sha256": PACK_SHA, "pack_bytes": 10240,
        "graph_sha256": GRAPH_SHA, "native_F2_F6": "NOT_RUN", "release_admitted": False}),
        "control receipt mismatch")
    return control, graph


def seed_compose(control_zip):
    # Revalidate immutable original bytes; no arbitrary graph/command input.
    _, graph = read_control_zip(control_zip)
    payload = base64.b64encode(graph).decode("ascii")
    # Fixed literal fixture only. Refuse existing files rather than overwriting
    # a previous/ambiguous seed. Outer harness owns any partial-state cleanup.
    shell = (
        "set -eu; umask 077; set -C; "
        "test ! -e /seed/graph.json; test ! -L /seed/graph.json; "
        "test ! -e /seed/password; test ! -L /seed/password; "
        "printf '%s' '" + payload + "' | base64 -d > /seed/graph.json; "
        "printf '%s\\n' '" + SYNTHETIC_PASSWORD + "' > /seed/password; "
        "chmod 0400 /seed/graph.json /seed/password; exec sleep 300"
    )
    return {"services": {"seed": {
        "image": SEED_IMAGE, "user": "65532:65532", "read_only": True,
        "restart": "no", "network_mode": "none",
        "entrypoint": ["/bin/sh", "-ec"], "command": [shell],
        "volumes": [{"type": "bind", "source": bce.MOUNT, "target": "/seed",
                     "read_only": False, "bind": {"create_host_path": False}}],
        "labels": {"org.sempersupra.rdte.owner": bce.OWNER},
        "security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"],
        "pids_limit": SEED_PIDS, "mem_limit": SEED_MEMORY,
    }}}


def prepare(control_zip):
    control, graph = read_control_zip(control_zip)
    compose = seed_compose(control_zip)
    return {
        "classification": "PREPARED_ONLY",
        "native_F2_F6": "NOT_RUN", "provider_registered": False,
        "native_apply_authorized": False, "release_admitted": False,
        "source_sha": control["source_sha"], "control_sha256": CONTROL_SHA,
        "graph_sha256": sha(graph), "target_version": bce.TARGET,
        "seed_app": SEED_APP, "seed_image": SEED_IMAGE,
        "seed_materialization_identity": bce.identity(compose),
        "seed_memory_cap_bytes": SEED_MEMORY, "seed_pids_cap": SEED_PIDS,
        "seed_network": "none", "seed_cleanup_before_product": True,
        "native_ownership_and_admission": "NOT_ESTABLISHED",
    }

"""BCE disposable native consumer contract for the existing Foundry lifecycle.

Pure configuration and verification only. No middleware, network, guest launch,
credential provisioning, storage effects or new lifecycle executor.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import foundry_lifecycle as lifecycle

SOURCE = "cd43ba980721829578eda29e414f7a96618d21e4"
TARGET = "25.04.2.6"
APP = "rdte-bce"
SERVICE = "bitmagnet-concept-explorer"
DATASET = "rdtepool/rdte-bce-state"
MOUNT = "/mnt/" + DATASET
AUTH_FILE = "/run/secrets/bce-auth-password"
GRAPH_FILE = "/opt/bce/research/graph-preview.json"
OWNER = hashlib.sha256((SOURCE + ":" + TARGET + ":" + DATASET + ":synthetic-only").encode()).hexdigest()
IMAGE_ID = "sha256:2733250041752c4998994c232f0663962ae4d87b9a39febfdf166f63954f75d4"
ARCHIVE_SHA = "a4ba3cb249ef7a700b3e8d52ce0c3f9db09d5b0df9ef284c1f52c8d20612326d"
GUEST_REF = re.compile(r"127[.]0[.]0[.]1:15431/bce-guest-fixture@sha256:[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")


class ContractError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ContractError(reason)


def guest_fixture(image_receipt, graph_sha256, generation=1):
    """Lower only a checked synthetic guest image receipt; never grant apply."""
    require(isinstance(image_receipt, dict), "missing image receipt")
    ref = image_receipt.get("guest_ref", "")
    require(isinstance(ref, str) and GUEST_REF.fullmatch(ref), "foreign or mutable guest registry reference")
    require(image_receipt.get("scope") == "public_disposable_kvm_only", "not disposable scope")
    require(image_receipt.get("source_sha") == SOURCE, "source drift")
    require(image_receipt.get("archive_sha256") == ARCHIVE_SHA, "archive drift")
    require(image_receipt.get("image_config_id") == IMAGE_ID, "image config drift")
    require(image_receipt.get("manifest_digest") == ref.split("@")[1], "manifest reference drift")
    require(image_receipt.get("manifest_config_id") == IMAGE_ID, "manifest does not bind archive config")
    require(image_receipt.get("native_image_readback") == "EXACT_IMMUTABLE_DIGEST", "missing independent native image readback")
    require(image_receipt.get("target_version") == TARGET, "wrong target")
    require(image_receipt.get("external_publication") is False, "external publication forbidden")
    require(isinstance(graph_sha256, str) and SHA256.fullmatch(graph_sha256), "graph SHA256 required")
    require(type(generation) is int and generation in (1, 2), "generation outside test range")
    return {"services": {SERVICE: {
        "image": ref,
        "user": "65532:65532",
        "read_only": True,
        "restart": "unless-stopped",
        # Only in the isolated guest, behind a harness-owned runner-loopback forward.
        "ports": ["0.0.0.0:18088:3086"],
        "environment": {
            "BCE_LISTEN": "0.0.0.0:3086",
            "BCE_AUTH_USER": "fixture-user",
            "BCE_AUTH_PASSWORD_FILE": AUTH_FILE,
            "BCE_CPE_GRAPH_FILE": GRAPH_FILE,
            "BCE_CPE_GRAPH_SHA256": graph_sha256,
            "RDTE_GENERATION": str(generation),
        },
        "volumes": [
            {"type": "bind", "source": MOUNT + "/password", "target": AUTH_FILE, "read_only": True},
            {"type": "bind", "source": MOUNT + "/graph.json", "target": GRAPH_FILE, "read_only": True},
        ],
        "labels": {"org.sempersupra.rdte.owner": OWNER},
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "pids_limit": 64,
        "mem_limit": 268435456,
    }}}


def identity(compose):
    return "sha256:" + lifecycle.target.canonical_sha256(compose)


def observed_config_matches(compose, actual):
    """Require the independent observed service configuration to match our bounded fixture."""
    require(isinstance(compose, dict) and isinstance(actual, dict), "missing normalized config")
    # Python structural equality conflates booleans and numbers (True == 1).
    # Compare canonical JSON representations to preserve the observed JSON types.
    try:
        expected_json = json.dumps(compose, sort_keys=True, separators=(",", ":"), allow_nan=False)
        actual_json = json.dumps(actual, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("non-JSON normalized config") from exc
    require(actual_json == expected_json, "native config or fixture scope drift")
    return identity(actual)


def desired(compose):
    return {"app_name": APP, "materialization_identity": identity(compose)}


def intent(compose, operation, token=None):
    value = {"schema": lifecycle.SCHEMA, "operation": operation,
             "adapter": "foundry-custom", **desired(compose)}
    if operation in ("ENSURE_ABSENT", "REINSTALL"):
        value["delete_policy"] = "retain-data"
    if token is not None:
        value["operation_token"] = token
    return value


def plan_only(observed, compose, operation, registry, token=None):
    """Delegate decisions to the existing planners; outer native authority stays HELD."""
    require(isinstance(observed, dict), "missing normalized observation")
    for key in ("system", "app", "ownership", "operation", "capabilities"):
        require(isinstance(observed.get(key), dict), "missing normalized " + key)
    require(observed["system"].get("version") in (TARGET, "TrueNAS-" + TARGET), "wrong exact target")
    app = observed["app"]
    require(type(app.get("present")) is bool, "unknown App presence")
    require(not app["present"] or app.get("name") == APP, "foreign App name")
    require(observed["operation"].get("state") == "stable", "ambiguous prior operation")
    if operation == "MATERIALIZE":
        decision = lifecycle.target.plan(observed, desired(compose), registry)
    else:
        decision = lifecycle.plan(observed, intent(compose, operation, token), registry)
    return {"classification": "PREPARED_ONLY", "native_apply_authorized": False,
            "native_F2_F6": "NOT_RUN", "production_authorized": False,
            "generic_decision": decision}


def verify_http_evidence(observation, graph_sha256, expected_graph_identity):
    """Check normalized independent synthetic API evidence, never self-assert native PASS."""
    require(isinstance(observation, dict), "missing HTTP observation")
    require(isinstance(graph_sha256, str) and SHA256.fullmatch(graph_sha256), "expected graph SHA256 required")
    require(isinstance(expected_graph_identity, str) and bool(expected_graph_identity.strip()),
            "expected graph identity required")
    for key, expected, reason in (
        ("health_status", 200, "missing healthy endpoint"),
        ("unauthenticated_status", 401, "anonymous access not rejected"),
        ("wrong_password_status", 401, "incorrect password not rejected"),
        ("authenticated_status", 200, "authenticated graph unavailable"),
    ):
        status = observation.get(key)
        require(type(status) is int and status == expected, reason)
    require(observation.get("authority_status") == "pinned-preview-not-normative", "authority promotion")
    require(observation.get("graph_sha256") == graph_sha256, "retained graph file digest drift")
    require(observation.get("graph_identity") == expected_graph_identity, "retained graph API content drift")
    uid = observation.get("file_secret_uid")
    require(type(uid) is int and uid == 65532 and observation.get("file_secret_mode") == "0400", "insecure secret")
    require(observation.get("product_mounts_read_only") is True, "mutable product mount")
    require(observation.get("external_engine_configured") is False, "external research not disabled")
    return {"classification": "OBSERVATION_CONTRACT_MATCH", "native_F2_F6": "NOT_RUN"}

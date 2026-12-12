"""Non-actuating BCE consumer of attempt-bound external runtime evidence.

The shared AD/Evidence Service custodian supplies the expected occurrence,
clock domain and capture index. Mirrors the existing AD partial-join pattern;
does not implement a second index, collector, controller or authorization
service. All inputs are minimized read-only observations, never raw inspect
output. Byte/identity agreement is not attestation of capture origin.
"""
from __future__ import annotations

import hashlib
import json
import re

import bce_native_consumer as bce
import bce_native_observer as observer
import bce_native_retention as retention

MAX_BYTES = 65536
MAX_WINDOW_NS = 120 * 10**9
SHA = re.compile(r"[0-9a-f]{64}")
ROLES = ("product_phase", "runtime_witness")
IDENTITIES = ("attempt_sha256", "clock_domain_sha256", "manifest_sha256",
              "guest_identity_sha256", "boot_identity_sha256", "pool_identity_sha256")


def valid_hash(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None and value != "0"*64


def valid_identity(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and bool(value.strip())


def strict_object(raw):
    bce.require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "invalid minimized payload size")
    def unique(items):
        result = {}
        for key, value in items:
            bce.require(key not in result, "duplicate JSON key")
            result[key] = value
        return result
    def reject_constant(value):
        raise bce.ContractError("nonfinite JSON value")
    try:
        doc = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
        # Reject overflow to infinity and unsupported values.
        observer.json_identity(doc)
    except (ValueError, UnicodeError, RecursionError):
        raise bce.ContractError("invalid minimized JSON") from None
    bce.require(type(doc) is dict, "minimized object required")
    return doc


def capture(role, index, payload, expected):
    row = index[role]
    bce.require(type(row) is dict and set(row) == {
        "role", "attempt_sha256", "clock_domain_sha256", "producer_git_blob",
        "payload_sha256", "started_monotonic_ns", "finished_monotonic_ns"},
        "capture index shape")
    bce.require(row["role"] == role and
                row["attempt_sha256"] == expected["attempt_sha256"] and
                row["clock_domain_sha256"] == expected["clock_domain_sha256"] and
                row["producer_git_blob"] == expected["producer_git_blobs"][role],
                "capture identity mismatch")
    start, end = row["started_monotonic_ns"], row["finished_monotonic_ns"]
    bce.require(type(start) is int and type(end) is int and
                expected["started_monotonic_ns"] <= start < end <= expected["finished_monotonic_ns"],
                "capture interval mismatch")
    raw = payload[role]
    bce.require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES and
                hashlib.sha256(raw).hexdigest() == row["payload_sha256"], "capture byte mismatch")
    return strict_object(raw)


def correlate(expected, index, payload):
    """Return consistency/UNKNOWN only. Never grants authority or native PASS."""
    bce.require(type(expected) is dict and set(expected) == set(IDENTITIES) | {
        "source_sha", "target_version", "session_identity", "phase", "observation_id",
        "graph_sha256", "started_monotonic_ns", "finished_monotonic_ns", "producer_git_blobs"},
        "external expected occurrence required")
    bce.require(all(valid_hash(expected[k]) for k in IDENTITIES + ("graph_sha256",)) and
                expected["source_sha"] == bce.SOURCE and expected["target_version"] == bce.TARGET and
                isinstance(expected["phase"], str) and expected["phase"] in observer.PHASES and
                all(valid_identity(expected[k])
                    for k in ("session_identity", "observation_id")), "occurrence mismatch")
    start, finish = expected["started_monotonic_ns"], expected["finished_monotonic_ns"]
    bce.require(type(start) is int and type(finish) is int and
                start >= 0 and 0 < finish-start <= MAX_WINDOW_NS, "occurrence interval mismatch")
    producers = expected["producer_git_blobs"]
    bce.require(type(producers) is dict and set(producers) == set(ROLES) and
                all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}",v)
                    and v != "0"*40 for v in producers.values()) and
                len(set(producers.values())) == 2, "independent producer bindings required")
    bce.require(type(index) is dict and type(payload) is dict and
                set(index) == set(payload) and set(payload) <= set(ROLES) and
                "product_phase" in payload, "invalid capture inventory")
    product = capture("product_phase",index,payload,expected)
    state, _ = observer.PHASES[expected["phase"]]
    bce.require(product.get("phase") == expected["phase"] and product.get("native_F2_F6") == "NOT_RUN"
                and product.get("apply_authorized") is False, "product scope mismatch")
    retained = product.get("retained")
    retention.normalized_state(retained, expected["graph_sha256"])
    bce.require(retained.get("session_identity") == expected["session_identity"] and
                retained.get("observation_id") == expected["observation_id"], "product occurrence drift")
    observed = product.get("native_api_readback")
    bce.require(type(observed) is dict and observed.get("state") == state and
                observed.get("present") is (state != "ABSENT") and
                type(observed.get("active_workloads")) is int and
                observed["active_workloads"] == int(state == "RUNNING"),
                "product workload state drift")
    out = {"schema": "bce-runtime-observation-projection/v1",
           "classification": "INDEPENDENT_RUNTIME_WITNESS_REQUIRED",
           "phase": expected["phase"], "workload_state": state,
           "attempt_sha256": expected["attempt_sha256"],
           "observation_id": expected["observation_id"],
           "product_payload_sha256": index["product_phase"]["payload_sha256"],
           "runtime_witness_payload_sha256": None, "runtime_properties": "UNKNOWN",
           "workload_retirement": "UNKNOWN",
           "source_custody_attested": False, "native_execution_proven": False,
           "resource_admission_inferred": False, "native_launch_authorized": False,
           "mutation_authorized": False, "native_F2_F6": "NOT_RUN", "release_admitted": False}
    if "runtime_witness" not in payload:
        validate_projection(out)
        return out
    witness = capture("runtime_witness",index,payload,expected)
    # Independent runtime observation overlaps the same product phase, not a
    # later boot or a previous attempt. Outer custodian owns clock conversion.
    a,b = index["product_phase"],index["runtime_witness"]
    bce.require(max(a["started_monotonic_ns"],b["started_monotonic_ns"]) <
                min(a["finished_monotonic_ns"],b["finished_monotonic_ns"]),
                "nonoverlapping observation intervals")
    bce.require(a["payload_sha256"] != b["payload_sha256"], "duplicated capture")
    required = set(IDENTITIES) | {"schema","source_sha","target_version","session_identity",
        "phase","observation_id","workload_state","container_id","actual_image_id",
        "runtime_user","readonly_rootfs","actual_readonly_mounts","memory_limit_bytes",
        "pids_limit","running_workload_count","raw_runtime_retained"}
    bce.require(set(witness) == required and witness["schema"] == "bce-minimized-runtime-witness/v1"
                and all(witness[k] == expected[k] for k in IDENTITIES + (
                    "source_sha","target_version","session_identity","phase","observation_id"))
                and witness["workload_state"] == state and witness["raw_runtime_retained"] is False
                and type(witness["running_workload_count"]) is int
                and witness["running_workload_count"] == int(state == "RUNNING"),
                "runtime witness scope mismatch")
    props = ("container_id","actual_image_id","runtime_user","readonly_rootfs",
             "actual_readonly_mounts","memory_limit_bytes","pids_limit")
    if state == "RUNNING":
        bce.require(valid_hash(observed.get("container_id")) and
                    witness["container_id"] == observed["container_id"] and
                    observed.get("image_inventory_id") == bce.IMAGE_ID and
                    witness["actual_image_id"] == bce.IMAGE_ID and
                    witness["runtime_user"] == "65532:65532" and
                    witness["readonly_rootfs"] is True and witness["actual_readonly_mounts"] is True and
                    type(witness["memory_limit_bytes"]) is int and witness["memory_limit_bytes"] == 268435456 and
                    type(witness["pids_limit"]) is int and witness["pids_limit"] == 64,
                    "independent realized runtime mismatch")
        out["runtime_properties"] = "MATCHED_MINIMIZED_WITNESS"
    else:
        bce.require(all(witness[k] is None for k in props),
                    "absent running workload cannot attest runtime properties")
        out["runtime_properties"] = "NO_RUNNING_WORKLOAD_REPORTED"
    out.update(classification="PARTIAL_EVIDENCE_CONSISTENT_NOT_ADMITTED",
               runtime_witness_payload_sha256=b["payload_sha256"])
    # No running workload is not proof of container/dataset/guest retirement.
    validate_projection(out)
    return out


PROJECTION_FLAGS = ("source_custody_attested", "native_execution_proven",
                    "resource_admission_inferred", "native_launch_authorized",
                    "mutation_authorized", "release_admitted")
PROJECTION_FIELDS = set(PROJECTION_FLAGS) | {
    "schema", "classification", "phase", "workload_state", "attempt_sha256",
    "observation_id", "product_payload_sha256", "runtime_witness_payload_sha256",
    "runtime_properties", "workload_retirement", "native_F2_F6",
}


def validate_projection(receipt):
    """Guard the external/retained receipt boundary before rendering any view.

    Consistency only: no signature, provenance, independent effect or admission
    inferred from a well-formed retained receipt.
    """
    bce.require(type(receipt) is dict and set(receipt) == PROJECTION_FIELDS,
                "projection receipt shape")
    bce.require(receipt["schema"] == "bce-runtime-observation-projection/v1" and
                all(receipt[k] is False for k in PROJECTION_FLAGS) and
                receipt["native_F2_F6"] == "NOT_RUN" and
                receipt["workload_retirement"] == "UNKNOWN", "non-authorizing projection required")
    phase = receipt["phase"]
    bce.require(isinstance(phase, str) and phase in observer.PHASES and
                receipt["workload_state"] == observer.PHASES[phase][0],
                "projection phase/state mismatch")
    bce.require(valid_hash(receipt["attempt_sha256"]) and
                valid_hash(receipt["product_payload_sha256"]) and
                valid_identity(receipt["observation_id"]), "projection identity mismatch")
    classification = receipt["classification"]
    witness = receipt["runtime_witness_payload_sha256"]
    runtime = receipt["runtime_properties"]
    if classification == "INDEPENDENT_RUNTIME_WITNESS_REQUIRED":
        bce.require(witness is None and runtime == "UNKNOWN",
                    "missing witness projection mismatch")
    elif classification == "PARTIAL_EVIDENCE_CONSISTENT_NOT_ADMITTED":
        expected = ("MATCHED_MINIMIZED_WITNESS" if receipt["workload_state"] == "RUNNING"
                    else "NO_RUNNING_WORKLOAD_REPORTED")
        bce.require(valid_hash(witness) and witness != receipt["product_payload_sha256"] and
                    runtime == expected, "joined witness projection mismatch")
    else:
        raise bce.ContractError("unknown projection classification")


def project_views(receipt):
    """Three views of one validated immutable result; no actions or credentials."""
    validate_projection(receipt)
    text = ("Runtime witness consistent; native admission not established."
            if receipt["classification"] == "PARTIAL_EVIDENCE_CONSISTENT_NOT_ADMITTED"
            else "Independent runtime witness missing; runtime properties unknown.")
    return {"human": {"summary":text,"phase":receipt["phase"],"state":receipt["workload_state"],
                      "runtime":receipt["runtime_properties"],"retirement":receipt["workload_retirement"]},
            "automation": dict(receipt),
            "agent": {"state":receipt["classification"],"phase":receipt["phase"],
                      "runtime":receipt["runtime_properties"],"retirement":receipt["workload_retirement"],
                      "evidence":[x for x in (receipt["product_payload_sha256"],
                          receipt["runtime_witness_payload_sha256"]) if x is not None],
                      "allowed_effects":[]}}

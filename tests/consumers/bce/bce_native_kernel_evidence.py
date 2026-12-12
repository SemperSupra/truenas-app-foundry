"""Optional independent kernel plane for the existing BCE runtime evidence join.

R090 hosted process/cgroup observations earned this *candidate* guest witness
shape. The historical hosted receipt is not a native witness and cannot be
promoted by this consumer. The outer shared custodian must supply independently
bound guest/boot/pool/process/source/clock identities and authentic capture.
No procfs access, privilege, effect, collector, admission or retirement claim.
"""
from __future__ import annotations

import copy
import re

import bce_native_consumer as bce
import bce_native_runtime_evidence as runtime
import bce_native_observer as observer

KERNEL = "kernel_witness"
ROLES = (*runtime.ROLES, KERNEL)
SCOPE = "disposable_native_guest_kernel_minimized"
SCHEMA = "bce-kernel-observation-join/v1"
METRICS = ("sample_count", "effective_memory_limit_bytes", "effective_pids_limit",
           "maximum_sample_current_bytes", "maximum_observed_lifetime_peak_bytes",
           "maximum_sample_pids")
SECURITY = ("effective_no_new_privileges", "effective_capabilities_zero",
            "kernel_rootfs_readonly", "kernel_bind_mounts_readonly_and_source_match")
BINDINGS = (*runtime.IDENTITIES, "source_sha", "target_version", "session_identity",
            "phase", "observation_id", "process_incarnation_sha256")
FLAGS = ("source_custody_attested", "native_execution_proven",
         "resource_admission_inferred", "native_launch_authorized",
         "mutation_authorized", "release_admitted")


def digest(value):
    return runtime.valid_hash(value)


def metric_check(row):
    bce.require(type(row) is dict and set(row) == set(METRICS) and
                all(type(row[k]) is int for k in METRICS),
                "kernel measurement shape")
    bce.require(1 <= row["sample_count"] <= 64 and
                row["effective_memory_limit_bytes"] == 268435456 and
                row["effective_pids_limit"] == 64 and
                0 < row["maximum_sample_current_bytes"] <=
                row["maximum_observed_lifetime_peak_bytes"] <=
                row["effective_memory_limit_bytes"] and
                0 < row["maximum_sample_pids"] <= row["effective_pids_limit"],
                "kernel measurement bounds")


def correlate(expected, index, payload):
    """Reuse the two-plane join; add an independently indexed third capture.

    The expected occurrence is external, not derived from the witness itself.
    Even a complete consistent packet is not an authenticated native capture.
    """
    base_keys = set(runtime.IDENTITIES) | {
        "source_sha", "target_version", "session_identity", "phase",
        "observation_id", "graph_sha256", "started_monotonic_ns",
        "finished_monotonic_ns", "producer_git_blobs"}
    bce.require(type(expected) is dict and set(expected) == base_keys |
                {"kernel_scope", "process_incarnation_sha256"} and
                expected["kernel_scope"] == SCOPE, "external guest kernel binding required")
    producers = expected["producer_git_blobs"]
    bce.require(type(producers) is dict and set(producers) == set(ROLES) and
                all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}",v)
                    and v != "0"*40 for v in producers.values()) and
                len(set(producers.values())) == 3, "distinct kernel producer required")
    bce.require(type(index) is dict and type(payload) is dict and
                set(index) == set(payload) and set(payload) <= set(ROLES) and
                "product_phase" in payload, "kernel capture inventory")
    base_expected = {k:expected[k] for k in base_keys}
    base_expected["producer_git_blobs"] = {k:producers[k] for k in runtime.ROLES}
    base = runtime.correlate(base_expected,
        {k:v for k,v in index.items() if k != KERNEL},
        {k:v for k,v in payload.items() if k != KERNEL})
    running = base["workload_state"] == "RUNNING"
    inc = expected["process_incarnation_sha256"]
    bce.require(digest(inc) if running else inc is None, "external process incarnation required")
    result = {"schema":SCHEMA, "runtime":base, "kernel_status":"UNKNOWN",
              "kernel_payload_sha256":None, "process_incarnation_sha256":None,
              "kernel_measurements":None, "native_guest_budget":"UNKNOWN",
              "workload_retirement":"UNKNOWN", "native_F2_F6":"NOT_RUN",
              **dict.fromkeys(FLAGS,False)}
    if KERNEL not in payload:
        return result
    bce.require(running and "runtime_witness" in payload, "running kernel capture requires both prior planes")
    witness = runtime.capture(KERNEL,index,payload,expected)
    required = set(BINDINGS) | set(METRICS) | set(SECURITY) | {
        "schema","kernel_scope","container_id","actual_image_id","effective_uid_gid",
        "dataset_identity","graph_file_identity","password_file_identity",
        "capture_started_monotonic_ns","capture_finished_monotonic_ns","raw_procfs_retained"}
    bce.require(set(witness) == required and
                witness["schema"] == "bce-minimized-guest-kernel-witness/v1" and
                witness["kernel_scope"] == SCOPE and
                all(witness[k] == expected[k] for k in BINDINGS) and
                witness["raw_procfs_retained"] is False, "kernel occurrence/scope mismatch")
    rows = [index[k] for k in ROLES]
    bce.require(max(r["started_monotonic_ns"] for r in rows) <
                min(r["finished_monotonic_ns"] for r in rows) and
                len({r["payload_sha256"] for r in rows}) == 3 and
                type(witness["capture_started_monotonic_ns"]) is int and
                type(witness["capture_finished_monotonic_ns"]) is int and
                witness["capture_started_monotonic_ns"] == index[KERNEL]["started_monotonic_ns"] and
                witness["capture_finished_monotonic_ns"] == index[KERNEL]["finished_monotonic_ns"],
                "kernel capture overlap or interval mismatch")
    product = runtime.strict_object(payload["product_phase"])
    independent = runtime.strict_object(payload["runtime_witness"])
    retained = product["retained"]
    bce.require(digest(witness["container_id"]) and
                witness["container_id"] == product["native_api_readback"]["container_id"] ==
                independent["container_id"] and
                witness["actual_image_id"] == bce.IMAGE_ID == independent["actual_image_id"] and
                witness["dataset_identity"] == retained["dataset"]["native_identity"] and
                witness["graph_file_identity"] == retained["files"]["graph.json"]["native_identity"] and
                witness["password_file_identity"] == retained["files"]["password"]["native_identity"] and
                witness["effective_uid_gid"] == "65532:65532" and
                all(witness[k] is True for k in SECURITY),
                "kernel runtime/storage/security mismatch")
    metrics = {k:witness[k] for k in METRICS}
    metric_check(metrics)
    bce.require(metrics["effective_memory_limit_bytes"] == independent["memory_limit_bytes"] and
                metrics["effective_pids_limit"] == independent["pids_limit"],
                "kernel/runtime effective limit disagreement")
    result.update(kernel_status="KERNEL_CAPTURE_CONSISTENT_NOT_ADMITTED",
                  kernel_payload_sha256=index[KERNEL]["payload_sha256"],
                  process_incarnation_sha256=inc,kernel_measurements=metrics)
    validate_projection(result)
    return result


def validate_projection(row):
    bce.require(type(row) is dict and set(row) == set(FLAGS) | {
        "schema","runtime","kernel_status","kernel_payload_sha256",
        "process_incarnation_sha256","kernel_measurements","native_guest_budget",
        "workload_retirement","native_F2_F6"} and row["schema"] == SCHEMA and
        all(row[k] is False for k in FLAGS) and row["native_guest_budget"] == "UNKNOWN" and
        row["workload_retirement"] == "UNKNOWN" and row["native_F2_F6"] == "NOT_RUN",
        "non-authorizing kernel projection required")
    base = row["runtime"]
    runtime.validate_projection(base)
    if row["kernel_status"] == "UNKNOWN":
        bce.require(all(row[k] is None for k in ("kernel_payload_sha256",
                    "process_incarnation_sha256","kernel_measurements")),
                    "unknown kernel fields inconsistent")
    else:
        bce.require(row["kernel_status"] == "KERNEL_CAPTURE_CONSISTENT_NOT_ADMITTED" and
                    base["workload_state"] == "RUNNING" and
                    base["runtime_properties"] == "MATCHED_MINIMIZED_WITNESS" and
                    digest(row["kernel_payload_sha256"]) and
                    row["kernel_payload_sha256"] not in (base["product_payload_sha256"],
                                                          base["runtime_witness_payload_sha256"]) and
                    digest(row["process_incarnation_sha256"]), "kernel projection mismatch")
        metric_check(row["kernel_measurements"])


def project_views(row):
    validate_projection(row)
    result = runtime.project_views(row["runtime"])
    fields = {"kernel_status":row["kernel_status"],"native_guest_budget":"UNKNOWN",
              "workload_retirement":"UNKNOWN","kernel_measurements":row["kernel_measurements"]}
    result["human"].update(copy.deepcopy(fields))
    result["agent"].update(copy.deepcopy(fields))
    if row["kernel_payload_sha256"] is not None:
        result["agent"]["evidence"].append(row["kernel_payload_sha256"])
    result["automation"] = copy.deepcopy(row)
    return result

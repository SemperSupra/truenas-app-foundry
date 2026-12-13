"""Bind existing BCE lifecycle decisions to exact native API method shapes.

Uses the same ordered fixture sequence and the pinned TrueNAS readback adapter.
No transport, credentials, operational registry, native entrypoint or admission.
The only callable execution route in this candidate is source-fixture testing.
The fixed method binding is reusable by the reviewed outer native harness after
its independent lease/ownership/runtime witness and resource gates are wired.
"""
from __future__ import annotations

import copy
import bce_native_consumer as bce
import bce_native_observer as observer
import bce_native_ordered as ordered
import bce_native_provider_readback as readback
import bce_native_retention as retention
import bce_native_job_readback as job_readback

SCOPE = "source_native_api_fixture_only"
METHODS = {"CREATE": "app.create", "UPDATE": "app.update",
           "STOP": "app.stop", "START": "app.start",
           "DELETE_FOR_REINSTALL": "app.delete"}
GRAPH_SHA = "63cbac6a07c307c5732a69e206e48ecf08c3f101f64585444da7dda1b0250375"


def binding(decision, snapshot, compose, registry):
    """Replan against the supplied fresh observation; only fixed BCE actions."""
    bce.require(isinstance(decision, dict) and isinstance(decision.get("action"), str) and
                decision["action"] in METHODS,
                "no admitted method binding")
    action = decision["action"]
    operation = {"CREATE": "MATERIALIZE", "UPDATE": "MATERIALIZE",
                 "STOP": "ENSURE_STOPPED", "START": "ENSURE_RUNNING",
                 "DELETE_FOR_REINSTALL": "REINSTALL"}[action]
    token = ordered.TOKEN if operation == "REINSTALL" else None
    expected = bce.plan_only(snapshot, compose, operation, registry, token)["generic_decision"]
    bce.require(job_readback.same(expected, decision) and expected["status"] == "READY",
                "generic plan or observation changed before apply")
    bce.require(decision.get("app_name") == bce.APP and
                decision.get("materialization_identity") == bce.identity(compose),
                "method target or configuration drift")
    method = METHODS[action]
    bce.require(method in snapshot["capabilities"]["methods"],
                "method no longer observed")
    if operation != "MATERIALIZE":
        bce.require(decision.get("required_method") == method,
                    "generic lifecycle method drift")
    if action == "CREATE":
        params = [{"app_name": bce.APP, "custom_app": True,
                   "custom_compose_config": copy.deepcopy(compose)}]
    elif action == "UPDATE":
        params = [bce.APP, {"custom_compose_config": copy.deepcopy(compose)}]
    elif action == "DELETE_FOR_REINSTALL":
        bce.require(decision.get("delete_policy") == "retain-data" and
                    decision.get("preconditions", {}).get("delete_owned_storage_allowed") is False,
                    "retain-data policy drift")
        params = [bce.APP, {"remove_images": False, "remove_ix_volumes": False,
                            "force_remove_ix_volumes": False, "force_remove_custom_app": False}]
    else:
        params = [bce.APP]
    return method, params


def run_api_fixture(*, call, fetch_download, wait_job, get, operation_observation,
                    witness, image_receipt, expected_graph, session_identity, scope):
    """Compatibility entrypoint for the original combined fixture callbacks."""
    return run_split_api_fixture(call=call, fetch_download=fetch_download,
            wait_job=wait_job, get=get, submit_lifecycle=call,
            observe_lifecycle_job=wait_job, operation_observation=operation_observation,
            witness=witness, image_receipt=image_receipt, expected_graph=expected_graph,
            session_identity=session_identity, scope=scope)


def run_split_api_fixture(*, call, fetch_download, wait_job, get,
                          submit_lifecycle, observe_lifecycle_job,
                          operation_observation, witness, image_receipt,
                          expected_graph, session_identity, scope):
    """Compose the scoped observer with separate fixed fixture effect callbacks.

    This is still a fixture-only integration. Native authority, authenticated
    guest binding, durable occurrence fencing and independent custody are
    responsibilities of the existing outer executor, not these callbacks.
    """
    bce.require(scope == SCOPE, "native execution remains held")
    bce.require(all(callable(cb) for cb in (call, fetch_download, wait_job, get,
                    submit_lifecycle, observe_lifecycle_job,
                    operation_observation, witness)), "missing fixture callback")
    digest, _ = observer.graph_expectation(expected_graph)
    registry = bce.lifecycle.target.load_registry(bce.ROOT / ".foundry/truenas-target-tracks.json")
    configs = {g: bce.guest_fixture(image_receipt, digest, g) for g in (1, 2)}
    current = {}
    submitted = set()

    def sample(phase, baseline, observation_id):
        result = readback.collect_native_phase(
            call, fetch_download, wait_job, get, operation_observation,
            phase=phase, image_receipt=image_receipt, expected_graph=expected_graph,
            session_identity=session_identity, observation_id=observation_id,
            baseline=baseline)
        native = result["native_api_readback"]
        proof = witness(phase, native)
        bce.require(isinstance(proof, dict) and proof.get("scope") == SCOPE and
                    proof.get("session_identity") == session_identity and
                    proof.get("app") == bce.APP and proof.get("dataset") == bce.DATASET and
                    proof.get("dataset_identity") == result["retained"]["dataset"]["native_identity"] and
                    proof.get("exclusive_fixture") is True and
                    proof.get("app_ownership") == ("owned" if native["present"] else "absent"),
                    "external fixture ownership witness missing or mismatched")
        if native["state"] == "RUNNING":
            bce.require(proof.get("container_id") == native["container_id"] and
                        proof.get("actual_image_id") == bce.IMAGE_ID and
                        proof.get("readonly_rootfs") is True and
                        proof.get("runtime_user") == "65532:65532" and
                        proof.get("actual_readonly_mounts") is True,
                        "independent runtime fixture witness missing")
        snapshot = copy.deepcopy(result["planner_observation"])
        snapshot["ownership"]["state"] = proof["app_ownership"]
        return result, snapshot

    def phase_source(phase, baseline, observation_id):
        result, snapshot = sample(phase, baseline, observation_id)
        current.update(phase=phase, baseline=result["retained"] if baseline is None else baseline,
                       retained=copy.deepcopy(result["retained"]),
                       workload=copy.deepcopy(result["native_api_readback"]),
                       snapshot=copy.deepcopy(snapshot))
        return result, snapshot

    def apply(decision, compose):
        # Re-read native-shaped evidence before every simulated method. A new
        # observation ID is used, but the semantic planner snapshot must agree.
        bce.require(compose in configs.values(), "unexpected fixture configuration")
        fresh_result, fresh = sample(current["phase"], None if current["phase"] == "seeded" else current["baseline"],
                          "bce-preapply-" + str(len(submitted)))
        retention.verify_retained(current["retained"], fresh_result["retained"], digest)
        bce.require(fresh_result["native_api_readback"] == current["workload"] and
                    fresh == current["snapshot"], "pre-apply observation drift")
        method, params = binding(decision, fresh, compose, registry)
        try:
            jid = submit_lifecycle(method, copy.deepcopy(params))
        except Exception:
            raise bce.ContractError("fixture submission outcome unknown; reconcile, no retry") from None
        bce.require(type(jid) is int and jid > 0 and jid not in submitted,
                    "ambiguous or duplicate submitted job")
        submitted.add(jid)
        try:
            row = observe_lifecycle_job(jid)
            job_readback.verify_lifecycle_job(row, jid, method, params)
        except Exception:
            raise bce.ContractError("native-shaped apply job not independently reconciled; no retry") from None
        return "FIXTURE_APPLIED"

    result = ordered._run_ordered_fixture(phase_source=phase_source, apply=apply,
                                          image_receipt=image_receipt, expected_graph=expected_graph)
    result["classification"] = "NATIVE_API_SHAPED_FIXTURE_INTEGRATION_MATCH"
    result["submitted_fixture_jobs"] = len(submitted)
    result["provider_registered"] = False
    return result

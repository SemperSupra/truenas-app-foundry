"""Ordered BCE product qualification recipe using existing Foundry planners.

Source-fixture integration only. The caller supplies existing harness-style
observation/apply callbacks. No middleware connection, credential, shell,
native provider registration, guest allocation or production authority.
Native execution must be bound by the reviewed outer harness; this fixture
driver is deliberately not a registered native provider or standalone CLI.
"""
from __future__ import annotations

import bce_native_consumer as bce
import bce_native_observer as observer

lifecycle = bce.lifecycle
SCOPE = "source_fixture_only"
TOKEN = "bce-synthetic-reinstall-1"


def run_fixture(*, call, read_graph, get, control, apply, image_receipt,
                expected_graph, session_identity, scope):
    bce.require(scope == SCOPE, "only source fixture execution is permitted")

    def phase_source(phase, baseline, observation_id):
        result = observer.collect_phase(
            call, read_graph, get, phase=phase, image_receipt=image_receipt,
            expected_graph=expected_graph, session_identity=session_identity,
            observation_id=observation_id, baseline=baseline)
        return result, control()

    return _run_ordered_fixture(phase_source=phase_source, apply=apply,
                                image_receipt=image_receipt, expected_graph=expected_graph)


def _run_ordered_fixture(*, phase_source, apply, image_receipt, expected_graph):
    """Single sequence shared by fixture and native-API-shaped fixture adapters."""
    graph_sha, _ = observer.graph_expectation(expected_graph)
    registry = lifecycle.target.load_registry(bce.ROOT / ".foundry/truenas-target-tracks.json")
    configs = {g: bce.guest_fixture(image_receipt, graph_sha, g) for g in (1, 2)}
    events = []
    baseline = None
    ids = set()

    def sample(phase):
        nonlocal baseline
        result, snapshot = phase_source(phase, baseline, "bce-fixture-" + phase)
        bce.require(isinstance(snapshot, dict), "missing generic control observation")
        state = result["state"]
        app = snapshot.get("app", {})
        bce.require(snapshot.get("system", {}).get("version") in (bce.TARGET, "TrueNAS-" + bce.TARGET),
                    "control target drift")
        bce.require(snapshot.get("operation", {}).get("state") == "stable",
                    "ambiguous operation; reconcile, never retry")
        bce.require(type(app.get("present")) is bool and app["present"] is state["present"] and
                    app.get("state") == state["state"], "control/product state disagreement")
        if state["present"]:
            bce.require(snapshot.get("ownership", {}).get("state") == "owned" and
                        app.get("name") == bce.APP and app.get("custom_app") is True and
                        app.get("materialization_identity") == result["configured_materialization"] and
                        type(app.get("active_workloads")) is int and
                        app["active_workloads"] == state["active_workloads"],
                        "control/product ownership or config disagreement")
        else:
            bce.require(snapshot.get("ownership", {}).get("state") == "absent",
                        "absence ownership not established")
        oid = result["retained"]["observation_id"]
        bce.require(oid not in ids, "repeated phase observation")
        ids.add(oid)
        if baseline is None:
            bce.require(phase == "seeded", "missing seed baseline")
            baseline = result["retained"]
        events.append({"phase": phase, "observation_id": oid,
                       "configured_materialization": result["configured_materialization"],
                       "api_observed": result["api"] is not None})
        return snapshot

    def planned(snapshot, operation, generation, action, token=None):
        answer = bce.plan_only(snapshot, configs[generation], operation, registry, token)
        bce.require(answer["native_apply_authorized"] is False, "unexpected authority")
        decision = answer["generic_decision"]
        bce.require(decision["status"] == "READY" and decision["action"] == action,
                    "generic Foundry decision refused " + operation + "/" + action)
        events.append({"plan": action, "operation": operation,
                       "plan_sha256": decision["plan_sha256"]})
        return decision

    def apply_fixture(decision, generation):
        # The existing generic plan selects the action; this fixture adapter
        # does not infer a method, retry a failed operation, or expand scope.
        bce.require(decision["action"] in {"CREATE", "UPDATE", "START", "STOP", "DELETE_FOR_REINSTALL"},
                    "unexpected fixture apply action")
        result = apply(decision, configs[generation])
        bce.require(result == "FIXTURE_APPLIED", "fixture apply not reconciled")

    def verify_target(snapshot, generation):
        result = lifecycle.target.verify(snapshot, bce.desired(configs[generation]), registry)
        bce.require(result["status"] == "VERIFIED", "generic target verification failed")
        events.append({"verify": "target", "verification_sha256": result["verification_sha256"]})

    def verify_lifecycle(snapshot, operation, generation, token=None):
        result = lifecycle.verify(snapshot, bce.intent(configs[generation], operation, token), registry)
        bce.require(result["status"] == "VERIFIED", "generic lifecycle verification failed")
        events.append({"verify": operation, "verification_sha256": result["verification_sha256"]})

    snapshot = sample("seeded")
    apply_fixture(planned(snapshot, "MATERIALIZE", 1, "CREATE"), 1)
    snapshot = sample("created")
    verify_target(snapshot, 1)

    apply_fixture(planned(snapshot, "ENSURE_STOPPED", 1, "STOP"), 1)
    snapshot = sample("stopped")
    verify_lifecycle(snapshot, "ENSURE_STOPPED", 1)

    apply_fixture(planned(snapshot, "ENSURE_RUNNING", 1, "START"), 1)
    snapshot = sample("started")
    verify_lifecycle(snapshot, "ENSURE_RUNNING", 1)

    apply_fixture(planned(snapshot, "MATERIALIZE", 2, "UPDATE"), 2)
    snapshot = sample("updated")
    verify_target(snapshot, 2)

    apply_fixture(planned(snapshot, "MATERIALIZE", 1, "UPDATE"), 1)
    snapshot = sample("rolled_back")
    verify_target(snapshot, 1)
    noop = planned(snapshot, "ENSURE_RUNNING", 1, "NOOP")
    bce.require(noop["required_method"] is None, "NOOP must not mutate")

    apply_fixture(planned(snapshot, "REINSTALL", 1, "DELETE_FOR_REINSTALL", TOKEN), 1)
    snapshot = sample("deleted")
    verify_lifecycle(snapshot, "ENSURE_ABSENT", 1)
    handoff = planned(snapshot, "REINSTALL", 1, "CREATE_HANDOFF", TOKEN)
    bce.require(handoff["handoff"] == "truenas_target_profile.plan", "reinstall handoff drift")
    apply_fixture(planned(snapshot, "MATERIALIZE", 1, "CREATE"), 1)
    snapshot = sample("reinstalled")
    verify_lifecycle(snapshot, "REINSTALL", 1, TOKEN)
    verify_target(snapshot, 1)
    return {"classification": "ORDERED_FIXTURE_INTEGRATION_MATCH",
            "events": events, "native_F2_F6": "NOT_RUN",
            "production_authorized": False, "native_apply_authorized": False,
            "cleanup": "OUTER_HARNESS_NOT_RUN", "runtime_realization": "NOT_OBSERVED"}

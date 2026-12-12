"""Exercise existing Foundry generic planner + BCE observer + fixture apply."""
import copy
import unittest

import bce_native_consumer as bce
import bce_native_ordered as ordered
from test_bce_native_observer import Harness, GRAPH, SHA
from test_bce_native_consumer import IMAGE


class Fixture(Harness):
    def __init__(self):
        super().__init__()
        self.applied = []
        self.completed = []
        self.bad_after = None
        self.fail_action = None
        self.registry = bce.lifecycle.target.load_registry(bce.ROOT / ".foundry/truenas-target-tracks.json")
        self.methods = next(r["profile_contract"]["required_public_methods"] for r in
                            self.registry["targets"] if r["version"] == bce.TARGET)

    def control(self):
        present = self.state != "ABSENT"
        app = {"present": present, "state": self.state, "active_workloads": int(self.state == "RUNNING")}
        if present:
            app.update(name=bce.APP, custom_app=True, materialization_identity=bce.identity(
                bce.guest_fixture(IMAGE, SHA, self.generation)))
        result = {"system": {"version": "TrueNAS-" + bce.TARGET, "platform": "linux-amd64"},
                  "capabilities": {"methods": list(self.methods)}, "app": app,
                  "ownership": {"state": "owned" if present else "absent"},
                  "operation": {"state": "stable", "completed_tokens": list(self.completed)}}
        if self.bad_after is not None and len(self.applied) == self.bad_after:
            result["operation"]["state"] = "ambiguous"
        return result

    def apply(self, decision, compose):
        action = decision["action"]
        self.applied.append(action)
        if action == self.fail_action:
            return "UNKNOWN"
        if action in ("CREATE", "UPDATE"):
            self.state = "RUNNING"
            self.generation = int(compose["services"][bce.SERVICE]["environment"]["RDTE_GENERATION"])
            if action == "CREATE" and "DELETE_FOR_REINSTALL" in self.applied:
                self.completed.append(ordered.TOKEN)
        elif action == "STOP":
            self.state = "STOPPED"
        elif action == "START":
            self.state = "RUNNING"
        elif action == "DELETE_FOR_REINSTALL":
            self.state = "ABSENT"
        else:
            raise AssertionError("unexpected generic apply action")
        return "FIXTURE_APPLIED"

    def run(self, scope=ordered.SCOPE):
        return ordered.run_fixture(call=self.call, read_graph=self.read_graph, get=self.get,
            control=self.control, apply=self.apply, image_receipt=IMAGE, expected_graph=GRAPH,
            session_identity="synthetic-session", scope=scope)


class OrderedTests(unittest.TestCase):
    def test_generic_sequence_and_noop_handoff(self):
        f = Fixture()
        result = f.run()
        self.assertEqual(f.applied, ["CREATE", "STOP", "START", "UPDATE", "UPDATE",
                                     "DELETE_FOR_REINSTALL", "CREATE"])
        self.assertEqual([e["phase"] for e in result["events"] if "phase" in e],
                         list(ordered.observer.PHASES))
        self.assertEqual([e["plan"] for e in result["events"] if "plan" in e],
                         ["CREATE", "STOP", "START", "UPDATE", "UPDATE", "NOOP",
                          "DELETE_FOR_REINSTALL", "CREATE_HANDOFF", "CREATE"])
        self.assertFalse(result["native_apply_authorized"])
        self.assertEqual(result["native_F2_F6"], "NOT_RUN")

    def test_unknown_apply_stops_no_retry(self):
        f = Fixture()
        f.fail_action = "STOP"
        with self.assertRaisesRegex(bce.ContractError, "not reconciled"):
            f.run()
        self.assertEqual(f.applied, ["CREATE", "STOP"])

    def test_ambiguous_control_stops_before_next_mutation(self):
        f = Fixture()
        f.bad_after = 1
        with self.assertRaisesRegex(bce.ContractError, "ambiguous operation"):
            f.run()
        self.assertEqual(f.applied, ["CREATE"])

    def test_generic_method_refusal_and_no_native_scope(self):
        f = Fixture()
        f.methods = [m for m in f.methods if m != "app.create"]
        with self.assertRaises(bce.ContractError):
            f.run()
        self.assertEqual(f.applied, [])
        f = Fixture()
        with self.assertRaisesRegex(bce.ContractError, "source fixture"):
            f.run("public_disposable_kvm_only")
        self.assertEqual(f.applied, [])

    def test_reinstall_token_must_be_observed(self):
        f = Fixture()
        original = f.apply
        def apply(decision, compose):
            result = original(decision, compose)
            f.completed.clear()
            return result
        f.apply = apply
        with self.assertRaisesRegex(bce.ContractError, "lifecycle verification"):
            f.run()
        self.assertEqual(f.applied[-2:], ["DELETE_FOR_REINSTALL", "CREATE"])


if __name__ == "__main__":
    unittest.main()

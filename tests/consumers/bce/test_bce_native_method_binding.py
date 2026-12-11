"""One composed native-API-shaped fixture; no real middleware or guest."""
import copy
import unittest

import bce_native_consumer as bce
import bce_native_method_binding as binding
import bce_native_ordered as ordered
import bce_native_readback as readback
from test_bce_native_provider_readback import NativeFixture
from test_bce_native_consumer import IMAGE
from test_bce_native_observer import GRAPH, SHA


class Fixture(NativeFixture):
    def __init__(self):
        super().__init__("ABSENT")
        self.submissions = []
        self.jobs = {}
        self.completed = []
        self.fail_method = None
        self.bad_witness = False
        self.bad_runtime = False
        self.registry = bce.lifecycle.target.load_registry(bce.ROOT / ".foundry/truenas-target-tracks.json")
        self.methods = next(r["profile_contract"]["required_public_methods"] for r in
                            self.registry["targets"] if r["version"] == bce.TARGET)

    def call(self, method, params):
        if method == "core.get_methods":
            return {m: {} for m in self.methods}
        if method in binding.METHODS.values():
            self.submissions.append((method, copy.deepcopy(params)))
            jid = 100 + len(self.submissions)
            self.jobs[jid] = {"id": jid, "state": "FAILED" if method == self.fail_method else "SUCCESS"}
            if method == self.fail_method:
                return jid
            if method in ("app.create", "app.update"):
                doc = params[0] if method == "app.create" else params[1]
                self.generation = int(doc["custom_compose_config"]["services"][bce.SERVICE]["environment"]["RDTE_GENERATION"])
                self.state = "RUNNING"
                if method == "app.create" and any(m == "app.delete" for m, _ in self.submissions):
                    self.completed.append(ordered.TOKEN)
            elif method == "app.stop":
                self.state = "STOPPED"
            elif method == "app.start":
                self.state = "RUNNING"
            elif method == "app.delete":
                self.state = "ABSENT"
            self.rows = NativeFixture(self.state).rows
            return jid
        return super().call(method, params)

    def wait(self, job):
        return self.jobs[job] if job in self.jobs else super().wait(job)

    def op(self):
        return {"state": "stable", "completed_tokens": list(self.completed)}

    def proof(self, phase, native):
        # Explicit test double for a separately admitted ownership/runtime observer.
        dataset = readback.map_readbacks(**{k: self.readbacks[k] for k in (
            "dataset_rows", "root_stat", "root_statfs", "file_stats")},
            graph_sha256=SHA, observed_target=bce.TARGET, session_identity="synthetic-session",
            observation_id="fixture-proof")
        return {"scope": binding.SCOPE, "session_identity": "synthetic-session",
                "app": bce.APP, "dataset": bce.DATASET,
                "dataset_identity": dataset["dataset"]["native_identity"],
                "exclusive_fixture": not self.bad_witness,
                "app_ownership": "owned" if native["present"] else "absent",
                "container_id": native.get("container_id"), "actual_image_id": bce.IMAGE_ID,
                "readonly_rootfs": not self.bad_runtime, "runtime_user": "65532:65532",
                "actual_readonly_mounts": True}

    def run(self, scope=binding.SCOPE):
        return binding.run_api_fixture(call=self.call, fetch_download=self.fetch, wait_job=self.wait,
            get=self.get, operation_observation=self.op, witness=self.proof, image_receipt=IMAGE,
            expected_graph=GRAPH, session_identity="synthetic-session", scope=scope)


class BindingTests(unittest.TestCase):
    def test_composed_sequence_and_fixed_retain_payload(self):
        f = Fixture()
        result = f.run()
        self.assertEqual([m for m, _ in f.submissions], ["app.create", "app.stop", "app.start",
            "app.update", "app.update", "app.delete", "app.create"])
        self.assertEqual(f.submissions[5][1], [bce.APP, {
            "remove_images": False, "remove_ix_volumes": False,
            "force_remove_ix_volumes": False, "force_remove_custom_app": False}])
        self.assertEqual(result["submitted_fixture_jobs"], 7)
        self.assertFalse(result["provider_registered"])
        self.assertEqual(result["native_F2_F6"], "NOT_RUN")

    def test_native_scope_and_missing_ownership_refuse_before_submission(self):
        f = Fixture()
        with self.assertRaises(bce.ContractError):
            f.run("public_disposable_kvm_only")
        f.bad_witness = True
        with self.assertRaises(bce.ContractError):
            f.run()
        self.assertEqual(f.submissions, [])

    def test_runtime_witness_and_failed_job_stop_sequence(self):
        f = Fixture()
        f.bad_runtime = True
        with self.assertRaisesRegex(bce.ContractError, "runtime fixture witness"):
            f.run()
        self.assertEqual([m for m,_ in f.submissions], ["app.create"])
        f = Fixture()
        f.fail_method = "app.stop"
        with self.assertRaisesRegex(bce.ContractError, "not independently reconciled"):
            f.run()
        self.assertEqual([m for m,_ in f.submissions], ["app.create", "app.stop"])

    def test_seeded_retained_identity_drift_refuses_before_create(self):
        f = Fixture()
        original = f.proof
        seen = []
        def change_after_first_witness(phase, native):
            proof = original(phase, native)
            if not seen:
                f.readbacks["file_stats"]["graph.json"]["inode"] = 99
            seen.append(phase)
            return proof
        f.proof = change_after_first_witness
        with self.assertRaisesRegex(bce.ContractError, "retained dataset or file identity drift"):
            f.run()
        self.assertEqual(f.submissions, [])

    def test_plan_reobserve_and_payload_binding(self):
        f = Fixture()
        cfg = bce.guest_fixture(IMAGE, SHA)
        snapshot = {"system": {"version": bce.TARGET, "platform": "linux-amd64"},
                    "app": {"present": False, "state": "ABSENT"},
                    "ownership": {"state": "absent"}, "capabilities": {"methods": f.methods},
                    "operation": {"state": "stable", "completed_tokens": []}}
        plan = bce.plan_only(snapshot, cfg, "MATERIALIZE", f.registry)["generic_decision"]
        method, args = binding.binding(plan, snapshot, cfg, f.registry)
        self.assertEqual(method, "app.create")
        self.assertEqual(args[0]["app_name"], bce.APP)
        changed = copy.deepcopy(snapshot)
        changed["operation"]["completed_tokens"] = ["other"]
        with self.assertRaises(bce.ContractError):
            binding.binding(plan, changed, cfg, f.registry)
        tampered = dict(plan, app_name="foreign")
        with self.assertRaises(bce.ContractError):
            binding.binding(tampered, snapshot, cfg, f.registry)


if __name__ == "__main__":
    unittest.main()

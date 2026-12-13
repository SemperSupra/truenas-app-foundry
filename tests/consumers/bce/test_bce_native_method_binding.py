"""One composed native-API-shaped fixture; no real middleware or guest."""
import copy
import importlib.util
import os
import unittest

import bce_native_consumer as bce
import bce_native_method_binding as binding
import bce_native_ordered as ordered
import bce_native_job_readback as job_readback
import bce_native_readback as readback
from test_bce_native_provider_readback import NativeFixture
from test_bce_native_http_readback import Fixture as HTTPFixture
from test_bce_native_consumer import IMAGE
from test_bce_native_observer import GRAPH, SHA


class Fixture(NativeFixture):
    def __init__(self):
        super().__init__("ABSENT")
        self.submissions = []
        self.jobs = {}
        self.completed = []
        self.fail_method = None
        self.job_mutator = None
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
            # Independent pinned middleware redaction-shaped double.
            args = copy.deepcopy(params)
            if method == "app.create":
                args[0]["custom_compose_config"] = "********"
                args[0].update(values="********", custom_compose_config_string="********",
                               catalog_app=None, train="stable", version="latest")
            if method == "app.update":
                args[1]["custom_compose_config"] = "********"
                args[1].update(values="********", custom_compose_config_string="********")
            self.jobs[jid] = {"id": jid, "state": "FAILED" if method == self.fail_method else "SUCCESS",
                              "method": method, "arguments": args}
            if self.job_mutator is not None:
                self.job_mutator(method, self.jobs[jid])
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


    def test_exact_redacted_job_shape_and_no_raw_config(self):
        f = Fixture()
        result = f.run()
        self.assertEqual(result["submitted_fixture_jobs"], 7)
        for row in f.jobs.values():
            if row["method"] == "app.create":
                self.assertEqual(row["arguments"][0]["custom_compose_config"], "********")
            if row["method"] == "app.update":
                self.assertEqual(row["arguments"][1]["custom_compose_config"], "********")
        params = [{"app_name": bce.APP, "custom_app": True,
                   "custom_compose_config": {"synthetic": True}}]
        row = {"id": 9, "method": "app.create", "state": "SUCCESS",
               "arguments": [{"app_name": bce.APP, "custom_app": True,
                              "custom_compose_config": "********"}]}
        job_readback.verify_lifecycle_job(row, 9, "app.create", params)
        for key, value in (("app_name", "foreign"), ("custom_app", 1),
                           ("custom_compose_config", {"synthetic": True}),
                           ("catalog_app", "foreign"), ("values", {}),
                           ("unexpected", True)):
            bad = copy.deepcopy(row)
            bad["arguments"][0][key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                job_readback.verify_lifecycle_job(bad, 9, "app.create", params)

    def test_wrong_job_method_target_and_delete_flag_stop_sequence(self):
        for kind in ("missing_method", "wrong_method", "target", "raw_compose", "delete_flag"):
            f = Fixture()
            def mutate(method, row):
                if kind == "delete_flag" and method == "app.delete":
                    row["arguments"][1]["remove_images"] = True
                if method != "app.create":
                    return
                if kind == "missing_method": del row["method"]
                if kind == "wrong_method": row["method"] = "app.update"
                if kind == "target": row["arguments"][0]["app_name"] = "foreign"
                if kind == "raw_compose": row["arguments"][0]["custom_compose_config"] = {}
            f.job_mutator = mutate
            with self.subTest(kind=kind), self.assertRaisesRegex(bce.ContractError, "not independently reconciled"):
                f.run()
            self.assertEqual(len(f.submissions), 6 if kind == "delete_flag" else 1)

    def test_exact_predecessor_id_only_differential(self):
        path = os.environ.get("BCE_R088_METHOD_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r088_method_binding", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        def run(module, f):
            return module.run_api_fixture(call=f.call, fetch_download=f.fetch, wait_job=f.wait,
                get=f.get, operation_observation=f.op, witness=f.proof, image_receipt=IMAGE,
                expected_graph=GRAPH, session_identity="synthetic-session", scope=module.SCOPE)
        self.assertEqual(run(old, Fixture()), run(binding, Fixture()))
        for kind in ("wrong_method", "wrong_target", "delete_flag"):
            def mutate(method, row):
                if kind == "wrong_method" and method == "app.create": row["method"] = "app.stop"
                if kind == "wrong_target" and method == "app.create": row["arguments"][0]["app_name"] = "foreign"
                if kind == "delete_flag" and method == "app.delete": row["arguments"][1]["remove_images"] = True
            before, after = Fixture(), Fixture()
            before.job_mutator = after.job_mutator = mutate
            self.assertEqual(run(old, before)["submitted_fixture_jobs"], 7)
            with self.subTest(kind=kind), self.assertRaises(bce.ContractError):
                run(binding, after)
        print("R089 exact predecessor: legal sequence unchanged; 3 mismatched successful lifecycle jobs now refused")


    def split_fixture(self):
        product = Fixture()
        http = HTTPFixture(self)
        http.current = product
        channel = http.channel()
        observed = []

        def observe_lifecycle(job):
            observed.append(job)
            return product.wait(job)

        inputs = dict(call=channel.call, fetch_download=channel.fetch_download,
                      wait_job=channel.wait_job, get=channel.get,
                      operation_observation=product.op, witness=product.proof,
                      image_receipt=IMAGE, expected_graph=GRAPH,
                      session_identity="synthetic-session", scope=binding.SCOPE)
        return product, http, observed, inputs, observe_lifecycle

    def test_scoped_http_and_split_lifecycle_complete_ordered_fixture(self):
        f, http, observed, inputs, observe = self.split_fixture()
        result = binding.run_split_api_fixture(**inputs,
                        submit_lifecycle=f.call, observe_lifecycle_job=observe)
        self.assertEqual(result, Fixture().run())
        self.assertEqual([m for m, _ in f.submissions], ["app.create", "app.stop",
                "app.start", "app.update", "app.update", "app.delete", "app.create"])
        self.assertEqual(observed, list(range(101, 108)))
        self.assertEqual(http.jobs, 15)
        self.assertEqual(len([r for r in http.requests if r[0] == "middleware"]), 15)
        self.assertTrue(all(m not in binding.METHODS.values() for m, _ in http.rpc_calls))
        self.assertFalse(result["provider_registered"])
        self.assertEqual(result["native_F2_F6"], "NOT_RUN")

    def test_split_callbacks_fail_closed_without_resubmission(self):
        for fault in ("submit", "ambiguous", "observe", "wrong_job"):
            with self.subTest(fault=fault):
                f, http, observed, inputs, observe = self.split_fixture()
                def submit(method, params):
                    job = f.call(method, params)
                    if fault == "submit":
                        raise RuntimeError("private-fixture-marker")
                    return True if fault == "ambiguous" else job
                def terminal(job):
                    row = observe(job)
                    if fault == "observe":
                        raise RuntimeError("private-fixture-marker")
                    return dict(row, id=job+1) if fault == "wrong_job" else row
                with self.assertRaises(bce.ContractError) as err:
                    binding.run_split_api_fixture(**inputs, submit_lifecycle=submit,
                                                  observe_lifecycle_job=terminal)
                self.assertNotIn("private-fixture-marker", str(err.exception))
                self.assertEqual([m for m, _ in f.submissions], ["app.create"])
                self.assertEqual(observed, [] if fault in ("submit", "ambiguous") else [101])
                self.assertEqual(http.jobs, 2)
                self.assertTrue(all(m not in binding.METHODS.values() for m, _ in http.rpc_calls))

    def test_split_scope_and_missing_callbacks_refuse_before_observation(self):
        f, http, observed, inputs, observe = self.split_fixture()
        with self.assertRaisesRegex(bce.ContractError, "native execution remains held"):
            binding.run_split_api_fixture(**dict(inputs, scope="public_disposable_kvm_only"),
                         submit_lifecycle=f.call, observe_lifecycle_job=observe)
        with self.assertRaisesRegex(bce.ContractError, "missing fixture callback"):
            binding.run_split_api_fixture(**inputs,
                         submit_lifecycle=f.call, observe_lifecycle_job=None)
        self.assertEqual(http.rpc_calls, [])
        self.assertEqual(f.submissions, [])
        self.assertEqual(observed, [])

    def test_exact_predecessor_cannot_compose_scoped_http_and_lifecycle(self):
        path = os.environ.get("BCE_R099_METHOD_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r099_combined_method_binding", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        f, http, observed, inputs, observe = self.split_fixture()
        with self.assertRaisesRegex(bce.ContractError, "middleware method/arguments outside phase read scope"):
            old.run_api_fixture(**inputs)
        self.assertEqual(f.submissions, [])
        self.assertEqual(http.jobs, 2)
        f, http, observed, inputs, observe = self.split_fixture()
        result = binding.run_split_api_fixture(**inputs, submit_lifecycle=f.call,
                                               observe_lifecycle_job=observe)
        self.assertEqual(result["submitted_fixture_jobs"], 7)
        self.assertEqual(observed, list(range(101, 108)))
        print("R099 exact predecessor shared callback refused at CREATE; split composition completed all seven fixture jobs")


if __name__ == "__main__":
    unittest.main()

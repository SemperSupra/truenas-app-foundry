"""Pinned native API-shaped doubles only; no connection or credentials."""
import copy
import importlib.util
import os
import unittest

import bce_native_consumer as bce
import bce_native_provider_readback as native
from test_bce_native_observer import Harness, GRAPH
from test_bce_native_consumer import IMAGE


class NativeFixture(Harness):
    def __init__(self, state="RUNNING"):
        super().__init__(state)
        self.downloads = []
        self.waited = []
        self.download_calls = []
        self.rows = []
        if state != "ABSENT":
            self.rows = [{"id": bce.APP, "name": bce.APP, "custom_app": True,
                          "state": state, "active_workloads": {
                          "containers": 0, "container_details": [], "used_ports": [],
                          "volumes": [], "images": []}}]
        if state == "RUNNING":
            mounts = [{"source": bce.MOUNT + "/password", "destination": bce.AUTH_FILE,
                       "mode": "ro", "type": "bind"},
                      {"source": bce.MOUNT + "/graph.json", "destination": bce.GRAPH_FILE,
                       "mode": "ro", "type": "bind"}]
            ports = [{"container_port": 3086, "protocol": "tcp",
                      "host_ports": [{"host_ip": "0.0.0.0", "host_port": 18088}]}]
            self.rows[0]["active_workloads"] = {
                "containers": 1, "container_details": [{"id": "a"*64, "service_name": bce.SERVICE,
                    "state": "running", "image": IMAGE["guest_ref"],
                    "volume_mounts": copy.deepcopy(mounts), "port_config": copy.deepcopy(ports)}],
                "used_ports": ports, "volumes": mounts, "images": [IMAGE["guest_ref"]]}
        self.image_rows = [{"id": bce.IMAGE_ID, "repo_digests": [IMAGE["guest_ref"]]}]
        self.download_result = [7, "/_download/7?auth_token=synthetic-token"]
        self.job_result = {"id": 7, "state": "SUCCESS", "method": "filesystem.get",
                           "arguments": [native.GRAPH_PATH]}
        self.pre_job_result = None
        self.job_queries = []
        self.graph_result = (200, GRAPH)

    def call(self, method, params):
        if method == "app.query":
            assert params == [[["id", "=", bce.APP]]]
            return copy.deepcopy(self.rows)
        if method == "app.image.query":
            assert params == [[["id", "=", bce.IMAGE_ID]]]
            return copy.deepcopy(self.image_rows)
        if method == "core.get_methods":
            return {"app.query": {}, "app.config": {}, "system.version": {}}
        if method == "core.get_jobs":
            self.job_queries.append(params)
            if params != [[["id", "=", 7]], {"get": True}]:
                raise RuntimeError("unexpected job query")
            return copy.deepcopy(self.job_result if self.pre_job_result is None else self.pre_job_result)
        if method == "core.download":
            self.download_calls.append(params)
            assert params == ["filesystem.get", [native.GRAPH_PATH], "bce-synthetic-graph.json", False]
            return self.download_result
        return super().call(method, params)

    def fetch(self, path, limit):
        self.downloads.append((path, limit))
        return self.graph_result

    def wait(self, job):
        self.waited.append(job)
        return self.job_result

    def native_phase(self, phase, baseline=None):
        return native.collect_native_phase(self.call, self.fetch, self.wait, self.get,
            lambda: {"state": "stable", "completed_tokens": []}, phase=phase,
            image_receipt=IMAGE, expected_graph=GRAPH, session_identity="synthetic-session",
            observation_id="native-fixture-"+phase, baseline=baseline)


class ProviderReadbackTests(unittest.TestCase):
    def test_existing_phase_observer_native_binding(self):
        baseline = NativeFixture("ABSENT").native_phase("seeded")["retained"]
        f = NativeFixture()
        result = f.native_phase("created", baseline)
        self.assertEqual(result["native_api_readback"]["mount_modes_observed"], "EXACT_RO")
        self.assertEqual(result["native_api_readback"]["running_container_config_id"],
                         "NOT_EXPOSED_BY_APP_QUERY")
        self.assertEqual(result["planner_observation"]["ownership"]["state"], "unverified")
        self.assertIn("core.get_methods", result["planner_observation"]["capabilities"]["methods"])
        self.assertEqual(result["native_F2_F6"], "NOT_RUN")
        self.assertFalse(result["apply_authorized"])
        self.assertEqual(len(f.downloads), 1)
        self.assertEqual(f.waited, [7])
        self.assertEqual(NativeFixture("STOPPED").native_phase("stopped", baseline)
                         ["runtime_realization"], "NO_RUNNING_WORKLOAD")

    def test_actual_workload_and_image_shape_refusals(self):
        for kind in ("origin", "mode", "foreign_mount", "port", "extra_container", "image_id",
                     "manifest", "service", "image_reference", "container_id"):
            f = NativeFixture()
            row = f.rows[0]
            w = row["active_workloads"]
            c = w["container_details"][0]
            if kind == "origin": row["custom_app"] = False
            if kind == "mode": c["volume_mounts"][0]["mode"] = "rw"
            if kind == "foreign_mount": w["volumes"][0]["source"] = "/foreign"
            if kind == "port": c["port_config"][0]["host_ports"][0]["host_port"] = 18089
            if kind == "extra_container": w["containers"] = 2
            if kind == "image_id": f.image_rows[0]["id"] = "sha256:" + "0"*64
            if kind == "manifest": f.image_rows[0]["repo_digests"] = []
            if kind == "service": c["service_name"] = "foreign"
            if kind == "image_reference": c["image"] = "example.invalid:latest"
            if kind == "container_id": c["id"] = ""
            with self.subTest(kind=kind), self.assertRaises(bce.ContractError):
                native.realized_workload(f.call, "RUNNING", IMAGE["guest_ref"])

    def test_graph_reader_fixed_scope_and_job_binding(self):
        f = NativeFixture()
        read = native.graph_reader(f.call, f.fetch, f.wait)
        for path, limit in ((bce.MOUNT+"/password", 1024), (native.GRAPH_PATH, 0),
                            (native.GRAPH_PATH, 2**30)):
            with self.assertRaises(bce.ContractError):
                read(path, limit)
        self.assertEqual(f.download_calls, [])
        self.assertEqual(read(native.GRAPH_PATH, 1024), GRAPH)
        for result in ([8, "/_download/7?auth_token=synthetic-token"],
                       [7, "https://example.invalid/_download/7?auth_token=synthetic-token"],
                       [7, "/_download/7?auth_token=synthetic-token&extra=x"],
                       [True, "/_download/1?auth_token=synthetic-token"]):
            f = NativeFixture()
            f.download_result = result
            with self.assertRaises(bce.ContractError):
                native.graph_reader(f.call, f.fetch, f.wait)(native.GRAPH_PATH, 1024)
            self.assertEqual(f.downloads, [])
        f = NativeFixture()
        f.pre_job_result = copy.deepcopy(f.job_result)
        f.job_result = {"id": 8, "state": "SUCCESS", "method": "filesystem.get",
                        "arguments": [native.GRAPH_PATH]}
        with self.assertRaises(bce.ContractError):
            native.graph_reader(f.call, f.fetch, f.wait)(native.GRAPH_PATH, 1024)

    def test_graph_callback_failure_is_redacted_and_not_retried(self):
        f = NativeFixture()
        def fail(path, limit):
            raise RuntimeError("sensitive-example-token")
        with self.assertRaises(bce.ContractError) as error:
            native.graph_reader(f.call, fail, f.wait)(native.GRAPH_PATH, 1024)
        self.assertNotIn("sensitive-example-token", str(error.exception))
        self.assertEqual(len(f.download_calls), 1)
        self.assertEqual(f.waited, [])

    def test_stopped_workloads_must_be_empty(self):
        f = NativeFixture("STOPPED")
        f.rows[0]["active_workloads"]["volumes"] = [{}]
        with self.assertRaises(bce.ContractError):
            native.realized_workload(f.call, "STOPPED", IMAGE["guest_ref"])


    def test_graph_job_preflight_and_postflight_fixed_path(self):
        for kind in ("method", "path", "state", "bool_id"):
            for stage in ("before", "after"):
                f = NativeFixture()
                original = copy.deepcopy(f.job_result)
                bad = copy.deepcopy(original)
                if kind == "method": bad["method"] = "app.create"
                if kind == "path": bad["arguments"] = [bce.MOUNT+"/password"]
                if kind == "state": bad["state"] = "FAILED"
                if kind == "bool_id": bad["id"] = True
                if stage == "before": f.pre_job_result = bad
                else:
                    f.pre_job_result = original
                    f.job_result = bad
                with self.subTest(kind=kind, stage=stage), self.assertRaises(bce.ContractError):
                    native.graph_reader(f.call, f.fetch, f.wait)(native.GRAPH_PATH, 1024)
                self.assertEqual(len(f.downloads), 0 if stage == "before" else 1)
        f = NativeFixture()
        f.pre_job_result = dict(f.job_result, state="RUNNING")
        self.assertEqual(native.graph_reader(f.call, f.fetch, f.wait)(native.GRAPH_PATH,1024), GRAPH)
        self.assertEqual(f.job_queries, [[[["id","=",7]], {"get":True}]])

    def test_exact_predecessor_graph_job_differential(self):
        path = os.environ.get("BCE_R088_READBACK_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r088_provider_readback", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        for kind in ("method", "path"):
            for mod in (old, native):
                f = NativeFixture()
                if kind == "method": f.job_result["method"] = "app.create"
                else: f.job_result["arguments"] = [bce.MOUNT+"/password"]
                reader = mod.graph_reader(f.call, f.fetch, f.wait)
                if mod is old:
                    self.assertEqual(reader(native.GRAPH_PATH,1024), GRAPH)
                    self.assertEqual(len(f.downloads),1)
                else:
                    with self.assertRaises(bce.ContractError):
                        reader(native.GRAPH_PATH,1024)
                    self.assertEqual(f.downloads,[])
        print("R089 exact predecessor: 2 mismatched graph job rows formerly fetched, now refused before HTTP")


if __name__ == "__main__":
    unittest.main()

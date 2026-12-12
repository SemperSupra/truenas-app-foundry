"""Existing harness callback doubles. No guest or credentials."""
import copy
import hashlib
import json
import unittest

import bce_native_consumer as bce
import bce_native_observer as observer
from test_bce_native_readback import fixture
from test_bce_native_consumer import IMAGE

GRAPH = b'{"schema_version":"bce-graph-preview-v1","snapshot_id":"synthetic-only","concepts":[{"id":"fixture.media","label":"Media"}]}'
SHA = hashlib.sha256(GRAPH).hexdigest()


class Harness:
    def __init__(self, state="ABSENT", generation=1):
        self.state = state
        self.generation = generation
        self.readbacks = fixture()
        self.readbacks["file_stats"]["graph.json"]["size"] = len(GRAPH)
        self.calls = []
        self.reads = []
        self.requests = []
        self.graph = GRAPH
        self.http_overrides = {}
        self.app_override = None
        self.config_override = None

    def call(self, method, params):
        self.calls.append((method, params))
        if method == "system.version":
            return "TrueNAS-" + bce.TARGET
        if method == "pool.dataset.query":
            assert params[0] == [["id", "=", bce.DATASET]]
            return copy.deepcopy(self.readbacks["dataset_rows"])
        if method == "filesystem.statfs":
            assert params == [bce.MOUNT]
            return copy.deepcopy(self.readbacks["root_statfs"])
        if method == "filesystem.stat":
            if params == [bce.MOUNT]:
                return copy.deepcopy(self.readbacks["root_stat"])
            for name in ("password", "graph.json"):
                if params == [bce.MOUNT + "/" + name]:
                    return copy.deepcopy(self.readbacks["file_stats"][name])
        if method == "app.query":
            assert params == [[["id", "=", bce.APP]]]
            if self.app_override is not None:
                return self.app_override
            return [] if self.state == "ABSENT" else [{"id": bce.APP, "state": self.state,
                "active_workloads": {"containers": int(self.state == "RUNNING")}}]
        if method == "app.config":
            assert params == [bce.APP]
            return self.config_override if self.config_override is not None else bce.guest_fixture(
                IMAGE, SHA, self.generation)
        raise AssertionError("unexpected method")

    def read_graph(self, path, limit):
        self.reads.append((path, limit))
        return self.graph

    def get(self, path, audience):
        self.requests.append((path, audience))
        if (path, audience) in self.http_overrides:
            return self.http_overrides[(path, audience)]
        if path == "/healthz":
            return 200, {"status": "ok", "mode": "read-only-optional"}
        if path == "/api/v1/concepts":
            if audience != "fixture":
                return 401, {}
            return 200, dict(json.loads(GRAPH), digest="sha256:" + SHA,
                             authority_status="pinned-preview-not-normative")
        if path == "/api/v1/capabilities" and audience == "fixture":
            return 200, dict.fromkeys(("execute", "searxng_configured",
                "sovereign_inference_configured", "cpe_write", "mutation"), False) | {
                    "concept_graph_configured": True}
        raise AssertionError("unexpected request")

    def phase(self, phase, baseline=None):
        return observer.collect_phase(self.call, self.read_graph, self.get,
            phase=phase, image_receipt=IMAGE, expected_graph=GRAPH,
            session_identity="synthetic-session", observation_id="obs-" + phase,
            baseline=baseline)


class ObserverTests(unittest.TestCase):
    def baseline(self):
        return Harness().phase("seeded")["retained"]

    def test_all_phases_use_fixed_readonly_calls_and_graph_only(self):
        baseline = self.baseline()
        for phase, (state, generation) in observer.PHASES.items():
            h = Harness(state, generation)
            result = h.phase(phase, None if phase == "seeded" else baseline)
            self.assertEqual(result["native_F2_F6"], "NOT_RUN")
            self.assertFalse(result["apply_authorized"])
            self.assertEqual(result["runtime_realization"], "NOT_OBSERVED")
            self.assertEqual(h.reads, [(bce.MOUNT + "/graph.json", observer.GRAPH_LIMIT)])
            self.assertEqual(bool(h.requests), state == "RUNNING")
            self.assertTrue(all(m in {"system.version", "pool.dataset.query", "filesystem.stat",
                "filesystem.statfs", "app.query", "app.config"} for m, _ in h.calls))

    def test_actual_graph_byte_mismatch_and_missing_baseline(self):
        h = Harness("RUNNING")
        h.graph = GRAPH + b" "
        with self.assertRaisesRegex(bce.ContractError, "graph bytes drift"):
            h.phase("created", self.baseline())
        with self.assertRaisesRegex(bce.ContractError, "missing retained baseline"):
            Harness("RUNNING").phase("created")

    def test_app_and_generation_drift(self):
        h = Harness("RUNNING")
        h.app_override = [{"id": "foreign", "state": "RUNNING", "active_workloads": {"containers": 1}}]
        with self.assertRaises(bce.ContractError):
            h.phase("created", self.baseline())
        with self.assertRaises(bce.ContractError):
            Harness("RUNNING", 1).phase("updated", self.baseline())

    def test_metadata_changes_during_graph_read(self):
        h = Harness("RUNNING")
        original = h.read_graph
        def read(path, limit):
            result = original(path, limit)
            h.readbacks["file_stats"]["graph.json"]["inode"] = 99
            return result
        h.read_graph = read
        with self.assertRaisesRegex(bce.ContractError, "metadata changed"):
            h.phase("created", self.baseline())

    def test_precheck_refuses_foreign_scope_before_reading_graph(self):
        for kind in ("owner", "mount", "size"):
            h = Harness()
            if kind == "owner":
                h.readbacks["dataset_rows"][0]["user_properties"] = {}
            elif kind == "mount":
                h.readbacks["file_stats"]["graph.json"]["mount_id"] = 99
            else:
                h.readbacks["file_stats"]["graph.json"]["size"] += 1
            with self.subTest(kind=kind), self.assertRaises(bce.ContractError):
                h.phase("seeded")
            self.assertEqual(h.reads, [])

    def test_api_status_concepts_and_capability_drift(self):
        baseline = self.baseline()
        for key, response in (
            (("/healthz", "anonymous"), (200, {"status": "unknown"})),
            (("/api/v1/concepts", "anonymous"), (200, {})),
            (("/api/v1/concepts", "wrong_fixture"), (200, {})),
            (("/api/v1/concepts", "fixture"), (200, dict(json.loads(GRAPH),
                digest="sha256:" + SHA, authority_status="accepted"))),
            (("/api/v1/concepts", "fixture"), (200, dict(json.loads(GRAPH),
                digest="sha256:" + SHA, authority_status="pinned-preview-not-normative", concepts=[]))),
            (("/api/v1/capabilities", "fixture"), (200, {"concept_graph_configured": True,
                "execute": True})),
        ):
            h = Harness("RUNNING")
            h.http_overrides[key] = response
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                h.phase("created", baseline)


if __name__ == "__main__":
    unittest.main()

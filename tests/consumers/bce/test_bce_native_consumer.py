import copy
import unittest
from pathlib import Path
import bce_native_consumer as bce

GRAPH = "b" * 64
REF = "127.0.0.1:15431/bce-guest-fixture@sha256:" + "c" * 64
# Entirely synthetic observations, not live guest or registry receipts.
IMAGE = {"guest_ref": REF, "scope": "public_disposable_kvm_only",
         "source_sha": bce.SOURCE, "archive_sha256": bce.ARCHIVE_SHA,
         "image_config_id": bce.IMAGE_ID, "manifest_digest": REF.split("@")[1],
         "manifest_config_id": bce.IMAGE_ID, "native_image_readback": "EXACT_IMMUTABLE_DIGEST",
         "target_version": bce.TARGET, "external_publication": False}


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.compose = bce.guest_fixture(IMAGE, GRAPH)
        self.registry = bce.lifecycle.target.load_registry(bce.ROOT / ".foundry/truenas-target-tracks.json")
        row = next(r for r in self.registry["targets"] if r["version"] == bce.TARGET)
        self.observed = {"system": {"version": "TrueNAS-" + bce.TARGET},
            "capabilities": {"methods": row["profile_contract"]["required_public_methods"]},
            "app": {"name": bce.APP, "present": True, "state": "RUNNING",
                    "active_workloads": 1, "custom_app": True,
                    "materialization_identity": bce.identity(self.compose)},
            "ownership": {"state": "owned"},
            "operation": {"state": "stable", "completed_tokens": []}}

    def test_exact_fixture_and_mutation_refusal(self):
        s = self.compose["services"][bce.SERVICE]
        self.assertEqual(s["image"], REF)
        self.assertNotIn("BCE_AUTH_PASSWORD", s["environment"])
        self.assertNotIn("BCE_SEARXNG_URL", s["environment"])
        self.assertNotIn("BCE_BITMAGNET_GRAPHQL", s["environment"])
        self.assertTrue(all(v["read_only"] for v in s["volumes"]))
        self.assertTrue(s["read_only"])
        for key, value in (("guest_ref", "example.invalid/bce:latest"),
                           ("source_sha", "a" * 40), ("archive_sha256", "d" * 64),
                           ("manifest_config_id", "sha256:" + "d" * 64),
                           ("native_image_readback", "UNKNOWN"), ("target_version", "25.10.7"),
                           ("external_publication", True), ("scope", "site")):
            with self.subTest(key=key):
                with self.assertRaises(bce.ContractError):
                    bce.guest_fixture(dict(IMAGE, **{key: value}), GRAPH)

    def test_existing_generic_lifecycle_decisions(self):
        for op, token, expected in (("MATERIALIZE", None, "NOOP"),
                                   ("ENSURE_RUNNING", None, "NOOP"),
                                   ("ENSURE_STOPPED", None, "STOP"),
                                   ("REDEPLOY", "synthetic-1", "REDEPLOY"),
                                   ("ENSURE_ABSENT", None, "DELETE"),
                                   ("REINSTALL", "synthetic-2", "DELETE_FOR_REINSTALL")):
            with self.subTest(op=op):
                p = bce.plan_only(self.observed, self.compose, op, self.registry, token)
                self.assertEqual(p["generic_decision"]["action"], expected)
                self.assertFalse(p["native_apply_authorized"])
        updated = bce.guest_fixture(IMAGE, GRAPH, 2)
        self.assertEqual(bce.plan_only(self.observed, updated, "MATERIALIZE", self.registry)["generic_decision"]["action"], "UPDATE")
        absent = copy.deepcopy(self.observed)
        absent["app"] = {"present": False, "state": "ABSENT"}
        absent["ownership"] = {"state": "absent"}
        self.assertEqual(bce.plan_only(absent, self.compose, "MATERIALIZE", self.registry)["generic_decision"]["action"], "CREATE")
        self.assertEqual(bce.plan_only(absent, self.compose, "REINSTALL", self.registry, "synthetic-2")["generic_decision"]["action"], "CREATE_HANDOFF")

    def test_foreign_ambiguous_and_config_drift(self):
        foreign = copy.deepcopy(self.observed)
        foreign["ownership"] = {"state": "foreign"}
        self.assertEqual(bce.plan_only(foreign, self.compose, "MATERIALIZE", self.registry)["generic_decision"]["status"], "BLOCKED")
        ambiguous = copy.deepcopy(self.observed)
        ambiguous["operation"]["state"] = "ambiguous"
        with self.assertRaises(bce.ContractError):
            bce.plan_only(ambiguous, self.compose, "MATERIALIZE", self.registry)
        drift = copy.deepcopy(self.compose)
        drift["services"][bce.SERVICE]["volumes"][0]["read_only"] = False
        with self.assertRaises(bce.ContractError):
            bce.observed_config_matches(self.compose, drift)
        self.assertEqual(bce.observed_config_matches(self.compose, copy.deepcopy(self.compose)), bce.identity(self.compose))

    def test_retained_graph_and_auth_observation(self):
        evidence = {"health_status": 200, "unauthenticated_status": 401, "wrong_password_status": 401,
            "authenticated_status": 200, "authority_status": "pinned-preview-not-normative",
            "graph_sha256": GRAPH, "graph_identity": "fixture-graph", "file_secret_uid": 65532,
            "file_secret_mode": "0400", "product_mounts_read_only": True, "external_engine_configured": False}
        self.assertEqual(bce.verify_http_evidence(evidence, GRAPH, "fixture-graph")["native_F2_F6"], "NOT_RUN")
        for key, value in (("wrong_password_status", 200), ("authority_status", "accepted"),
                           ("graph_identity", "changed"), ("file_secret_mode", "0644"),
                           ("external_engine_configured", True)):
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                bce.verify_http_evidence(dict(evidence, **{key: value}), GRAPH, "fixture-graph")

    def test_native_config_preserves_json_types(self):
        for field, value in (("read_only", 1), ("pids_limit", 64.0), ("mem_limit", float("nan"))):
            drift = copy.deepcopy(self.compose)
            drift["services"][bce.SERVICE][field] = value
            with self.subTest(field=field), self.assertRaises(bce.ContractError):
                bce.observed_config_matches(self.compose, drift)
        self.assertEqual(bce.observed_config_matches(self.compose, copy.deepcopy(self.compose)),
                         bce.identity(self.compose))

    def test_incomplete_or_untyped_planning_observation(self):
        for key in ("system", "app", "ownership", "operation", "capabilities"):
            missing = copy.deepcopy(self.observed)
            missing.pop(key)
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                bce.plan_only(missing, self.compose, "MATERIALIZE", self.registry)
        for presence in (None, 0, 1, "false"):
            malformed = copy.deepcopy(self.observed)
            malformed["app"]["present"] = presence
            with self.subTest(presence=presence), self.assertRaises(bce.ContractError):
                bce.plan_only(malformed, self.compose, "MATERIALIZE", self.registry)

    def test_untyped_http_or_missing_expected_identity_refused(self):
        evidence = {"health_status": 200, "unauthenticated_status": 401, "wrong_password_status": 401,
                    "authenticated_status": 200, "authority_status": "pinned-preview-not-normative",
                    "graph_sha256": GRAPH, "graph_identity": "fixture-graph", "file_secret_uid": 65532,
                    "file_secret_mode": "0400", "product_mounts_read_only": True, "external_engine_configured": False}
        for key in ("health_status", "unauthenticated_status", "wrong_password_status",
                    "authenticated_status", "file_secret_uid"):
            for value in (float(evidence[key]), str(evidence[key]), None):
                with self.subTest(key=key, value=value), self.assertRaises(bce.ContractError):
                    bce.verify_http_evidence(dict(evidence, **{key: value}), GRAPH, "fixture-graph")
        for digest, graph_identity in ((None, "fixture-graph"), ("", "fixture-graph"),
                                       ("x" * 64, "fixture-graph"), (GRAPH, None), (GRAPH, " ")):
            # An absent expected value must not match an equally absent observed value.
            with self.subTest(digest=digest, identity=graph_identity), self.assertRaises(bce.ContractError):
                bce.verify_http_evidence(dict(evidence, graph_sha256=digest, graph_identity=graph_identity),
                                         digest, graph_identity)
        self.assertEqual(bce.verify_http_evidence(evidence, GRAPH, "fixture-graph")["native_F2_F6"], "NOT_RUN")


if __name__ == "__main__":
    unittest.main()

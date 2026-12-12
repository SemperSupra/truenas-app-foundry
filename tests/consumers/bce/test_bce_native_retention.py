"""Synthetic evidence only. No native middleware or fixture secrets."""
import copy
import unittest

import bce_native_consumer as bce
import bce_native_retention as retention

GRAPH = "b" * 64


def observation(marker):
    def row(name, size, native_id):
        return {"realpath": bce.MOUNT + "/" + name, "type": "FILE", "uid": 65532,
                "mode": "0400", "acl": False, "size": size, "native_identity": native_id}
    return {"source_sha": bce.SOURCE, "target_version": bce.TARGET,
            "scope": "public_disposable_kvm_only", "session_identity": "fixture-session",
            "observation_id": marker, "dataset": {"id": bce.DATASET, "mountpoint": bce.MOUNT,
                "owner_receipt": bce.OWNER, "native_identity": "synthetic-dataset-1"},
            "files": {"password": row("password", 32, "synthetic-file-1"),
                      "graph.json": dict(row("graph.json", 120, "synthetic-file-2"), sha256=GRAPH)}}


class RetentionTests(unittest.TestCase):
    def test_retention_across_distinct_phase_observations(self):
        baseline = observation("seed")
        for phase in ("create", "restart", "update", "rollback", "delete", "reinstall", "pre-cleanup"):
            with self.subTest(phase=phase):
                receipt = retention.verify_retained(baseline, observation(phase), GRAPH)
                self.assertEqual(receipt["native_F2_F6"], "NOT_RUN")
                self.assertFalse(receipt["side_effects"])

    def test_equal_size_is_not_retention_identity(self):
        for key in ("password", "graph.json"):
            other = observation("later")
            other["files"][key]["native_identity"] = "different-file-same-size"
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                retention.verify_retained(observation("seed"), other, GRAPH)
        other = observation("later")
        other["dataset"]["native_identity"] = "different-dataset-same-name"
        with self.assertRaises(bce.ContractError):
            retention.verify_retained(observation("seed"), other, GRAPH)

    def test_source_scope_observation_and_graph_drift(self):
        for key, value in (("source_sha", "a" * 40), ("scope", "site"), ("target_version", "25.10.7"),
                           ("session_identity", "foreign"), ("observation_id", "seed"),
                           ("observation_id", None)):
            other = observation("later")
            other[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(bce.ContractError):
                retention.verify_retained(observation("seed"), other, GRAPH)
        other = observation("later")
        other["files"]["graph.json"]["sha256"] = "c" * 64
        with self.assertRaises(bce.ContractError):
            retention.verify_retained(observation("seed"), other, GRAPH)

    def test_file_shape_mode_path_and_acl_are_checked(self):
        for key, value in (("realpath", "/foreign"), ("type", "SYMLINK"), ("uid", 65532.0),
                           ("mode", "0644"), ("acl", 0), ("size", True),
                           ("native_identity", ""), ("sha256", GRAPH), ("payload", "forbidden")):
            other = observation("later")
            other["files"]["password"][key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                retention.verify_retained(observation("seed"), other, GRAPH)
        other = observation("later")
        other["files"].pop("graph.json")
        with self.assertRaises(bce.ContractError):
            retention.verify_retained(observation("seed"), other, GRAPH)

    def test_cleanup_missing_unknown_false_or_foreign(self):
        clean = {"source_sha": bce.SOURCE, "target_version": bce.TARGET,
                 "scope": "public_disposable_kvm_only", "session_identity": "fixture-session",
                 "observation_id": "final"}
        keys = ("product_app_absent", "seed_app_absent", "owned_dataset_absent",
                "guest_registry_absent", "owned_forward_absent", "platform_healthy")
        clean.update(dict.fromkeys(keys, True))
        self.assertEqual(retention.verify_cleanup(clean, "fixture-session")["native_F2_F6"], "NOT_RUN")
        for key in keys:
            for value in (False, None, 1):
                with self.subTest(key=key, value=value), self.assertRaises(bce.ContractError):
                    retention.verify_cleanup(dict(clean, **{key: value}), "fixture-session")
            missing = copy.deepcopy(clean)
            missing.pop(key)
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                retention.verify_cleanup(missing, "fixture-session")
        with self.assertRaises(bce.ContractError):
            retention.verify_cleanup(clean, "foreign-session")


if __name__ == "__main__":
    unittest.main()

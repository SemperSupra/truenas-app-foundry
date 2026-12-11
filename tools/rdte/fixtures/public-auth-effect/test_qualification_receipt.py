"""Adversarial release-overclaim controls over original synthetic evidence."""
from __future__ import annotations
import copy
import unittest
from qualification_receipt import FIELDS, classify


def valid():
    result = {
        "schema": "public.qual-evidence/v1",
        "run_id": "synthetic-unique-001",
        "source_sha256": "a" * 64,
        "historical_verdict": "FAIL",
        "rewrote_history": False,
        "platform_only": False,
        "raw_secrets": False,
        "public_runtime_has_private_source": False,
        "same_actor_self_accepted": False,
    }
    result.update({k: True for k in FIELDS})
    return result


class EvidenceContractTests(unittest.TestCase):
    def test_completed_shape_is_not_independent_product_acceptance(self):
        self.assertEqual(classify(valid()), "EVIDENCE_SHAPE_COMPLETE_NOT_INDEPENDENTLY_AUTHENTICATED")

    def test_each_missing_native_fact_fails_closed(self):
        for key in FIELDS:
            with self.subTest(field=key):
                record = valid()
                record[key] = False
                self.assertEqual(classify(record), "NATIVE_EVIDENCE_INCOMPLETE")

    def test_each_unknown_native_fact_fails_closed(self):
        for key in FIELDS:
            with self.subTest(field=key):
                record = valid()
                record.pop(key)
                self.assertEqual(classify(record), "NATIVE_EVIDENCE_INCOMPLETE")

    def test_protocol_only_cannot_promote(self):
        v = valid()
        v["platform_only"] = True
        self.assertEqual(classify(v), "PLATFORM_ONLY")

    def test_public_source_leak_rejected(self):
        for field in ("raw_secrets", "public_runtime_has_private_source"):
            with self.subTest(field=field):
                v = valid()
                v[field] = True
                self.assertEqual(classify(v), "DISCLOSURE_BOUNDARY")

    def test_historical_failure_cannot_be_rewritten(self):
        v = valid()
        v["rewrote_history"] = True
        self.assertEqual(classify(v), "HISTORY_TAMPER")

    def test_missing_source_and_run_provenance(self):
        for field, value in (("run_id", "x"), ("source_sha256", "not-a-sha")):
            with self.subTest(field=field):
                v = valid()
                v[field] = value
                self.assertEqual(classify(v), "PROVENANCE_MISSING")

    def test_self_acceptance_not_authority(self):
        v = valid()
        v["same_actor_self_accepted"] = True
        self.assertEqual(classify(v), "SELF_ACCEPTANCE_FORBIDDEN")

    def test_unknown_schema_or_non_mapping(self):
        v = valid()
        v["schema"] = "unreviewed-v9"
        self.assertEqual(classify(v), "UNSUPPORTED")
        self.assertEqual(classify(None), "UNSUPPORTED")

    def test_input_not_modified(self):
        v = valid()
        original = copy.deepcopy(v)
        classify(v)
        self.assertEqual(v, original)


if __name__ == "__main__":
    unittest.main()

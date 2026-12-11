"""Public-only synthetic R0 regression controls."""
import copy
from datetime import timedelta
import unittest

from tools.rdte.garm_r0_synthetic import fixture, classify

class R0Tests(unittest.TestCase):
    def assert_verdict(self, change, expected):
        item = fixture()
        change(item)
        self.assertEqual(classify(item), expected)

    def test_synthetic_agreement_is_not_release(self):
        self.assert_verdict(lambda x: None, "SYNTHETIC_CONSISTENCY_NOT_RELEASE_APPROVAL")

    def test_missing_field(self):
        self.assert_verdict(lambda x: x.pop("release_authority"), "UNKNOWN")

    def test_extra_field(self):
        self.assert_verdict(lambda x: x.update({"secret": "SYNTHETIC_ONLY"}), "UNKNOWN")

    def test_cannot_claim_native_host(self):
        self.assert_verdict(lambda x: x.update({"native_true_nas_observed": True}), "UNKNOWN")

    def test_cannot_claim_release_authority(self):
        self.assert_verdict(lambda x: x.update({"release_authority": True}), "UNKNOWN")

    def test_cannot_claim_mutation(self):
        self.assert_verdict(lambda x: x.update({"mutation_performed": True}), "UNKNOWN")

    def test_wrong_source(self):
        self.assert_verdict(lambda x: x.update({"source": "site-reader"}), "UNKNOWN")

    def test_wrong_schema(self):
        self.assert_verdict(lambda x: x.update({"schema": "unknown"}), "UNKNOWN")

    def test_replaced_container(self):
        self.assert_verdict(lambda x: x.update({"last_container": "d" * 64}), "IDENTITY_DRIFT")

    def test_missing_container(self):
        self.assert_verdict(lambda x: x.update({"first_container": ""}), "UNKNOWN")

    def test_bad_image_config(self):
        self.assert_verdict(lambda x: x.update({"image_config": "tag:latest"}), "UNKNOWN")

    def test_bad_manifest_digest(self):
        self.assert_verdict(lambda x: x.update({"image_manifest": "g" * 64}), "UNKNOWN")

    def test_stopped(self):
        self.assert_verdict(lambda x: x.update({"app_state": "STOPPED"}), "CONFIGURATION_DRIFT")

    def test_missing_timestamp(self):
        self.assert_verdict(lambda x: x.update({"last_read": ""}), "UNKNOWN")

    def test_time_reversed(self):
        def change(x):
            x["first_read"], x["last_read"] = x["last_read"], x["first_read"]
        self.assert_verdict(change, "TEMPORAL_DRIFT")

    def test_time_over_120_seconds(self):
        self.assert_verdict(lambda x: x.update({"last_read": "2026-01-01T00:05:00+00:00"}), "UNKNOWN")

    def test_non_utc_timestamp(self):
        self.assert_verdict(lambda x: x.update({"last_read": "2026-01-01T01:00:02+01:00"}), "UNKNOWN")

    def test_wrong_app_identity(self):
        self.assert_verdict(lambda x: x.update({"app_id": "foreign"}), "IDENTITY_DRIFT")

if __name__ == "__main__":
    unittest.main()

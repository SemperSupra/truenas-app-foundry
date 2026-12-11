"""Public source-only acceptance for imported disposable GARM F0-F5 probe.

These tests do NOT call TrueNAS, open a listener, create an App or run GARM.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "tools" / "rdte" / "vendor" / "truenas-kvm" / "scripts"
PROBE = SCRIPTS / "truenas_middleware_garm_f0_f5_probe.py"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("public_garm_f0_f5", PROBE)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

IMAGE = "ghcr.io/sempersupra/garm-appliance@sha256:422d1e14ca7477dc043d0e40d2bdf3bddde8041eadee88d8fa7526632d74ae95"
CONTROLLER = "59eeda11e81eb6247c75751521dec7a61db17f4b"
PROVIDER = "9b42592fdf9b1d9b9b9a4f153805b0dfea5bbb90"


class PublishedImageProbeIntake(unittest.TestCase):
    def test_exact_published_public_source_identity(self):
        self.assertEqual(mod.EXPECTED_IMAGE, IMAGE)
        self.assertEqual(mod.EXPECTED_CONTROLLER_SOURCE, CONTROLLER)
        self.assertEqual(mod.EXPECTED_PROVIDER_SOURCE, PROVIDER)
        self.assertEqual(mod.EXPECTED_APP_NAME, "rdte-t6-garm")

    def test_source_has_no_unqualified_live_github_or_host_claims(self):
        source = PROBE.read_text(encoding="utf-8")
        for marker in ('"github_credentials_present": False', '"github_jit_registration_exercised": False',
                       '"physical_truenas_mutation": False', '"capacity_promotion": False',
                       '"secret_values_recorded": False'):
            self.assertIn(marker, source)
        self.assertNotIn("GITHUB_APP_PRIVATE_KEY=", source)
        self.assertNotIn("local-truenas-linux-general", source)

    def test_reconciliation_state_machine(self):
        desired = {"services": {"garm": {"image": IMAGE}}}
        self.assertEqual(mod.reconciliation_action(None, None, desired), "CREATE")
        for state in ("DEPLOYING", "STOPPING"):
            self.assertEqual(mod.reconciliation_action(state, desired, desired), "WAIT")
        for state in ("CRASHED", "ERROR", "UNKNOWN", "PAUSED"):
            self.assertEqual(mod.reconciliation_action(state, desired, desired), "FAIL_CLOSED")
        self.assertEqual(mod.reconciliation_action("RUNNING", None, desired), "FAIL_CLOSED")
        self.assertEqual(mod.reconciliation_action("RUNNING", desired, desired), "NOOP")
        self.assertEqual(mod.reconciliation_action("RUNNING", {"services": {"garm": {"image": "stale"}}}, desired), "UPDATE")

    def test_required_methods_are_explicit(self):
        for method in ("system.version", "app.query", "app.config", "app.create", "app.update",
                       "app.redeploy", "app.stop", "app.start", "app.delete", "pool.dataset.query",
                       "pool.dataset.create", "pool.dataset.delete", "filesystem.mkdir", "filesystem.stat"):
            self.assertIn(method, mod.REQUIRED_METHODS)

    def test_secret_normalization_does_not_retain_input_values(self):
        sample = {"configs": {
            mod.BOOTSTRAP_CONFIG: {"content": "SYNTHETIC_SECRET_MUST_NOT_LEAK"},
            mod.TLS_CERT_CONFIG: {"content": "SYNTHETIC_CERT_MUST_NOT_LEAK"},
            mod.TLS_KEY_CONFIG: {"content": "SYNTHETIC_KEY_MUST_NOT_LEAK"},
        }}
        normalized = mod.normalize_secret_configs(sample)
        self.assertEqual(normalized["configs"][mod.BOOTSTRAP_CONFIG]["content"], mod.BOOTSTRAP_PLACEHOLDER)
        self.assertEqual(normalized["configs"][mod.TLS_CERT_CONFIG]["content"], mod.TLS_PREFIX + mod.TLS_CERT_CONFIG)
        self.assertEqual(normalized["configs"][mod.TLS_KEY_CONFIG]["content"], mod.TLS_PREFIX + mod.TLS_KEY_CONFIG)
        self.assertIn("SYNTHETIC_SECRET_MUST_NOT_LEAK", str(sample))
        self.assertNotIn("SYNTHETIC_SECRET_MUST_NOT_LEAK", str(normalized))

    def test_missing_control_cannot_start_native(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises((OSError, RuntimeError)):
                mod.load_control(pathlib.Path(td), CONTROLLER, "25.04.2.6", "", "", "", "")

    def test_product_client_is_source_only_in_this_test(self):
        self.assertTrue(PROBE.is_file())
        self.assertEqual(mod.SCHEMA, "semper-supra.garm-truenas-f0-f5-control/1")
        self.assertEqual(mod.EXPECTED_FIXTURE_DATASET, "rdtepool/garm-t6")


if __name__ == "__main__":
    unittest.main()

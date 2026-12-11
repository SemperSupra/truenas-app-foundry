"""Public synthetic source-contract checks; no KVM, TrueNAS or site access."""
import tempfile
from pathlib import Path
import unittest

from tools.rdte.validate_garm_disposable_t6_source import HARNESS, PROBE, SCHEMA, assess

IMAGE_A = "ghcr.io/sempersupra/garm-appliance@sha256:" + "a"*64
IMAGE_B = "ghcr.io/sempersupra/garm-appliance@sha256:" + "b"*64


def harness(image=IMAGE_A):
    return (
        'if [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]; then\n'
        '  echo "--foundry-control-dir --foundry-commit"\n'
        'fi\n'
        'elif [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]; then\n'
        '  :\n'
        'fi\n'
        '{"name": "rdte-t6-garm", "image": "' + image + '"}\n'
    )


class ProductT6Preflight(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / HARNESS).parent.mkdir(parents=True)
        (self.root / HARNESS).write_text(harness())
        self.candidate = {"appliance": {"reference": IMAGE_A}}

    def tearDown(self):
        self.temp.cleanup()

    def probe(self):
        (self.root / PROBE).write_text("# public fixture only\n")

    def gate(self):
        return assess(self.root, self.candidate)

    def test_exact_ready_is_not_native(self):
        self.probe()
        r = self.gate()
        self.assertEqual(r["classification"], "SOURCE_PREREQUISITES_PRESENT_NOT_NATIVE")
        self.assertEqual(r["blockers"], [])
        self.assertFalse(r["native_guest_executed"])
        self.assertFalse(r["release_authority"])

    def test_missing_probe_blocks_even_when_image_matches(self):
        r = self.gate()
        self.assertIn("NATIVE_GARM_F0F5_PROBE_NOT_PRESENT", r["blockers"])
        self.assertEqual(r["classification"], "SOURCE_BLOCKED")

    def test_published_candidate_image_drift_blocks(self):
        self.probe()
        self.candidate["appliance"]["reference"] = IMAGE_B
        self.assertIn("GARM_T6_IMAGE_SOURCE_DRIFT", self.gate()["blockers"])

    def test_missing_harness_blocks(self):
        self.probe()
        (self.root / HARNESS).unlink()
        self.assertIn("PINNED_T6_HARNESS_MISSING", self.gate()["blockers"])

    def test_missing_control_source_binding_blocks(self):
        self.probe()
        (self.root / HARNESS).write_text(harness().replace("--foundry-control-dir", "--control-unbound"))
        self.assertIn("T6_SOURCE_CONTROL_ARGUMENT_MISSING", self.gate()["blockers"])

    def test_missing_native_selector_blocks(self):
        self.probe()
        (self.root / HARNESS).write_text(harness().replace(
            'elif [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]',
            'elif [[ "$T6_PRODUCT" == "other" ]]'))
        self.assertIn("GARM_T6_SELECTOR_NOT_BOUND", self.gate()["blockers"])

    def test_duplicate_image_source_blocks(self):
        self.probe()
        (self.root / HARNESS).write_text(harness() + '{"name": "rdte-t6-garm", "image": "' + IMAGE_A + '"}\n')
        self.assertIn("GARM_T6_IMAGE_METADATA_MISSING_OR_AMBIGUOUS", self.gate()["blockers"])

    def test_mutable_image_blocks(self):
        self.probe()
        self.candidate["appliance"]["reference"] = "ghcr.io/sempersupra/garm-appliance:mvp"
        self.assertIn("PINNED_GARM_IMAGE_MISSING_OR_INVALID", self.gate()["blockers"])

    def test_never_native_even_on_blocked(self):
        r = self.gate()
        self.assertEqual(r["schema"], SCHEMA)
        self.assertFalse(r["native_guest_executed"])
        self.assertFalse(r["release_authority"])


if __name__ == "__main__":
    unittest.main()

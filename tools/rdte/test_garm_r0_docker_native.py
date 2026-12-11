"""Public-hosted Docker semantics; all fixture tests are independent of Docker."""
import copy
from datetime import datetime, timezone, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools.rdte import garm_r0_docker_native as d

CID = "a" * 64
CFG = "sha256:" + "b" * 64
REF = "alpine@sha256:" + "c" * 64


def receipt():
    now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
    return {
        "schema": d.SCHEMA, "verdict": d.VERDICT, "source": "PUBLIC_GHA_DOCKER_LOCAL_ONLY",
        "container_id_sha256": "d" * 64, "runtime_config_digest": CFG,
        "registry_reference": REF, "container_running": True,
        "container_identity_stable": True, "before_utc": now.isoformat(),
        "image_utc": (now + timedelta(seconds=1)).isoformat(),
        "after_utc": (now + timedelta(seconds=2)).isoformat(),
        "elapsed_ms": 2000, "native_truenas_observed": False,
        "release_authority": False, "mutation_attempted_on_truenas": False,
    }


class NativeDockerSemantics(unittest.TestCase):
    def test_explicit_native_sequence_with_no_raw_config(self):
        calls = []
        outputs = [f"{CID}|{CFG}|true", CFG + "|" + json.dumps([REF]), f"{CID}|{CFG}|true"]
        def stub(*args):
            calls.append(args)
            return outputs.pop(0)
        with mock.patch.object(d, "dock", side_effect=stub):
            result = d.observe(CID, REF)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][:3], ("inspect", "--type", "container"))
        self.assertEqual(calls[1][:2], ("image", "inspect"))
        self.assertEqual(calls[2], calls[0])
        self.assertEqual(d.validate(result), d.VERDICT)
        self.assertFalse(result["native_truenas_observed"])
        self.assertFalse(result["release_authority"])
        self.assertNotIn(CID, json.dumps(result))  # hash only

    def test_wrong_container_id_fails_before_docker(self):
        with mock.patch.object(d, "dock") as native:
            with self.assertRaisesRegex(d.ObservationError, "EXACT_CONTAINER_ID_REQUIRED"):
                d.observe("short", REF)
            native.assert_not_called()

    def test_mutable_image_ref_fails_before_docker(self):
        with mock.patch.object(d, "dock") as native:
            with self.assertRaisesRegex(d.ObservationError, "PUBLIC_IMMUTABLE_IMAGE_REF_REQUIRED"):
                d.observe(CID, "alpine:latest")
            native.assert_not_called()

    def test_wrong_container_runtime_id(self):
        with self.assertRaisesRegex(d.ObservationError, "CONTAINER_ID_OR_STATE_UNVERIFIED"):
            d.container_fields("d" * 64 + "|" + CFG + "|true", CID)

    def test_stopped_container(self):
        with self.assertRaisesRegex(d.ObservationError, "CONTAINER_ID_OR_STATE_UNVERIFIED"):
            d.container_fields(f"{CID}|{CFG}|false", CID)

    def test_wrong_image_config_digest(self):
        with self.assertRaisesRegex(d.ObservationError, "CONFIG_DIGEST_MISMATCH"):
            d.verify_image("sha256:" + "e"*64 + "|" + json.dumps([REF]), CFG, REF)

    def test_repo_digest_not_present(self):
        with self.assertRaisesRegex(d.ObservationError, "EXPECTED_REGISTRY_DIGEST_ABSENT"):
            d.verify_image(CFG + "|" + json.dumps(["alpine@sha256:" + "d"*64]), CFG, REF)

    def test_repo_digest_empty(self):
        with self.assertRaisesRegex(d.ObservationError, "IMAGE_REPODIGESTS_UNVERIFIED"):
            d.verify_image(CFG + "|[]", CFG, REF)

    def test_repo_digest_duplicates(self):
        with self.assertRaisesRegex(d.ObservationError, "IMAGE_REPODIGESTS_UNVERIFIED"):
            d.verify_image(CFG + "|" + json.dumps([REF, REF]), CFG, REF)

    def test_changed_container_between_reads(self):
        outs = [f"{CID}|{CFG}|true", CFG + "|" + json.dumps([REF]), f"{CID}|{CFG}|false"]
        with mock.patch.object(d, "dock", side_effect=outs):
            with self.assertRaisesRegex(d.ObservationError, "CONTAINER_CHANGED_DURING_OBSERVATION"):
                d.observe(CID, REF)

    def test_native_command_fixed_and_stderr_discarded(self):
        response = mock.Mock(returncode=0, stdout=b"safe", stderr=b"SYNTHETIC_SECRET_MUST_NOT_LEAK")
        with mock.patch.object(d.subprocess, "run", return_value=response) as native:
            self.assertEqual(d.dock("inspect", CID), "safe")
            native.assert_called_once_with([d.DOCKER, "inspect", CID], capture_output=True, check=False, timeout=20)

    def test_failed_native_command_never_leaks_stderr(self):
        response = mock.Mock(returncode=1, stdout=b"", stderr=b"SYNTHETIC_SECRET_MUST_NOT_LEAK")
        with mock.patch.object(d.subprocess, "run", return_value=response):
            with self.assertRaises(d.ObservationError) as err:
                d.dock("inspect", CID)
            self.assertNotIn("SYNTHETIC_SECRET_MUST_NOT_LEAK", str(err.exception))

    def test_valid_synthetic_receipt_is_not_truenas(self):
        self.assertEqual(d.validate(receipt()), d.VERDICT)

    def test_native_truenas_claim_denied(self):
        r = receipt();r["native_truenas_observed"] = True
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_release_approval_claim_denied(self):
        r = receipt();r["release_authority"] = True
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_extra_field_denied(self):
        r = receipt();r["private_config"] = "SYNTHETIC_SECRET_MUST_NOT_LEAK"
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_missing_field_denied(self):
        r = receipt();del r["release_authority"]
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_time_reversed(self):
        r = receipt();r["before_utc"],r["after_utc"]=r["after_utc"],r["before_utc"]
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_elapsed_mismatch(self):
        r = receipt();r["elapsed_ms"]=10000
        self.assertEqual(d.validate(r), "UNKNOWN")

    def test_duplicate_json_key_denied(self):
        with self.assertRaisesRegex(d.ObservationError, "DUPLICATE_RECEIPT_KEY"):
            json.loads('{"release_authority":false,"release_authority":false}',
                       object_pairs_hook=d.reject_duplicate_keys)

    def test_bad_image_manifest_format(self):
        r = receipt();r["registry_reference"]="alpine:latest"
        self.assertEqual(d.validate(r), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()

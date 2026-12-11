"""Generated source controls; actual frozen artifact consumed in producer CI."""
import copy
import hashlib
import io
import json
import tarfile
import unittest
from unittest.mock import patch
import zipfile

import bce_native_consumer as bce
import bce_native_control_input as consumer


GRAPH = b'{"schema_version":"bce-graph-preview-v1","snapshot_id":"synthetic-ui-fixture-only-001","concepts":[{"id":"fixture.media","label":"Media"}]}'


def fixture(change=None):
    graph_sha = consumer.sha(GRAPH)
    blob = hashlib.sha1(b"blob " + str(len(GRAPH)).encode() + b"\0" + GRAPH).hexdigest()
    control = {
        "schema": "bce-frozen-product-control/v1", "classification": "PREPARED_ONLY",
        "scope": "public_synthetic_product_control_only", "source_sha": bce.SOURCE,
        "native_target_requested": bce.TARGET, "admission": "HELD",
        "provider_registered": False, "release_admitted": False,
        "native_registry_manifest": None, "native_guest_image_pull": "NOT_RUN",
        "native_F2_F6": "NOT_RUN",
        "archive": {"repository": "mark-e-deyoung/bitmagnet-concept-explorer",
                    "run": 48747679898, "artifact": 16501779123,
                    "zip_sha256": consumer.SOURCE_ZIP, "tar_sha256": bce.ARCHIVE_SHA,
                    "image_config_id": bce.IMAGE_ID, "verified_layer_count": 2},
        "graph": {"path": "fixtures/graph.json", "git_blob": blob,
                  "sha256": graph_sha, "bytes": len(GRAPH)},
        "runner_registry_manifest": consumer.RUNNER_MANIFEST,
        "runner_runtime_phases": list(consumer.PHASES),
    }
    if change:
        change(control)
    raw = json.dumps(control, sort_keys=True).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in (("control.json", raw), ("fixtures/graph.json", GRAPH)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o444
            tar.addfile(info, io.BytesIO(data))
    pack = out.getvalue()
    receipt = {
        "classification": "PREPARED_ONLY", "source_sha": bce.SOURCE,
        "control_sha256": consumer.sha(raw), "pack_sha256": consumer.sha(pack),
        "pack_bytes": len(pack), "graph_sha256": graph_sha, "native_F2_F6": "NOT_RUN",
        "release_admitted": False,
    }
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as archive:
        archive.writestr("bce-frozen-product-control.tar", pack)
        archive.writestr("control-receipt.json", json.dumps(receipt))
    data = z.getvalue()
    pins = dict(CONTROL_ZIP_SHA=consumer.sha(data), PACK_SHA=consumer.sha(pack),
                CONTROL_SHA=consumer.sha(raw), GRAPH_SHA=graph_sha, GRAPH_BLOB=blob)
    return data, pins


class ConsumerTests(unittest.TestCase):
    def test_exact_seed_plan_refuses_native_authority(self):
        data, pins = fixture()
        with patch.multiple(consumer, **pins):
            result = consumer.prepare(data)
            compose = consumer.seed_compose(data)
            self.assertEqual(result["seed_materialization_identity"], bce.identity(compose))
            self.assertFalse(result["native_apply_authorized"])
            self.assertFalse(result["provider_registered"])
            self.assertEqual(result["native_F2_F6"], "NOT_RUN")
            service = compose["services"]["seed"]
            self.assertEqual(service["network_mode"], "none")
            self.assertEqual(service["user"], "65532:65532")
            self.assertEqual(service["mem_limit"], 67108864)
            self.assertEqual(service["volumes"][0]["source"], bce.MOUNT)
            self.assertEqual(service["volumes"][0]["bind"]["create_host_path"], False)
            self.assertIn("set -C", service["command"][0])
            self.assertEqual(consumer.seed_compose(data), compose)

    def test_frozen_bytes_refused_before_preparation(self):
        data, pins = fixture()
        with patch.multiple(consumer, **pins):
            with self.assertRaisesRegex(bce.ContractError, "ZIP identity drift"):
                consumer.prepare(data+b"x")

    def test_rehashed_control_scope_or_candidate_drift_refused(self):
        for key, value in (("admission", "READY"), ("native_F2_F6", "PASS"),
                           ("provider_registered", True), ("release_admitted", 1),
                           ("native_registry_manifest", consumer.RUNNER_MANIFEST),
                           ("native_target_requested", "25.10.7")):
            data, pins = fixture(lambda d: d.update({key: value}))
            with self.subTest(key=key), patch.multiple(consumer, **pins), self.assertRaises(bce.ContractError):
                consumer.prepare(data)
        data, pins = fixture(lambda d: d["archive"].update(image_config_id="sha256:"+"0"*64))
        with patch.multiple(consumer, **pins), self.assertRaisesRegex(bce.ContractError, "image reference"):
            consumer.prepare(data)

    def test_rehashed_graph_reference_drift_refused(self):
        data, pins = fixture(lambda d: d["graph"].update(bytes=1))
        with patch.multiple(consumer, **pins), self.assertRaisesRegex(bce.ContractError, "graph reference"):
            consumer.prepare(data)


if __name__ == "__main__":
    unittest.main()

"""Public synthetic tests for release-pinned TrueNAS middleware App R0 fields."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools.rdte import validate_garm_r0_middleware_shape as r0

APP = """class AppContainerDetails(BaseModel):
    id: str
    image: str
    state: CONTAINER_STATES

class AppActiveWorkloads(BaseModel):
    container_details: list[AppContainerDetails]

class AppEntry(BaseModel):
    id: NonEmptyString
    name: NonEmptyString
    custom_app: bool
    active_workloads: AppActiveWorkloads
    state: Literal['CRASHED', 'RUNNING']
"""
QUERY = """app_data = {'id': app_name, 'active_workloads': active_workloads, 'state': state}"""


class PinnedSourceTests(unittest.TestCase):
    def test_exact_public_api(self):
        r0.verify_app_api(APP.encode())

    def test_missing_image_reference(self):
        with self.assertRaisesRegex(r0.ContractError, "APP_FIELD_ABSENT_OR_CHANGED"):
            r0.verify_app_api(APP.replace("    image: str\n", "").encode())

    def test_image_type_changed(self):
        with self.assertRaisesRegex(r0.ContractError, "APP_FIELD_ABSENT_OR_CHANGED"):
            r0.verify_app_api(APP.replace("image: str", "image: str | None").encode())

    def test_missing_container_details(self):
        with self.assertRaisesRegex(r0.ContractError, "APP_FIELD_ABSENT_OR_CHANGED"):
            r0.verify_app_api(APP.replace("    container_details: list[AppContainerDetails]\n", "    pass\n").encode())

    def test_missing_custom_app(self):
        with self.assertRaisesRegex(r0.ContractError, "APP_FIELD_ABSENT_OR_CHANGED"):
            r0.verify_app_api(APP.replace("    custom_app: bool\n", "").encode())

    def test_wrong_running_state(self):
        with self.assertRaisesRegex(r0.ContractError, "APP_RUNNING_STATE_ABSENT"):
            r0.verify_app_api(APP.replace("'RUNNING'", "'EXITED'").encode())

    def test_new_digest_field_requires_review(self):
        with self.assertRaisesRegex(r0.ContractError, "NEW_DIGEST_FIELD_REQUIRES_INDEPENDENT_REVIEW"):
            r0.verify_app_api(APP.replace("    image: str", "    image: str\n    image_digest: str").encode())


    def test_syntactically_invalid_source_denied(self):
        with self.assertRaisesRegex(r0.ContractError, "INVALID_UPSTREAM_APP_API"):
            r0.verify_app_api(APP.replace("class AppEntry(BaseModel):", "class AppEntry(BaseModel").encode())

    def test_query_source_shape(self):
        r0.verify_query(QUERY.encode())

    def test_query_missing_active_workloads(self):
        with self.assertRaisesRegex(r0.ContractError, "QUERY_READBACK_SHAPE_CHANGED"):
            r0.verify_query(QUERY.replace("'active_workloads': active_workloads", "'data': x").encode())

    def test_source_blob_exact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rel = Path("sample.py")
            (root / rel).write_bytes(APP.encode())
            self.assertEqual(r0.read_source(root, rel, r0.git_blob(APP.encode())), APP.encode())

    def test_source_blob_drift_denied(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sample.py").write_bytes(APP.encode())
            with self.assertRaisesRegex(r0.ContractError, "EXACT_SOURCE_BLOB_MISMATCH"):
                r0.read_source(root, Path("sample.py"), "0" * 40)

    def test_mock_exact_public_source_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            version = "25.04.1"
            api_dir = r0.SOURCES[version][0]
            pth = root / r0.API_ROOT / api_dir / "app.py"
            qth = root / r0.QUERY_PATH
            pth.parent.mkdir(parents=True)
            qth.parent.mkdir(parents=True)
            pth.write_bytes(APP.encode())
            qth.write_bytes(QUERY.encode())
            profile = root / "profile.json"
            profile.write_text(json.dumps({
                "truenas_version": version, "middleware": {"commit": "f" * 40}
            }))
            with mock.patch.dict(r0.SOURCES, {version: (api_dir, r0.git_blob(APP.encode()), r0.git_blob(QUERY.encode()))}):
                response = mock.Mock(returncode=0, stdout="f" * 40 + "\n")
                with mock.patch.object(r0.subprocess, "run", return_value=response):
                    result = r0.verify(profile, root)
            self.assertEqual(result["classification"], "EXACT_PUBLIC_SOURCE_SHAPE_ONLY")
            self.assertFalse(result["native_truenas_observed"])
            self.assertFalse(result["release_authority"])

    def test_wrong_git_commit_denied(self):
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td) / "p.json"
            profile.write_text(json.dumps({"truenas_version": "25.04.1", "middleware": {"commit": "a" * 40}}))
            response = mock.Mock(returncode=0, stdout="b" * 40 + "\n")
            with mock.patch.object(r0.subprocess, "run", return_value=response):
                with self.assertRaisesRegex(r0.ContractError, "UPSTREAM_SOURCE_COMMIT_MISMATCH"):
                    r0.verify(profile, Path(td))

    def test_unknown_release_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td) / "p.json"
            profile.write_text(json.dumps({"truenas_version": "1999.1", "middleware": {"commit": "a" * 40}}))
            with self.assertRaisesRegex(r0.ContractError, "UNSUPPORTED_RELEASE"):
                r0.verify(profile, Path(td))


if __name__ == "__main__":
    unittest.main()

"""Public-hosted disposable Docker negative controls; mocks never reach a host."""
import contextlib
import io
from unittest import mock
import unittest

from tools.rdte import garm_r0_docker_drift as d

CID = "a" * 64
CONFIG = "sha256:" + "b" * 64
REF = "alpine@sha256:" + "c" * 64


class DockerDriftCases(unittest.TestCase):
    def driver(self, *, reads=None, effects=None):
        if reads is None:
            reads = [
                f"{CID}|{CONFIG}|true",
                f'{CONFIG}|["{REF}"]',
                f"{CID}|{CONFIG}|false",
            ]
        if effects is None:
            effects = [CID, ""]
        with mock.patch.object(d, "execute", side_effect=effects) as execute, \
             mock.patch.object(d.observer, "dock", side_effect=reads) as inspect, \
             mock.patch.object(d.subprocess, "run") as cleanup:
            result = d.induce_drift(REF)
            self.assertEqual(result, d.PASS)
            self.assertEqual(inspect.call_count, 3)
            self.assertEqual(execute.call_count, 2)
            stop = execute.call_args_list[1].args[0]
            self.assertEqual(stop, ["stop", "-t", "0", CID])
            self.assertEqual(cleanup.call_args.args[0], [d.DOCKER, "rm", "-f", CID])

    def test_exact_native_stop_between_image_and_last_read(self):
        self.driver()

    def test_wrong_public_image_rejected_before_operation(self):
        with mock.patch.object(d, "execute") as execute:
            with self.assertRaisesRegex(d.DriftTestError, "PUBLIC_IMMUTABLE_IMAGE_REF_REQUIRED"):
                d.induce_drift("alpine:latest")
            execute.assert_not_called()

    def test_observer_false_positive_caught(self):
        with mock.patch.object(d, "execute", side_effect=[CID, ""]), \
             mock.patch.object(d.observer, "dock", side_effect=[
                 f"{CID}|{CONFIG}|true", f'{CONFIG}|["{REF}"]', f"{CID}|{CONFIG}|true"
             ]), mock.patch.object(d.subprocess, "run"):
            with self.assertRaisesRegex(d.DriftTestError, "DRIFT_UNSAFELY_ACCEPTED"):
                d.induce_drift(REF)

    def test_unrelated_observer_failure_is_not_drift_pass(self):
        with mock.patch.object(d, "execute", side_effect=[CID, ""]), \
             mock.patch.object(d.observer, "dock", side_effect=[
                 f"{CID}|{CONFIG}|true", f'{CONFIG}|["{REF}"]',
                 d.observer.ObservationError("DOCKER_READ_FAILED")
             ]), mock.patch.object(d.subprocess, "run"):
            with self.assertRaisesRegex(d.DriftTestError, "DRIFT_NOT_CLASSIFIED_AS_CHANGED"):
                d.induce_drift(REF)

    def test_failed_stop_not_a_pass(self):
        with mock.patch.object(d, "execute", side_effect=[
             CID, d.DriftTestError("DISPOSABLE_CONTAINER_OPERATION_FAILED")
             ]), mock.patch.object(d.observer, "dock", side_effect=[
                 f"{CID}|{CONFIG}|true", f'{CONFIG}|["{REF}"]',
             ]), mock.patch.object(d.subprocess, "run"):
            with self.assertRaisesRegex(d.DriftTestError, "DISPOSABLE_CONTAINER_OPERATION_FAILED"):
                d.induce_drift(REF)

    def test_read_failed_before_mutation_not_a_pass(self):
        with mock.patch.object(d, "execute", return_value=CID), \
             mock.patch.object(d.observer, "dock", side_effect=d.observer.ObservationError("DOCKER_READ_FAILED")), \
             mock.patch.object(d.subprocess, "run"):
            with self.assertRaisesRegex(d.DriftTestError, "DRIFT_INJECTION_DID_NOT_RUN"):
                d.induce_drift(REF)

    def test_output_never_contains_unexpected_native_error(self):
        with mock.patch.object(d, "induce_drift", side_effect=RuntimeError("SYNTHETIC_SECRET_MUST_NOT_LEAK")), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            with mock.patch("sys.argv", ["drift", "--expected-ref", REF]):
                self.assertEqual(d.main(), 2)
        self.assertIn("PUBLIC_DOCKER_DRIFT_HOLD", err.getvalue())
        self.assertNotIn("SYNTHETIC_SECRET_MUST_NOT_LEAK", err.getvalue())


if __name__ == "__main__":
    unittest.main()

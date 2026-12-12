"""Native API-shaped synthetic callbacks; no real middleware or registry."""
import copy
import unittest
from unittest.mock import patch

import bce_native_consumer as bce
import bce_native_control_input as control
import bce_native_transport_binding as transport
from test_bce_native_control_input import fixture


class Harness:
    def __init__(self, p):
        self.p = p
        self.calls = []
        self.verifications = []
        self.version = bce.TARGET
        self.status = {"status": "RUNNING"}
        self.registry = [{"id": transport.REGISTRY_APP, "name": transport.REGISTRY_APP,
                          "state": "RUNNING", "custom_app": True}]
        self.compose = copy.deepcopy(p["registry_compose"])
        self.images = []
        self.job = {"id": 9, "method": "app.image.pull", "state": "SUCCESS",
                    "arguments": [{"image": p["guest_ref"], "auth_config": None}]}
        self.verifier = {"classification": "RUNNER_REGISTRY_BYTES_VERIFIED",
                         "scope": "public_disposable_runner_loopback_only",
                         "source_sha": bce.SOURCE, "archive_sha256": bce.ARCHIVE_SHA,
                         "manifest_digest": p["manifest_digest"], "manifest_config_id": bce.IMAGE_ID,
                         "verified_layer_count": 2, "native_guest_image_pull": "NOT_RUN",
                         "native_F2_F6": "NOT_RUN", "release_admitted": False}

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        expected = {"system.version": [], "docker.status": [],
                    "app.query": [[["id", "=", transport.REGISTRY_APP]]],
                    "app.config": [transport.REGISTRY_APP],
                    "app.image.query": [[["id", "=", bce.IMAGE_ID]]],
                    "core.get_jobs": [[["id", "=", 9]], {"get": True}]}
        if method not in expected or params != expected[method]:
            raise RuntimeError("unexpected method or argument")
        return copy.deepcopy({"system.version": self.version, "docker.status": self.status,
                              "app.query": self.registry, "app.config": self.compose,
                              "app.image.query": self.images, "core.get_jobs": self.job}[method])

    def verify(self, digest):
        self.verifications.append(digest)
        return copy.deepcopy(self.verifier)

    def complete_fixture_pull(self):
        self.images = [{"id": bce.IMAGE_ID, "repo_digests": [self.p["guest_ref"]]}]


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.raw, pins = fixture()
        patcher = patch.multiple(control, **pins)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.p = transport.plan(self.raw)
        self.exp = dict(zip(transport.OCCURRENCE, (str(n)*64 for n in range(1,5))))
        self.exp.update(session_identity="fixture-session", before_id="before", after_id="after")

    def before(self, f, exp=None):
        return transport.observe_before(self.raw, self.exp if exp is None else exp,
                                        call=f.call, verify_registry=f.verify)

    def after(self, f, receipt, job=9, exp=None):
        return transport.observe_after(self.raw, self.exp if exp is None else exp, receipt, job,
                                       call=f.call, verify_registry=f.verify)

    def test_fixed_plan_donor_and_caps_not_admission(self):
        self.assertEqual(self.p, transport.plan(self.raw))
        self.assertEqual(self.p["qemu_hostfwd"], "hostfwd=tcp:127.0.0.1:15431-:15431")
        self.assertEqual(self.p["registry_app"], "rdte-bce-registry")
        self.assertEqual(self.p["pull_intent"], {"method": "app.image.pull",
                                                "params": [{"image": self.p["guest_ref"]}]})
        self.assertEqual(self.p["manifest_digest"], control.RUNNER_MANIFEST)
        self.assertEqual(self.p["resource_caps_not_measurement"]["native_guest_budget"], "UNKNOWN")
        self.assertFalse(self.p["native_apply_authorized"])
        self.assertFalse(self.p["provider_registered"])
        with self.assertRaises(bce.ContractError):
            transport.plan(self.raw+b"x")

    def test_readonly_before_after_exact_job_and_inventory(self):
        f = Harness(self.p)
        before = self.before(f)
        self.assertEqual(before["image_inventory"], "ABSENT")
        f.complete_fixture_pull()
        result = self.after(f, before)
        self.assertEqual(result["image_inventory"], "MATCHED")
        self.assertEqual(result["classification"], "TRANSPORT_OBSERVATIONS_CONSISTENT_NOT_ADMITTED")
        self.assertEqual(result["native_guest_image_pull"], "NOT_RUN")
        self.assertEqual(result["registry_cleanup"], "UNKNOWN")
        self.assertFalse(result["native_execution_proven"])
        self.assertFalse(result["native_apply_authorized"])
        self.assertFalse(result["provider_registered"])
        self.assertEqual(f.verifications, [control.RUNNER_MANIFEST]*2)
        self.assertEqual(sum(m=="app.image.query" for m,_ in f.calls), 4)
        self.assertEqual(sum(m=="core.get_jobs" for m,_ in f.calls), 1)
        self.assertNotIn("app.image.pull", [m for m,_ in f.calls])

    def test_before_refuses_wrong_target_registry_config_and_existing_image(self):
        for kind in ("target", "docker", "registry", "config", "preexisting", "verifier"):
            f = Harness(self.p)
            if kind == "target": f.version = "25.10.7"
            if kind == "docker": f.status["status"] = "STOPPED"
            if kind == "registry": f.registry[0]["custom_app"] = False
            if kind == "config": f.compose["services"]["registry"]["read_only"] = False
            if kind == "preexisting": f.complete_fixture_pull()
            if kind == "verifier": f.verifier["verified_layer_count"] = True
            with self.subTest(kind=kind), self.assertRaises(bce.ContractError):
                self.before(f)

    def test_after_refuses_job_identity_state_arguments_and_wrong_image(self):
        for kind in ("id", "bool_id", "method", "state", "args", "auth", "absent",
                     "foreign", "duplicate_digest", "duplicate_row", "manifest"):
            f = Harness(self.p)
            before = self.before(f)
            f.complete_fixture_pull()
            if kind == "id": f.job["id"] = 10
            if kind == "bool_id": f.job["id"] = True
            if kind == "method": f.job["method"] = "app.create"
            if kind == "state": f.job["state"] = "RUNNING"
            if kind == "args": f.job["arguments"][0]["image"] = "foreign:latest"
            if kind == "auth": f.job["arguments"][0]["auth_config"] = {"username": "x"}
            if kind == "absent": f.images = []
            if kind == "foreign": f.images[0]["id"] = "sha256:" + "f"*64
            if kind == "duplicate_digest": f.images[0]["repo_digests"] *= 2
            if kind == "duplicate_row": f.images *= 2
            if kind == "manifest": f.images[0]["repo_digests"] = ["foreign@sha256:"+"a"*64]
            with self.subTest(kind=kind), self.assertRaises(bce.ContractError):
                self.after(f, before)
            self.assertEqual(sum(m=="core.get_jobs" for m,_ in f.calls), 1)

    def test_occurrence_and_predecessor_drift_refused_without_callbacks(self):
        f = Harness(self.p)
        for key,value in (("attempt_sha256", "0"*64), ("boot_identity_sha256", []),
                          ("session_identity", " "), ("after_id", "before")):
            exp = dict(self.exp, **{key: value})
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                self.before(f, exp)
        self.assertEqual(f.calls, [])
        before = self.before(f)
        f.complete_fixture_pull()
        count = len(f.calls)
        for key,value in (("native_apply_authorized", True), ("image_inventory", "MATCHED"),
                          ("manifest_digest", bce.IMAGE_ID)):
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                self.after(f, dict(before, **{key: value}))
        with self.assertRaises(bce.ContractError):
            self.after(f, before, exp=dict(self.exp, boot_identity_sha256="f"*64))
        for job in (True, 0, "9", None):
            with self.assertRaises(bce.ContractError):
                self.after(f, before, job=job)
        self.assertEqual(len(f.calls), count)

    def test_drift_between_before_and_after_readbacks_and_callback_redaction(self):
        f = Harness(self.p)
        original = f.verify
        def appeared(digest):
            f.complete_fixture_pull()
            return original(digest)
        f.verify = appeared
        with self.assertRaises(bce.ContractError):
            self.before(f)
        f = Harness(self.p)
        before = self.before(f)
        f.complete_fixture_pull()
        original = f.verify
        def vanished(digest):
            f.images = []
            return original(digest)
        f.verify = vanished
        with self.assertRaises(bce.ContractError):
            self.after(f, before)
        f = Harness(self.p)
        def fail(digest):
            raise RuntimeError("synthetic-secret-not-for-receipt")
        f.verify = fail
        with self.assertRaises(bce.ContractError) as caught:
            self.before(f)
        self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_verifier_types_and_wrong_scope_refused(self):
        for key,value in (("verified_layer_count", 2.0), ("release_admitted", 0),
                          ("native_guest_image_pull", "PASS"), ("manifest_config_id", control.RUNNER_MANIFEST),
                          ("scope", "native_guest"), ("manifest_digest", bce.IMAGE_ID)):
            f = Harness(self.p)
            f.verifier[key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                self.before(f)


if __name__ == "__main__":
    unittest.main()

"""Mocked, source-only regression checks; no sockets, native guests or external calls."""
import argparse
import contextlib
import copy
import errno
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "vendor/truenas-kvm/scripts"
sys.path.insert(0, str(SCRIPTS))
import garm_f0f5_strict_observation as obs
import truenas_middleware_garm_f0_f5_strict_probe as probe


def err(number, name, request_id="1"):
    return {"msg": "result", "id": request_id, "error": {
        "error": number, "errname": name, "reason": "SYNTHETIC_SECRET_MARKER",
        "trace": "SYNTHETIC_SECRET_MARKER", "extra": ["SYNTHETIC_SECRET_MARKER"]}}


class ObservationTests(unittest.TestCase):
    def test_exact_empty_list_only(self):
        self.assertIsNone(obs.exact_optional([], obs.APP))
        for value in (None, {}, "", False, 0, (), [None], [{}],
                      [{"id":"other"}], [{"id":obs.APP},{"id":obs.APP}]):
            with self.subTest(value=value), self.assertRaises(obs.ObservationError):
                obs.exact_optional(value, obs.APP)

    def test_alternate_control_bytes_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            for name in obs.CONTROL_FILES:
                p=Path(td)/name
                p.write_text("{}")
                with self.subTest(name=name), self.assertRaises(obs.ObservationError):
                    obs.load_pinned_control_file(p)

    def test_exact_single_identity(self):
        self.assertEqual(obs.exact_optional([{"id":obs.APP}],obs.APP),{"id":obs.APP})

    def test_typed_missing_mount(self):
        def call(method, params):
            self.assertEqual((method, params), ("filesystem.stat", [obs.ROOT]))
            return obs.decode_reply(err(errno.ENOENT,"ENOENT"),"1",method)
        self.assertTrue(obs.confirmed_mount_absent(call))

    def test_no_other_error_means_absence(self):
        for number,name in ((errno.EACCES,"EACCES"),(errno.EIO,"EIO"),
                            (errno.ENOENT,"EACCES"),(True,"ENOENT"),("2","ENOENT")):
            def call(method, params):
                return obs.decode_reply(err(number,name),"1",method)
            with self.subTest(number=number,name=name), self.assertRaises(obs.ObservationError) as cm:
                obs.confirmed_mount_absent(call)
            self.assertNotIn("SYNTHETIC_SECRET_MARKER",str(cm.exception))

    def test_generic_and_transport_errors_propagate(self):
        for e in (RuntimeError("untyped"), TimeoutError("transport")):
            with self.subTest(e=e), self.assertRaises(type(e)):
                obs.confirmed_mount_absent(lambda *_: (_ for _ in ()).throw(e))

    def test_existing_mount_not_absent(self):
        self.assertFalse(obs.confirmed_mount_absent(lambda *_: {"type":"DIRECTORY"}))
        for value in (None, [], False, "missing"):
            with self.subTest(value=value), self.assertRaises(obs.ObservationError):
                obs.confirmed_mount_absent(lambda *_: value)

    def test_wire_reply_shape(self):
        for message in (None, {}, {"msg":"result","id":"2","result":[]},
                        {"msg":"result","id":"1","error":None},
                        {"msg":"result","id":"1","result":[],"error":{}},
                        {"msg":"result","id":"1"}):
            with self.subTest(message=message), self.assertRaises(obs.ObservationError):
                obs.decode_reply(message,"1","app.query")
        self.assertEqual(obs.decode_reply({"msg":"result","id":"1","result":[]},"1","app.query"),[])

    def test_failure_after_dispatch_is_never_clean(self):
        for attempted in (False,True):
            witness = obs.failure_cleanup(attempted)
            self.assertFalse(witness["zero_residue"])
            self.assertFalse(witness["automatic_retry_allowed"])
            self.assertEqual(witness["cleanup_status"],"RECONCILIATION_REQUIRED" if attempted else "UNVERIFIED")

    def test_absence_requires_all_three_explicit_booleans(self):
        good={"app_absent":True,"fixture_dataset_absent":True,"fixture_mountpoint_absent":True}
        self.assertTrue(obs.all_absent(good))
        for key in good:
            for value in (False,None,1,"true"):
                with self.subTest(key=key,value=value):
                    self.assertFalse(obs.all_absent({**good,key:value}))
            bad=good.copy();del bad[key];self.assertFalse(obs.all_absent(bad))


class ProbeFailureTests(unittest.TestCase):
    def fixture(self):
        return {"target":{"profile_id":"synthetic","profile_path":obs.PROFILE,
            "profile_git_blob_sha":obs.PROFILE_BLOB,"middleware_commit":obs.MIDDLEWARE},
            "foundry_ref":obs.FOUNDRY_REF,"appliance_reference":obs.IMAGE,
            "deployment_artifact_sha256":"b"*64,"materialization_identity":"synthetic"}, {}

    def run_mock(self, fault):
        events=[]
        class Socket:
            def __init__(self,*args,**kwargs):
                self.message=None; self.dataset=False
            def send_json(self,m):
                if m.get("msg")=="connect":
                    self.message={"msg":"connected"};return
                method=m["method"];events.append(method);rid=m["id"]
                if method=="auth.login_ex": value={"response_type":"SUCCESS"}
                elif method=="system.version": value=obs.SYSTEM_VERSION
                elif method=="core.get_methods": value={k:{} for k in probe.REQUIRED_METHODS}
                elif method=="app.query": value={} if fault=="malformed_query" else []
                elif method=="pool.dataset.query": value=[]
                elif method=="filesystem.stat":
                    self.message=err(errno.EACCES,"EACCES",rid) if fault=="denied_stat" else err(errno.ENOENT,"ENOENT",rid)
                    return
                elif method=="pool.dataset.create":
                    self.dataset=True
                    if fault=="lost_dataset_ack": raise TimeoutError("SYNTHETIC_SECRET_MARKER")
                    value={"id":obs.DATASET}
                elif method=="filesystem.mkdir": value={"path":probe.EXPECTED_CONFIG_DIR}
                elif method=="app.create":
                    if fault=="lost_app_ack": raise TimeoutError("SYNTHETIC_SECRET_MARKER")
                    value=True  # boolean is not a job ID
                else: raise AssertionError("unexpected call")
                self.message={"msg":"result","id":rid,"result":value}
            def recv_json(self): return self.message
            def close(self):
                if fault=="close_error": raise RuntimeError("SYNTHETIC_SECRET_MARKER")

        with tempfile.TemporaryDirectory() as td:
            p=Path(td);(p/"pw").write_text("synthetic")
            args=["probe","--port","1","--service-port","2","--password-file",str(p/"pw"),
                  "--control-dir",str(p),"--foundry-commit",obs.FOUNDRY_REF,
                  "--target-version",obs.TARGET,"--expected-system-version",obs.SYSTEM_VERSION,
                  "--expected-middleware-commit",obs.MIDDLEWARE,"--expected-profile-path",obs.PROFILE,
                  "--expected-profile-blob",obs.PROFILE_BLOB,"--out",str(p/"receipt.json")]
            if fault=="wrong_target": args[args.index("--target-version")+1]="25.10.7"
            if fault=="wrong_source": args[args.index("--foundry-commit")+1]="a"*40
            with patch.object(sys,"argv",args), patch.object(probe,"WebSocket",Socket), \
                    patch.object(probe,"load_control",return_value=self.fixture()), \
                    patch.object(probe,"build_ephemeral_runtime_compose",return_value=({},{})), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                rc=probe.main()
            receipt=json.loads((p/"receipt.json").read_text())
            self.assertEqual(rc,2)
            self.assertNotIn("SYNTHETIC_SECRET_MARKER",stdout.getvalue())
            self.assertNotIn("SYNTHETIC_SECRET_MARKER",json.dumps(receipt))
            self.assertFalse(receipt["oracleSatisfied"])
            self.assertFalse(receipt["cleanup"]["zero_residue"])
            self.assertFalse(receipt["cleanup"]["automatic_retry_allowed"])
            self.assertFalse(any(m.endswith(".delete") for m in events))
            return receipt,events

    def test_preconditions_refuse_before_mutation(self):
        for fault in ("malformed_query","denied_stat","wrong_target","wrong_source"):
            with self.subTest(fault=fault):
                receipt,events=self.run_mock(fault)
                self.assertFalse(receipt["cleanup"]["mutation_attempted"])
                self.assertFalse(set(events)&obs.MUTATING_METHODS)

    def test_lost_create_ack_and_invalid_job_id(self):
        for fault in ("lost_dataset_ack","lost_app_ack","invalid_job_id","close_error"):
            with self.subTest(fault=fault):
                receipt,events=self.run_mock(fault)
                self.assertTrue(receipt["cleanup"]["mutation_attempted"])
                self.assertEqual(receipt["cleanup"]["cleanup_status"],"RECONCILIATION_REQUIRED")


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.binding={"session_id":"fixture-session","capsule_id":"fixture-garm",
                      "foundry_commit":obs.FOUNDRY_REF,"manifest_sha256":"b"*64,
                      "target_version":obs.TARGET,"appliance":obs.IMAGE,
                      "app_name":obs.APP,"dataset":obs.DATASET,"guest_service_port":30880,
                      "control_file_sha256":obs.CONTROL_SHA256}
        self.absent={"app_absent":True,"fixture_dataset_absent":True,"fixture_mountpoint_absent":True}
        self.r={"schema":"truenas-garm-controller-f0-f5/v2","classification":"PRODUCT_SUPPORTED_MEMBRANE_REQUIRED",
                "target_version":obs.TARGET,"expected_version":obs.SYSTEM_VERSION,
                "foundry_commit":obs.FOUNDRY_REF,"app_name":obs.APP,"appliance":obs.IMAGE,
                "controller_source":obs.CONTROLLER,"provider_source":obs.PROVIDER,
                "oracleSatisfied":True,"f0_f5_complete":True,
                "github_credentials_present":False,"github_jit_registration_exercised":False,
                "physical_truenas_mutation":False,"capacity_promotion":False,"secret_values_recorded":False,
                "f0":{"system_version":obs.SYSTEM_VERSION,"middleware_commit":obs.MIDDLEWARE,
                      "profile_id":"truenas-scale-25.04.2.6-materialization",
                      "profile_path":obs.PROFILE,"profile_git_blob_sha":obs.PROFILE_BLOB,
                      "foundry_ref":obs.FOUNDRY_REF,"appliance":obs.IMAGE,"required_methods_present":True},
                "ui_tls_identity_verified":False,
                "namespace_before":self.absent.copy(),
                "f1":{"control_file_sha256":obs.CONTROL_SHA256,
                      "retained_compose_sha256":obs.COMPOSE_SHA256,
                      "deployment_artifact_sha256":obs.DEPLOYMENT_SHA256,
                      "materialization_identity":obs.MATERIALIZATION_ID},
                "f2":{"app_running":True,"compose_readback_exact":True,
                      "persistent_state":{"config_toml_size_positive":True,"garm_db_size_positive":True},
                      "https_ui_status":200},
                "f3":{"stop_start_pass":True,"update_redeploy_pass":True,"compose_identity_preserved":True,
                      "restart_persistent_state":{"config_toml_size_positive":True,"garm_db_size_positive":True},
                      "redeploy_persistent_state":{"config_toml_size_positive":True,"garm_db_size_positive":True},
                      "https_ui_status":200},
                "f4":{"second_plan_action":"NOOP","inflight_policy":"WAIT","ambiguous_policy":"FAIL_CLOSED"},
                "f5":{"external_dataset_retained_across_app_delete":True,
                      "persistent_state_after_reinstall":{"config_toml_size_positive":True,"garm_db_size_positive":True},
                      "https_ui_status":200,"post_reinstall_action":"NOOP"},
                "cleanup":{"namespace_readback":self.absent.copy(),"owned_namespace_absent":True,
                           "zero_residue":False,"platform_health_verified":False}}
        self.ind={"binding":self.binding.copy(),"namespace_readback":self.absent.copy(),
                  "source":"independent-session-membrane","no_inflight_jobs":True,
                  "namespace_exclusive":True,"resource_guardrail_satisfied":True,
                  "platform_healthy":True,"zero_unintended_residue":True}

    def test_consistent_is_not_admission(self):
        self.assertEqual(obs.receipt_gate(self.r,self.ind,self.binding),"CONSISTENT_READS_NOT_ADMISSION")

    def test_provider_supported_alone_is_insufficient(self):
        self.assertEqual(obs.receipt_gate(self.r,None,self.binding),"INDEPENDENT_MEMBRANE_REQUIRED")
        self.assertEqual(obs.receipt_gate(self.r,self.r,self.binding),"INDEPENDENT_MEMBRANE_REQUIRED")

    def test_wrong_identity_or_legacy_schema(self):
        for k,v in (("schema","truenas-garm-controller-f0-f5/v1"),("classification","SUPPORTED"),("appliance","mutable"),
                    ("foundry_commit","c"*40),("oracleSatisfied",1),("f0_f5_complete",None),
                    ("github_credentials_present",None)):
            with self.subTest(k=k):
                self.assertEqual(obs.receipt_gate({**self.r,k:v},self.ind,self.binding),"PRODUCT_UNVERIFIED")

    def test_no_inferred_health_or_cleanup(self):
        for k in ("no_inflight_jobs","namespace_exclusive","resource_guardrail_satisfied",
                  "platform_healthy","zero_unintended_residue"):
            for value in (False,None,1):
                with self.subTest(k=k,value=value):
                    self.assertEqual(obs.receipt_gate(self.r,{**self.ind,k:value},self.binding),"INDEPENDENT_MEMBRANE_REQUIRED")
        for key in self.absent:
            bad=copy.deepcopy(self.r);bad["cleanup"]["namespace_readback"][key]=False
            self.assertEqual(obs.receipt_gate(bad,self.ind,self.binding),"CLEANUP_UNVERIFIED")

    def test_no_empty_phase_or_incomplete_positive_evidence(self):
        for i in range(1,6):
            with self.subTest(i=i):
                self.assertEqual(obs.receipt_gate({**self.r,"f"+str(i):{}},self.ind,self.binding),"PRODUCT_UNVERIFIED")
        for phase,key,value in (("f1","retained_compose_sha256","invalid"),("f2","app_running",1),
                                ("f3","https_ui_status",503),("f4","second_plan_action","UPDATE"),
                                ("f5","post_reinstall_action","CREATE")):
            with self.subTest(phase=phase):
                bad=copy.deepcopy(self.r);bad[phase][key]=value
                self.assertEqual(obs.receipt_gate(bad,self.ind,self.binding),"PRODUCT_UNVERIFIED")

    def test_ui_liveness_not_identity(self):
        self.assertEqual(obs.receipt_gate({**self.r,"ui_tls_identity_verified":True},self.ind,self.binding),"PRODUCT_UNVERIFIED")

    def test_fixed_resource_identity_and_session_binding(self):
        for k,v in (("app_name","other"),("dataset","other"),("guest_service_port",30881),
                    ("target_version","25.10.7"),("manifest_sha256","invalid"),
                    ("control_file_sha256","e"*64),("foundry_commit","c"*40)):
            with self.subTest(k=k):
                self.assertEqual(obs.receipt_gate(self.r,self.ind,{**self.binding,k:v}),"IDENTITY_UNVERIFIED")
        self.assertEqual(obs.receipt_gate(self.r,{**self.ind,"binding":{**self.binding,"session_id":"other"}},self.binding),"INDEPENDENT_MEMBRANE_REQUIRED")

    def test_donor_preserved(self):
        donor=(SCRIPTS/"truenas_middleware_garm_f0_f5_probe.py").read_bytes()
        self.assertEqual(hashlib.sha1(b"blob "+str(len(donor)).encode()+b"\0"+donor).hexdigest(),
                         "0e0320d05fd0ec1799ddf69c09f9a454320e3026")


if __name__=="__main__":
    unittest.main()

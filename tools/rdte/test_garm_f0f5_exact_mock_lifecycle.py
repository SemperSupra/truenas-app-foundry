"""Exercise the actual successor with the exact archived public control and a fake guest.

Every middleware operation is simulated in memory. No real network, filesystem
mutation on TrueNAS, subprocess, guest, runner registration or site use.
"""
import contextlib
import copy
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent/"vendor/truenas-kvm/scripts"))
import garm_f0f5_strict_observation as obs
import truenas_middleware_garm_f0_f5_strict_probe as probe


class MockGuest:
    def __init__(self, fault):
        self.fault=fault
        self.events=[]
        self.message=None
        self.dataset=False
        self.final_dataset_delete=False
        self.app=None
        self.compose=None
        self.job_id=0

    def send_json(self,m):
        if m["msg"]=="connect":
            self.message={"msg":"connected"}
            return
        method=m["method"]; params=m["params"]; rid=m["id"]
        self.events.append(method)
        if method=="auth.login_ex": value={"response_type":"SUCCESS"}
        elif method=="system.version": value=obs.SYSTEM_VERSION
        elif method=="core.get_methods": value={k:{} for k in probe.REQUIRED_METHODS}
        elif method=="app.query":
            value=[] if self.app is None else [copy.deepcopy(self.app)]
            if self.final_dataset_delete and self.fault=="final_app_malformed": value=None
        elif method=="pool.dataset.query":
            value=[{"id":obs.DATASET}] if self.dataset else []
            if self.final_dataset_delete and self.fault=="final_dataset_wrong_identity": value=[{"id":"other"}]
        elif method=="filesystem.stat":
            if params==[obs.ROOT] and not self.dataset:
                code,name=(errno.EACCES,"EACCES") if self.final_dataset_delete and self.fault=="final_stat_denied" else (errno.ENOENT,"ENOENT")
                self.message={"msg":"result","id":rid,"error":{"error":code,"errname":name,
                              "reason":"SYNTHETIC_SECRET_MARKER","trace":"SYNTHETIC_SECRET_MARKER"}}
                return
            value={"size":42,"type":"DIRECTORY"}
        elif method=="pool.dataset.create":
            self.dataset=True;value={"id":obs.DATASET}
        elif method=="filesystem.mkdir": value={"path":probe.EXPECTED_CONFIG_DIR}
        elif method=="app.create":
            self.compose=copy.deepcopy(params[0]["custom_compose_config"])
            self.app={"id":obs.APP,"state":"RUNNING","custom_app":True,
                      "active_workloads":{"container_details":[{"service_name":"garm",
                      "image":obs.IMAGE,"state":"running"}]}}
            value=self.new_job()
        elif method=="app.config": value=copy.deepcopy(self.compose)
        elif method=="app.stop":
            self.app["state"]="STOPPED";value=self.new_job()
        elif method=="app.start":
            self.app["state"]="RUNNING";value=self.new_job()
        elif method=="app.update":
            self.compose=copy.deepcopy(params[1]["custom_compose_config"]);value=self.new_job()
        elif method=="app.redeploy": value=self.new_job()
        elif method=="app.delete":
            self.app=None;value=self.new_job()
        elif method=="pool.dataset.delete":
            self.dataset=False;self.final_dataset_delete=True;value=True
        elif method=="core.get_jobs":
            value={"id":self.job_id,"state":"SUCCESS"}
            if self.fault=="wrong_job_identity": value["id"]+=1
        else: raise AssertionError("unexpected simulated operation")
        self.message={"msg":"result","id":rid,"result":value}

    def new_job(self):
        self.job_id+=1
        return self.job_id

    def recv_json(self): return self.message
    def close(self): pass


class ExactMockLifecycle(unittest.TestCase):
    def run_case(self,fault=None):
        archive=Path(os.environ["GARM_TEST_EXPORT_ZIP"])
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),obs.EXPORT_ZIP_SHA256)
        guest=MockGuest(fault)
        with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(archive) as z:
            p=Path(td)
            self.assertEqual(set(z.namelist()),set(obs.CONTROL_FILES))
            for name in obs.CONTROL_FILES: (p/name).write_bytes(z.read(name))
            (p/"pw").write_text("synthetic")
            args=["probe","--port","1","--service-port","2","--password-file",str(p/"pw"),
                  "--control-dir",str(p),"--foundry-commit",obs.FOUNDRY_REF,
                  "--target-version",obs.TARGET,"--expected-system-version",obs.SYSTEM_VERSION,
                  "--expected-middleware-commit",obs.MIDDLEWARE,"--expected-profile-path",obs.PROFILE,
                  "--expected-profile-blob",obs.PROFILE_BLOB,"--out",str(p/"receipt.json")]
            with patch.object(sys,"argv",args),patch.object(probe,"WebSocket",return_value=guest), \
                 patch.object(probe,"build_ephemeral_runtime_compose",side_effect=lambda c:(copy.deepcopy(c),{})), \
                 patch.object(probe,"https_ui_probe",return_value=200),contextlib.redirect_stdout(io.StringIO()) as stdout:
                rc=probe.main()
            receipt=json.loads((p/"receipt.json").read_text())
            self.assertNotIn("SYNTHETIC_SECRET_MARKER",stdout.getvalue())
            self.assertNotIn("SYNTHETIC_SECRET_MARKER",json.dumps(receipt))
            return rc,receipt,guest.events

    def test_exact_complete_mock_is_product_only(self):
        rc,r,events=self.run_case()
        self.assertEqual(rc,0)
        self.assertEqual(r["classification"],"PRODUCT_SUPPORTED_MEMBRANE_REQUIRED")
        self.assertTrue(r["oracleSatisfied"])
        self.assertTrue(obs.phase_evidence(r))
        self.assertTrue(obs.all_absent(r["namespace_before"]))
        self.assertTrue(obs.all_absent(r["cleanup"]["namespace_readback"]))
        self.assertFalse(r["cleanup"]["zero_residue"])
        self.assertFalse(r["cleanup"]["platform_health_verified"])
        self.assertFalse(r["ui_tls_identity_verified"])
        self.assertEqual(events.count("app.create"),2)
        self.assertEqual(events.count("app.delete"),2)
        self.assertEqual(events.count("pool.dataset.delete"),1)

    def test_final_readback_errors_never_pass_or_retry(self):
        for fault in ("final_stat_denied","final_app_malformed","final_dataset_wrong_identity"):
            with self.subTest(fault=fault):
                rc,r,events=self.run_case(fault)
                self.assertEqual(rc,2)
                self.assertFalse(r["oracleSatisfied"])
                self.assertFalse(r["cleanup"]["zero_residue"])
                self.assertEqual(r["cleanup"]["cleanup_status"],"RECONCILIATION_REQUIRED")
                self.assertEqual(events.count("pool.dataset.delete"),1)
                self.assertEqual(events.count("app.delete"),2)

    def test_wrong_job_identity_stops_before_follow_on_mutations(self):
        rc,r,events=self.run_case("wrong_job_identity")
        self.assertEqual(rc,2)
        self.assertFalse(r["oracleSatisfied"])
        self.assertEqual(r["cleanup"]["cleanup_status"],"RECONCILIATION_REQUIRED")
        self.assertEqual(events.count("app.create"),1)
        self.assertNotIn("app.delete",events)
        self.assertNotIn("pool.dataset.delete",events)
        self.assertNotIn("app.start",events)


if __name__=="__main__":
    unittest.main()

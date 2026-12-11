"""Existing native-shaped readback fixture + external witness doubles.
No real guest, runtime connection or authority.
"""
import copy
import hashlib
import json
import unittest

import bce_native_consumer as bce
import bce_native_runtime_evidence as evidence
from test_bce_native_provider_readback import NativeFixture
from test_bce_native_observer import SHA


def packet():
    baseline = NativeFixture("ABSENT").native_phase("seeded")["retained"]
    product = NativeFixture().native_phase("created", baseline)
    expected = dict(zip(evidence.IDENTITIES, (str(n)*64 for n in range(1,7))))
    expected.update(source_sha=bce.SOURCE,target_version=bce.TARGET,
                    session_identity="synthetic-session",phase="created",
                    observation_id="native-fixture-created",graph_sha256=SHA,
                    started_monotonic_ns=10,finished_monotonic_ns=100,
                    producer_git_blobs={"product_phase":"a"*40,"runtime_witness":"b"*40})
    w = {k:expected[k] for k in evidence.IDENTITIES + ("source_sha","target_version",
           "session_identity","phase","observation_id")}
    w.update(schema="bce-minimized-runtime-witness/v1",workload_state="RUNNING",
             container_id="a"*64,actual_image_id=bce.IMAGE_ID,runtime_user="65532:65532",
             readonly_rootfs=True,actual_readonly_mounts=True,memory_limit_bytes=268435456,
             pids_limit=64,running_workload_count=1,raw_runtime_retained=False)
    return expected,{"product_phase":product,"runtime_witness":w}


def encode(expected, docs):
    payload={k:json.dumps(v,sort_keys=True).encode() for k,v in docs.items()}
    index={k:{"role":k,"attempt_sha256":expected["attempt_sha256"],
             "clock_domain_sha256":expected["clock_domain_sha256"],
             "producer_git_blob":expected["producer_git_blobs"][k],
             "payload_sha256":hashlib.sha256(v).hexdigest(),
             "started_monotonic_ns":20,"finished_monotonic_ns":80} for k,v in payload.items()}
    return expected,index,payload


class RuntimeEvidenceTests(unittest.TestCase):
    def test_existing_readback_missing_and_joined_witness(self):
        exp,docs=packet()
        missing=evidence.correlate(*encode(exp,{"product_phase":docs["product_phase"]}))
        self.assertEqual(missing["runtime_properties"],"UNKNOWN")
        full=evidence.correlate(*encode(exp,docs))
        self.assertEqual(full["classification"],"PARTIAL_EVIDENCE_CONSISTENT_NOT_ADMITTED")
        self.assertEqual(full["runtime_properties"],"MATCHED_MINIMIZED_WITNESS")
        self.assertEqual(full["workload_retirement"],"UNKNOWN")
        self.assertFalse(full["source_custody_attested"])
        views=evidence.project_views(full)
        self.assertEqual(views["automation"],full)
        self.assertEqual(views["human"]["runtime"],views["agent"]["runtime"])
        self.assertEqual(views["agent"]["allowed_effects"],[])
        self.assertFalse(full["native_launch_authorized"])

    def test_rehashed_runtime_identity_or_security_drift(self):
        for key,value in (("boot_identity_sha256","f"*64),("attempt_sha256","f"*64),
                          ("container_id","c"*64),("actual_image_id","sha256:"+"0"*64),
                          ("runtime_user","0"),("readonly_rootfs",1),
                          ("actual_readonly_mounts",False),("memory_limit_bytes",1),
                          ("pids_limit",True),("raw_runtime_retained",True)):
            exp,docs=packet()
            docs["runtime_witness"][key]=value
            with self.subTest(key=key),self.assertRaises(bce.ContractError):
                evidence.correlate(*encode(exp,docs))

    def test_capture_time_hash_producer_mismatch(self):
        for kind in ("clock","producer","bytes","time","overlap"):
            exp,index,raw=encode(*packet())
            row=index["runtime_witness"]
            if kind=="clock": row["clock_domain_sha256"]="f"*64
            if kind=="producer": row["producer_git_blob"]="a"*40
            if kind=="bytes": raw["runtime_witness"]+=b" "
            if kind=="time": row["finished_monotonic_ns"]=101
            if kind=="overlap": row.update(started_monotonic_ns=80,finished_monotonic_ns=90)
            with self.subTest(kind=kind),self.assertRaises(bce.ContractError):
                evidence.correlate(exp,index,raw)

    def test_stopped_inventory_does_not_prove_retirement(self):
        exp,docs=packet()
        baseline=NativeFixture("ABSENT").native_phase("seeded")["retained"]
        docs["product_phase"]=NativeFixture("STOPPED").native_phase("stopped",baseline)
        exp.update(phase="stopped",observation_id="native-fixture-stopped")
        w=docs["runtime_witness"]
        w.update(phase="stopped",observation_id="native-fixture-stopped",workload_state="STOPPED",
                 running_workload_count=0)
        for k in ("container_id","actual_image_id","runtime_user","readonly_rootfs",
                  "actual_readonly_mounts","memory_limit_bytes","pids_limit"):
            w[k]=None
        result=evidence.correlate(*encode(exp,docs))
        self.assertEqual(result["runtime_properties"],"NO_RUNNING_WORKLOAD_REPORTED")
        self.assertEqual(result["workload_retirement"],"UNKNOWN")

    def test_payload_duplicate_json_and_overflow_refused(self):
        for raw in (b'{"x":1,"x":2}',b'{"x":1e999}',b'{"x":NaN}'):
            with self.assertRaises(bce.ContractError):
                evidence.strict_object(raw)


if __name__=="__main__":
    unittest.main()

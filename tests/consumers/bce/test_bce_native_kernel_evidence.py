"""Adversarial source-only kernel join controls; no native guest or provenance."""
import copy
import unittest

import bce_native_consumer as bce
import bce_native_kernel_evidence as kernel
from test_bce_native_runtime_evidence import packet,encode


def fixture():
    expected,docs = packet()
    expected["producer_git_blobs"][kernel.KERNEL] = "c"*40
    expected.update(kernel_scope=kernel.SCOPE,process_incarnation_sha256="d"*64)
    product = docs["product_phase"]
    retained = product["retained"]
    witness = {k:expected[k] for k in kernel.BINDINGS}
    witness.update(schema="bce-minimized-guest-kernel-witness/v1",
                   kernel_scope=kernel.SCOPE,container_id="a"*64,actual_image_id=bce.IMAGE_ID,
                   effective_uid_gid="65532:65532",dataset_identity=retained["dataset"]["native_identity"],
                   graph_file_identity=retained["files"]["graph.json"]["native_identity"],
                   password_file_identity=retained["files"]["password"]["native_identity"],
                   capture_started_monotonic_ns=20,capture_finished_monotonic_ns=80,
                   raw_procfs_retained=False,sample_count=6,effective_memory_limit_bytes=268435456,
                   effective_pids_limit=64,maximum_sample_current_bytes=3047424,
                   maximum_observed_lifetime_peak_bytes=4845568,maximum_sample_pids=5)
    witness.update(dict.fromkeys(kernel.SECURITY,True))
    docs[kernel.KERNEL] = witness
    return expected,docs


class KernelEvidenceTests(unittest.TestCase):
    def test_complete_join_and_three_audiences(self):
        exp,docs = fixture()
        row = kernel.correlate(*encode(exp,docs))
        self.assertEqual(row["kernel_status"],"KERNEL_CAPTURE_CONSISTENT_NOT_ADMITTED")
        self.assertEqual(row["kernel_measurements"]["maximum_sample_pids"],5)
        for key in kernel.FLAGS:
            self.assertIs(row[key],False)
        views = kernel.project_views(row)
        self.assertEqual(views["automation"],row)
        self.assertEqual(views["agent"]["kernel_status"],views["human"]["kernel_status"])
        self.assertEqual(len(views["agent"]["evidence"]),3)
        self.assertEqual(views["agent"]["allowed_effects"],[])
        self.assertEqual(views["human"]["native_guest_budget"],"UNKNOWN")
        views["agent"]["kernel_measurements"]["sample_count"]=0
        self.assertEqual(row["kernel_measurements"]["sample_count"],6)

    def test_missing_is_unknown_and_kernel_alone_refused(self):
        exp,docs = fixture()
        del docs[kernel.KERNEL]
        row = kernel.correlate(*encode(exp,docs))
        self.assertEqual(row["kernel_status"],"UNKNOWN")
        self.assertIsNone(row["kernel_measurements"])
        kernel.project_views(row)
        exp,docs = fixture()
        del docs["runtime_witness"]
        with self.assertRaises(bce.ContractError):
            kernel.correlate(*encode(exp,docs))

    def test_rehashed_guest_process_storage_security_drift(self):
        mutations = [("kernel_scope","hosted_runner"),("guest_identity_sha256","f"*64),
            ("boot_identity_sha256","f"*64),("pool_identity_sha256","f"*64),
            ("manifest_sha256","f"*64),("attempt_sha256","f"*64),("clock_domain_sha256","f"*64),
            ("phase","started"),("observation_id","foreign"),("process_incarnation_sha256","f"*64),
            ("container_id","f"*64),("actual_image_id","sha256:"+"f"*64),
            ("dataset_identity","foreign"),("graph_file_identity","foreign"),
            ("password_file_identity","foreign"),("effective_uid_gid","0:0"),
            ("raw_procfs_retained",True)] + [(k,1) for k in kernel.SECURITY]
        for key,value in mutations:
            exp,docs=fixture()
            docs[kernel.KERNEL][key]=value
            with self.subTest(key=key),self.assertRaises(bce.ContractError):
                kernel.correlate(*encode(exp,docs))

    def test_measured_limits_and_peaks_not_admission(self):
        for key,value in (("sample_count",0),("sample_count",True),("sample_count",65),
                          ("effective_memory_limit_bytes",1),("effective_pids_limit",True),
                          ("maximum_sample_current_bytes",4845569),
                          ("maximum_observed_lifetime_peak_bytes",268435457),
                          ("maximum_sample_pids",65),("maximum_sample_pids",0)):
            exp,docs=fixture()
            docs[kernel.KERNEL][key]=value
            with self.subTest(key=key),self.assertRaises(bce.ContractError):
                kernel.correlate(*encode(exp,docs))

    def test_overlap_producer_and_byte_binding(self):
        for kind in ("disjoint","boundary","payload_time","producer","bytes","duplicate_producer"):
            exp,docs=fixture()
            if kind=="payload_time": docs[kernel.KERNEL]["capture_started_monotonic_ns"]=21
            exp,index,raw=encode(exp,docs)
            if kind=="disjoint":
                index["product_phase"].update(started_monotonic_ns=10,finished_monotonic_ns=20)
            if kind=="boundary":
                index["runtime_witness"].update(started_monotonic_ns=80,finished_monotonic_ns=90)
            if kind=="producer": index[kernel.KERNEL]["producer_git_blob"]="a"*40
            if kind=="bytes": raw[kernel.KERNEL]+=b" "
            if kind=="duplicate_producer":
                exp["producer_git_blobs"][kernel.KERNEL]="a"*40
                index[kernel.KERNEL]["producer_git_blob"]="a"*40
            with self.subTest(kind=kind),self.assertRaises(bce.ContractError):
                kernel.correlate(exp,index,raw)

    def test_historical_runner_receipt_not_native_witness(self):
        exp,docs=fixture()
        docs[kernel.KERNEL]={"classification":"RUNNER_KERNEL_RUNTIME_WITNESS_MATCH",
            "source_sha":bce.SOURCE,"native_F2_F6":"NOT_RUN",
            "native_guest_identity_verified":False,"running_phase_measurements":[]}
        with self.assertRaises(bce.ContractError):
            kernel.correlate(*encode(exp,docs))
        exp,docs=fixture()
        exp["kernel_scope"]="public_hosted_runner"
        with self.assertRaises(bce.ContractError):
            kernel.correlate(*encode(exp,docs))

    def test_projection_tampering_refused(self):
        exp,docs=fixture()
        row=kernel.correlate(*encode(exp,docs))
        for key,value in (("native_guest_budget","ADMITTED"),("workload_retirement","PASS"),
                          ("native_execution_proven",True),("kernel_status","UNKNOWN"),
                          ("kernel_payload_sha256",row["runtime"]["product_payload_sha256"]),
                          ("process_incarnation_sha256","0"*64)):
            bad=copy.deepcopy(row)
            bad[key]=value
            with self.subTest(key=key),self.assertRaises(bce.ContractError):
                kernel.project_views(bad)

    def test_absence_does_not_establish_retirement(self):
        from test_bce_native_provider_readback import NativeFixture
        exp,docs=fixture()
        baseline=NativeFixture("ABSENT").native_phase("seeded")["retained"]
        docs["product_phase"]=NativeFixture("STOPPED").native_phase("stopped",baseline)
        exp.update(phase="stopped",observation_id="native-fixture-stopped",
                   process_incarnation_sha256=None)
        w=docs["runtime_witness"]
        w.update(phase="stopped",observation_id="native-fixture-stopped",workload_state="STOPPED",
                 running_workload_count=0)
        for key in ("container_id","actual_image_id","runtime_user","readonly_rootfs",
                    "actual_readonly_mounts","memory_limit_bytes","pids_limit"):
            w[key]=None
        with self.assertRaises(bce.ContractError):
            kernel.correlate(*encode(exp,docs))
        del docs[kernel.KERNEL]
        row=kernel.correlate(*encode(exp,docs))
        self.assertEqual(row["kernel_status"],"UNKNOWN")
        self.assertEqual(row["workload_retirement"],"UNKNOWN")


if __name__=="__main__":
    unittest.main()

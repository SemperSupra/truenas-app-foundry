import copy
import unittest
import case_witness as w

# Explicit synthetic observations. These are not observations from a NAS.

def sample():
    rows = [
        ("owned_read_only","PASS","65532:65532:700","65532:65532:700","65532:65532:400",True,"SKIPPED_NONEMPTY"),
        ("populated_wrong_directory","DIRECTORY_METADATA","0:0:755","0:0:755","65532:65532:400",True,"SKIPPED_NONEMPTY"),
        ("foreign_file_owner","FILE_METADATA","65532:65532:700","65532:65532:700","0:65532:400",True,"SKIPPED_NONEMPTY"),
        ("wrong_file_mode","FILE_METADATA","65532:65532:700","65532:65532:700","65532:65532:440",True,"SKIPPED_NONEMPTY"),
        ("writable_mount","MOUNT_WRITABLE","65532:65532:700","65532:65532:700","65532:65532:400",False,"SKIPPED_NONEMPTY"),
        ("empty_directory","FILE_METADATA","0:0:755","65532:65532:700",None,True,"INITIALIZED_EMPTY"),
        ("failed_preparation","NOT_STARTED","65532:65532:700","65532:65532:700","65532:65532:400",None,"CONTROLLED_FAILURE"),
    ]
    p, o = [], []
    for name, status, before, after, file_after, ro, disposition in rows:
        started = status != "NOT_STARTED"
        p.append({"case":name,"observed":status})
        o.append({"case":name,"observed":status,"helper_image_id":w.HELPER,
                  "helper_disposition":disposition,"helper_exit":0 if started else 17,
                  "directory_before":before,"directory_after":after,"file_after":file_after,
                  "marker_sha256":w.MARKER if file_after else None,"owned_residue_absent":True,
                  "probe_started":started,"helper_completed_before_probe":started,
                  "probe_image_id":w.IMAGE,"probe_exit":(0 if status=="PASS" else 2) if started else None,
                  "uid":65532,"gid":65532,"groups":[568,65532],"mount_read_only":ro,
                  "marker_read_verified":True,"write_denial":"EROFS",
                  "unrelated_identity_read_denied":True,"effective_acl_observed":True})
    return p,o


class CaseWitnessTests(unittest.TestCase):
    def test_complete(self):
        result=w.verify_cases(*sample())
        self.assertEqual(result["cases_checked"],7)
        self.assertFalse(result["native_execution_proven"])
        self.assertFalse(result["provider_admitted"])

    def test_provider_only_refused(self):
        p,o=sample()
        with self.assertRaises(ValueError): w.verify_cases(p,[])
        with self.assertRaises(ValueError): w.verify_cases(p,p)

    def test_inventory(self):
        p,o=sample()
        for rows in (o[:-1],o[::-1],o[:-1]+[o[0]]):
            with self.subTest(rows=len(rows)),self.assertRaises(ValueError): w.verify_cases(p,rows)

    def test_independent_mismatch(self):
        p,o=sample();p[1]["observed"]="PASS"
        with self.assertRaises(ValueError): w.verify_cases(p,o)

    def test_bad_witnesses(self):
        cases=[(0,"helper_image_id","wrong"),(0,"probe_image_id","wrong"),(0,"helper_exit",False),
               (1,"helper_disposition","INITIALIZED_EMPTY"),(1,"directory_after","65532:65532:700"),
               (2,"file_after","65532:65532:400"),(3,"file_after","65532:65532:400"),
               (4,"mount_read_only",True),(5,"file_after","65532:65532:400"),
               (5,"marker_sha256",w.MARKER),(6,"probe_started",True),(6,"probe_exit",2),
               (0,"helper_completed_before_probe",False),(0,"uid",0),(0,"groups",[568,65532,0]),
               (0,"write_denial","EACCES"),(0,"marker_read_verified",False),
               (0,"unrelated_identity_read_denied",False),(0,"effective_acl_observed",False),
               (0,"owned_residue_absent",False)]
        for index,key,value in cases:
            with self.subTest(case=index,key=key):
                p,o=sample();o[index][key]=value
                with self.assertRaises(ValueError): w.verify_cases(p,o)

    def test_missing_null_witness(self):
        for index,key in ((5,"file_after"),(5,"marker_sha256"),(6,"probe_exit"),(6,"mount_read_only"),(0,"effective_acl_observed")):
            with self.subTest(key=key):
                p,o=sample();del o[index][key]
                with self.assertRaises(ValueError): w.verify_cases(p,o)


if __name__ == "__main__": unittest.main(verbosity=2)

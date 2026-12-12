import copy
import unittest
import case_witness as w

# Explicit synthetic observations. These are not observations from a NAS.
def bindings(*, use_config_id=True):
    return {service: {"manifest_digest": manifest, "config_digest": config,
                      "runtime_image_id": config if use_config_id else manifest}
            for service, (manifest, config) in w.IMAGE_DIGESTS.items()}


def verify(*args, image_bindings=None):
    if image_bindings is None:
        image_bindings = bindings()
    return w.verify_cases(*args, image_bindings=image_bindings)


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
        o.append({"case":name,"observed":status,"helper_image_id":bindings()["helper"]["runtime_image_id"],
                  "helper_disposition":disposition,"helper_exit":0 if started else 17,
                  "directory_before":before,"directory_after":after,"file_after":file_after,
                  "marker_sha256":w.MARKER if file_after else None,"owned_residue_absent":True,
                  "probe_started":started,"helper_completed_before_probe":started,
                  "probe_image_id":bindings()["probe"]["runtime_image_id"],"probe_exit":(0 if status=="PASS" else 2) if started else None,
                  "uid":65532,"gid":65532,"groups":[568,65532],"mount_read_only":ro,
                  "marker_read_verified":True,"write_denial":"EROFS",
                  "unrelated_identity_read_denied":True,"effective_acl_observed":True})
    return p,o


class CaseWitnessTests(unittest.TestCase):
    def test_complete(self):
        result=verify(*sample())
        self.assertEqual(result["cases_checked"],7)
        self.assertFalse(result["native_execution_proven"])
        self.assertFalse(result["provider_admitted"])

    def test_manifest_digest_runtime_id(self):
        p, o = sample()
        image_bindings = bindings(use_config_id=False)
        for row in o:
            row["helper_image_id"] = image_bindings["helper"]["runtime_image_id"]
            if row["probe_started"]:
                row["probe_image_id"] = image_bindings["probe"]["runtime_image_id"]
        self.assertEqual(verify(p, o, image_bindings=image_bindings)["cases_checked"], 7)
        o[0]["probe_image_id"] = image_bindings["probe"]["config_digest"]
        with self.assertRaisesRegex(ValueError, "probe identity"):
            verify(p, o, image_bindings=image_bindings)

    def test_mixed_known_runtime_representations(self):
        for helper_manifest in (True, False):
            bound = bindings()
            bound["helper"]["runtime_image_id"] = w.IMAGE_DIGESTS["helper"][0 if helper_manifest else 1]
            bound["probe"]["runtime_image_id"] = w.IMAGE_DIGESTS["probe"][1 if helper_manifest else 0]
            p, o = sample()
            for row in o:
                row["helper_image_id"] = bound["helper"]["runtime_image_id"]
                if row["probe_started"]:
                    row["probe_image_id"] = bound["probe"]["runtime_image_id"]
            with self.subTest(helper_manifest=helper_manifest):
                self.assertEqual(verify(p, o, image_bindings=bound)["cases_checked"], 7)

    def test_reject_unpinned_but_syntactically_valid_runtime_id(self):
        for role in ("helper", "probe"):
            other = "probe" if role == "helper" else "helper"
            for unsupported in ("sha256:" + "a" * 64, w.IMAGE_DIGESTS[other][0]):
                bound = bindings()
                bound[role]["runtime_image_id"] = unsupported
                p, o = sample()
                for row in o:
                    row["helper_image_id"] = bound["helper"]["runtime_image_id"]
                    if row["probe_started"]:
                        row["probe_image_id"] = bound["probe"]["runtime_image_id"]
                with self.subTest(role=role, unsupported=unsupported[:24]):
                    with self.assertRaisesRegex(ValueError, "unsupported runtime image identity"):
                        verify(p, o, image_bindings=bound)

    def test_missing_bindings(self):
        p, o = sample()
        with self.assertRaisesRegex(ValueError, "image binding inventory"):
            verify(p, o, image_bindings={})
        with self.assertRaises(TypeError):
            w.verify_cases(p, o)

    def test_bad_image_binding_shapes_and_values(self):
        p, o = sample()
        for invalid in ([], {}, {"probe": {}}, {"probe": {}, "helper": {}, "other": {}}):
            with self.subTest(invalid=repr(invalid)), self.assertRaisesRegex(ValueError, "image binding inventory"):
                verify(p, o, image_bindings=invalid)
        for role in ("helper", "probe"):
            for field in ("manifest_digest", "config_digest", "runtime_image_id"):
                given = bindings()
                given[role][field] = given["probe" if role == "helper" else "helper"][field]
                with self.subTest(role=role, field=field), self.assertRaises(ValueError):
                    verify(p, o, image_bindings=given)
            for extra in ("extra",):
                given = bindings()
                given[role][extra] = "unexpected"
                with self.assertRaisesRegex(ValueError, "image binding shape"):
                    verify(p, o, image_bindings=given)
            given = bindings(); del given[role]["runtime_image_id"]
            with self.assertRaisesRegex(ValueError, "image binding shape"):
                verify(p, o, image_bindings=given)
            for bad in (False, None, "sha256:abcd", "SHA256:" + "a" * 64, "sha256:" + "G" * 64):
                given = bindings();given[role]["runtime_image_id"] = bad
                with self.subTest(role=role, invalid=bad), self.assertRaisesRegex(ValueError, "runtime image ID"):
                    verify(p, o, image_bindings=given)
        given = bindings()
        given["probe"]["runtime_image_id"] = given["helper"]["runtime_image_id"]
        with self.assertRaisesRegex(ValueError, "unsupported runtime image identity"):
            verify(p, o, image_bindings=given)

    def test_witness_binding_mismatch(self):
        p, o = sample()
        image_bindings = bindings(use_config_id=False)
        # Valid manifest/config pins alone do not excuse an observation with
        # the wrong ID for this attempt; each role must agree exactly.
        with self.assertRaisesRegex(ValueError, "helper identity"):
            verify(p, o, image_bindings=image_bindings)
        for row in o:
            row["helper_image_id"] = image_bindings["helper"]["runtime_image_id"]
        with self.assertRaisesRegex(ValueError, "probe identity"):
            verify(p, o, image_bindings=image_bindings)
        for row in o:
            if row["probe_started"]:
                row["probe_image_id"] = image_bindings["probe"]["runtime_image_id"]
        self.assertEqual(verify(p, o, image_bindings=image_bindings)["cases_checked"], 7)

    def test_provider_only_refused(self):
        p,o=sample()
        with self.assertRaises(ValueError): verify(p,[])
        with self.assertRaises(ValueError): verify(p,p)

    def test_inventory(self):
        p,o=sample()
        for rows in (o[:-1],o[::-1],o[:-1]+[o[0]]):
            with self.subTest(rows=len(rows)),self.assertRaises(ValueError): verify(p,rows)

    def test_independent_mismatch(self):
        p,o=sample();p[1]["observed"]="PASS"
        with self.assertRaises(ValueError): verify(p,o)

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
                with self.assertRaises(ValueError): verify(p,o)

    def test_missing_null_witness(self):
        for index,key in ((5,"file_after"),(5,"marker_sha256"),(6,"probe_exit"),(6,"mount_read_only"),(0,"effective_acl_observed")):
            with self.subTest(key=key):
                p,o=sample();del o[index][key]
                with self.assertRaises(ValueError): verify(p,o)


if __name__ == "__main__": unittest.main(verbosity=2)

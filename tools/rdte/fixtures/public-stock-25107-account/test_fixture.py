#!/usr/bin/env python3
"""Public offline tests: no sockets, account mutation, or credential disclosure."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[3]
VENDOR=ROOT/"tools/rdte/vendor/truenas-kvm/scripts/gha_kvm_truenas_rdte.sh"


def load(filename, name):
    s=importlib.util.spec_from_file_location(name,HERE/filename)
    m=importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


class PublicStockFixtureTests(unittest.TestCase):
    def setUp(self):
        self.guest=load("guest.py","guest_r81")
        self.patcher=load("patch_vendor.py","patch_r81")
        self.assertTrue(VENDOR.is_file())

    def test_exact_published_vendor_only(self):
        data=VENDOR.read_bytes()
        self.assertEqual(self.patcher.git_blob(data),self.patcher.VENDOR_GIT_BLOB)
        changed=self.patcher.apply(data)
        self.assertEqual(changed.count(b"EIGHT_STOCK_PHASES"),0)
        self.assertIn(b"public-stock-25107-account/guest.py",changed)
        self.assertIn(b"R81_STOCK_ACCOUNT_PROBE",changed)
        self.assertEqual(data.count(self.patcher.MARKER.encode()),1)

    def test_changed_vendor_rejected_before_probe(self):
        data=VENDOR.read_bytes()+b"\n# unrelated source mutation\n"
        with self.assertRaisesRegex(ValueError,"identity mismatch"):
            self.patcher.apply(data)

    def test_strict_ordinary_user_shape(self):
        info={"pw_name":"fixture","pw_uid":1001,"pw_gid":1002,
              "local":True,"source":"LOCAL","account_attributes":["LOCAL"],
              "privilege":{"roles":[],"allowlist":[],"web_shell":False,"webui_access":False}}
        self.assertEqual(self.guest.strict_user(info,"fixture",1002),1001)
        info["privilege"]["roles"]={"$set":[]}
        self.assertEqual(self.guest.strict_user(info,"fixture",1002),1001)

    def test_reject_broad_roles_foreign_authority_and_unknowns(self):
        info={"pw_name":"fixture","pw_uid":1001,"pw_gid":1002,
              "local":True,"source":"LOCAL","account_attributes":["LOCAL"],
              "privilege":{"roles":[],"allowlist":[],"web_shell":False,"webui_access":False}}
        for field,value in (("pw_name","other"),("pw_uid",0),("pw_gid",1003),
                            ("source","LDAP"),("local",False),
                            ("account_attributes",["LOCAL","PASSWORD_CHANGE_REQUIRED"])):
            with self.subTest(field=field):
                sample=json.loads(json.dumps(info))
                sample[field]=value
                self.assertIsNone(self.guest.strict_user(sample,"fixture",1002))
        for field,value in (("roles",["READONLY_ADMIN"]),("allowlist",["*"]),
                            ("web_shell",True),("webui_access",True)):
            with self.subTest(privilege=field):
                sample=json.loads(json.dumps(info))
                sample["privilege"][field]=value
                self.assertIsNone(self.guest.strict_user(sample,"fixture",1002))

    def test_preflight_invalid_target_no_socket_and_secret_free_report(self):
        with tempfile.TemporaryDirectory(prefix="r81-public-") as temp:
            password=Path(temp)/"pwd"
            password.write_text("synthetic-public-only-password-1234")
            password.chmod(0o600)
            receipt=Path(temp)/"receipt.json"
            command=[sys.executable,str(HERE/"guest.py"),
                     "--host","0.0.0.0","--port","1",
                     "--target-version","25.10.7",
                     "--password-file",str(password),"--out",str(receipt)]
            r=subprocess.run(command,capture_output=True,text=True,timeout=10)
            self.assertNotEqual(r.returncode,0)
            data=json.loads(receipt.read_text())
            self.assertEqual(data["classification"],"INCONCLUSIVE")
            self.assertFalse(data["native_login_and_logout_evidence"])
            self.assertFalse(data["private_product_tested"])
            self.assertEqual(data["checks"],{})
            self.assertNotIn(password.read_text(),receipt.read_text()+r.stdout+r.stderr)

    def test_first_failure_is_not_erased(self):
        receipt={"checks":{},"first_failure":None}
        with self.assertRaises(RuntimeError):
            self.guest.require(receipt,"first",False)
        with self.assertRaises(RuntimeError):
            self.guest.require(receipt,"later",False)
        self.assertEqual(receipt["first_failure"],"first")


if __name__=="__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline adversarial acceptance controls for public-only native evidence."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("public_r81_verify",HERE/"verify_native.py")
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def admitted_pair():
    native={"classification":"SUPPORTED","oracleSatisfied":True,
            "target":{"version":"25.10.7","rung":"T2"},
            "source":{"observed_sha256":"a"*64,"expected_sha256":"a"*64},
            "oracles":{k:True for k in mod.REQUIRED_NATIVE}}
    account={"schema":"public.stock-25107-account-native/v1",
             "target_version":"25.10.7","classification":"SUPPORTED",
             "lifecycle":"EIGHT_STOCK_PHASES_OBSERVED",
             "native_login_and_logout_evidence":True,
             "private_product_tested":False,"credentials_in_receipt":False,
             "checks":{p+"_oracle":"PASS" for p in mod.REQUIRED_PHASES},
             "cleanup":{k:"PASS" for k in ("user","privilege","groups","admin_logout")}}
    return native,account


class NativeEvidenceBoundaryTests(unittest.TestCase):
    def assert_hold(self, native, account, guest_absent=True):
        result=mod.evaluate(native,account,guest_absent,"b"*40)
        self.assertEqual(result["classification"],"HOLD_NATIVE_ORACLE")
        self.assertFalse(result["native_account_lifecycle"])
        self.assertFalse(result["private_product_tested"])

    def test_exact_complete_shape_classifies_only_public_stock(self):
        n,a=admitted_pair()
        r=mod.evaluate(n,a,True,"b"*40)
        self.assertEqual(r["classification"],"PUBLIC_STOCK_ACCOUNT_PASS")
        self.assertEqual(r["phase_prefixes_observed"],8)
        self.assertFalse(r["private_product_tested"])
        self.assertFalse(r["deployment_accepted"])

    def test_native_digest_and_version_negative_controls(self):
        for property,value in (("classification","ORACLE_FAILURE"),
                               ("oracleSatisfied",False)):
            with self.subTest(field=property):
                n,a=admitted_pair();n[property]=value;self.assert_hold(n,a)
        for version in ("25.10.8","26.0.0"):
            n,a=admitted_pair();n["target"]["version"]=version;self.assert_hold(n,a)
        for digest in ("",None,"unknown","f"*64):
            n,a=admitted_pair();n["source"]["observed_sha256"]=digest;self.assert_hold(n,a)

    def test_missing_native_oracle_blocks(self):
        for key in mod.REQUIRED_NATIVE:
            with self.subTest(oracle=key):
                n,a=admitted_pair();n["oracles"][key]=False;self.assert_hold(n,a)

    def test_each_phase_must_exist_and_pass(self):
        for key in mod.REQUIRED_PHASES:
            with self.subTest(phase=key):
                n,a=admitted_pair();a["checks"].pop(key+"_oracle");self.assert_hold(n,a)
                n,a=admitted_pair();a["checks"][key+"_oracle"]="FAIL";self.assert_hold(n,a)

    def test_cleanup_and_guest_residue_hold(self):
        for key in ("user","privilege","groups","admin_logout"):
            with self.subTest(cleanup=key):
                n,a=admitted_pair();a["cleanup"][key]="UNKNOWN";self.assert_hold(n,a)
        n,a=admitted_pair();self.assert_hold(n,a,False)

    def test_false_product_claim_and_unauthenticated_shape_hold(self):
        for field in ("native_login_and_logout_evidence","private_product_tested",
                      "credentials_in_receipt"):
            with self.subTest(field=field):
                n,a=admitted_pair();a[field]=not a[field];self.assert_hold(n,a)


if __name__=="__main__":
    unittest.main()

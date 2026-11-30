#!/usr/bin/env python3
"""Regression tests for the case-sensitive native clone origin oracle."""
import importlib.util,pathlib,unittest
spec=importlib.util.spec_from_file_location("clone_probe",pathlib.Path(__file__).with_name("probe.py"))
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
class OriginTests(unittest.TestCase):
    snapshot="rdtepool/fdy123dataa@before"
    def row(self,raw=None,parsed=None,display=None):
        s=self.snapshot
        return {"origin":{"rawvalue":s if raw is None else raw,"parsed":s if parsed is None else parsed,"value":s.upper() if display is None else display}}
    def test_exact_identity_with_normalized_display(self):
        self.assertEqual(p.exact_clone_origin(self.row(),self.snapshot),{"raw_exact":True,"parsed_exact":True,"display_normalized":True})
    def test_exact_identity_with_exact_display(self):
        self.assertFalse(p.exact_clone_origin(self.row(display=self.snapshot),self.snapshot)["display_normalized"])
    def test_case_collision_denied(self):
        with self.assertRaises(ValueError):p.exact_clone_origin(self.row(raw=self.snapshot.upper(),parsed=self.snapshot.upper()),self.snapshot)
    def test_wrong_parsed_denied(self):
        with self.assertRaises(ValueError):p.exact_clone_origin(self.row(parsed=self.snapshot+"x"),self.snapshot)
    def test_wrong_raw_denied(self):
        with self.assertRaises(ValueError):p.exact_clone_origin(self.row(raw=self.snapshot+"x"),self.snapshot)
    def test_display_only_denied(self):
        with self.assertRaises(ValueError):p.exact_clone_origin({"origin":{"value":self.snapshot.upper()}},self.snapshot)
    def test_bad_display_denied(self):
        with self.assertRaises(ValueError):p.exact_clone_origin(self.row(display="OTHER"),self.snapshot)
if __name__=="__main__":unittest.main(verbosity=2)

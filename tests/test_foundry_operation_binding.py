"""Generated bindings only; no private references or live authority calls."""
import copy
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_binding as bi
import foundry_operation_events as ev
from test_foundry_operation_events import ctx


def receipt(stage="native_observed"):
    return {"schema": bi.SCHEMA, "stage": stage,
            "work_ref": "b"*64, "delegation_ref": "c"*64,
            "assignment_ref": "d"*64, "request_sha256": "e"*64,
            "grant_sha256": "f"*64, "lease_sha256": "1"*64,
            "claim_commit_sha": None if stage == "admitted" else "2"*40,
            "native": {"provider": "github-actions", "run_ref": "3"*64,
                       "run_id": "1234", "run_attempt": 1,
                       "workflow_source_sha": "4"*40, "readback_sha256": "5"*64}
                      if stage == "native_observed" else None,
            "contexts": [ctx()]}


def observed(b):
    return copy.deepcopy({k: b[k] for k in bi.REFS | {"claim_commit_sha", "lease_sha256", "native"}})


def event(context=None):
    rows = []
    emitter = ev.Emitter(context or ctx(), {}, lambda s: rows.append(s.encode()))
    emitter.event("started", "runtime_realization")
    return rows[0]


def binding(b):
    raw = bi.encode(b)
    expected = bi.digest(raw)
    return bi.Binding(raw, expected, verify_receipt=lambda r, d: (r, d) == (raw, expected))


class BindingTests(unittest.TestCase):
    def test_scoped_native_join_without_authority(self):
        b = receipt()
        raw = event()
        result = binding(b).join(raw, observed(b))
        self.assertEqual("MATCHED_SCOPED_NATIVE_REFERENCES", result["status"])
        self.assertTrue(result["native_reference_match"])
        self.assertEqual(bi.digest(raw), result["event_sha256"])
        self.assertEqual(ctx()["operation_id"], result["operation_id"])
        self.assertNotEqual(b["work_ref"], result["operation_id"])
        for flag in ("origin_attested", "worker_liveness_inferred", "effects_verified",
                     "admission_inferred", "retry_authorized"):
            self.assertFalse(result[flag])
        self.assertNotIn(b["grant_sha256"], json.dumps(result))
        self.assertNotIn(b["assignment_ref"], json.dumps(result))

    def test_ack_and_admission_never_native_run(self):
        for stage in ("admitted", "dispatch_acknowledged"):
            b = receipt(stage)
            result = binding(b).join(event(), observed(b))
            self.assertEqual("REFERENCE_MATCH_NO_NATIVE_RUN", result["status"])
            self.assertFalse(result["native_reference_match"])
            b["native"] = receipt()["native"]
            with self.assertRaises(ev.EventError):
                binding(b)

    def test_missing_and_changed_refs_refuse_match(self):
        b = receipt()
        bound = binding(b)
        self.assertFalse(bound.join(event(), {**observed(b), "raw": object()})["reference_match"])
        altered = observed(b)
        altered["native"]["readback_sha256"] = object()
        self.assertFalse(bound.join(event(), altered)["reference_match"])
        for key in observed(b):
            altered = observed(b)
            del altered[key]
            self.assertEqual("UNKNOWN_OR_MISMATCHED", bound.join(event(), altered)["status"])
        for key in bi.REFS | {"claim_commit_sha", "lease_sha256"}:
            altered = observed(b)
            altered[key] = "9" * len(altered[key])
            self.assertFalse(bound.join(event(), altered)["reference_match"])
        for key, value in (("run_id", "1235"), ("run_attempt", True),
                           ("run_attempt", 2), ("workflow_source_sha", "9"*40),
                           ("readback_sha256", "9"*64), ("run_ref", "9"*64)):
            altered = observed(b)
            altered["native"][key] = value
            self.assertFalse(bound.join(event(), altered)["native_reference_match"])

    def test_exact_context_and_attempt_refusal(self):
        b = binding(receipt())
        for key, val in (("attempt_id", "c"*32), ("assignment_id", "d"*32),
                         ("source_sha", "b"*40), ("target_sha256", "b"*64),
                         ("incarnation_id", "c"*32), ("role", "observer"),
                         ("span_id", "c"*16)):
            with self.subTest(key=key), self.assertRaisesRegex(ev.EventError, "binding_event_context"):
                b.join(event(dict(ctx(), **{key: val})), observed(receipt()))

    def test_exact_bytes_and_external_verifier_required(self):
        raw = bi.encode(receipt())
        expected = bi.digest(raw)
        for cb in (None, lambda *_: False, lambda *_: 1):
            with self.subTest(cb=cb), self.assertRaisesRegex(ev.EventError, "binding_authority_unverified"):
                bi.Binding(raw, expected, verify_receipt=cb)
        calls = []
        with self.assertRaisesRegex(ev.EventError, "binding_exact_bytes"):
            bi.Binding(raw+b" ", expected, verify_receipt=lambda *args: calls.append(args))
        self.assertEqual([], calls)
        with self.assertRaises(ev.EventError):
            bi.Binding(raw+b" ", bi.digest(raw+b" "), verify_receipt=lambda *_: True)

    def test_wrong_native_stage_and_first_attempt(self):
        for key, value in (("run_attempt", 2), ("run_attempt", True), ("run_id", 1234),
                           ("run_id", "01234"), ("run_id", "0"),
                           ("run_ref", "0"*64), ("workflow_source_sha", "bad")):
            b = receipt()
            b["native"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ev.EventError):
                binding(b)
        b = receipt()
        b["claim_commit_sha"] = None
        with self.assertRaises(ev.EventError):
            binding(b)

    def test_multiple_producers_one_attempt_not_implicit_mapping(self):
        b = receipt()
        other = dict(ctx("observer"), span_id="b"*16, parent_span_id="a"*16,
                     source_sha="c"*40, incarnation_id="d"*32)
        b["contexts"].append(other)
        self.assertTrue(binding(b).join(event(other), observed(b))["reference_match"])
        for c in (dict(other, attempt_id="c"*32), dict(other, span_id=ctx()["span_id"], parent_span_id=None),
                  dict(other, assignment_id="c"*32)):
            changed = copy.deepcopy(b)
            changed["contexts"][1] = c
            with self.assertRaisesRegex(ev.EventError, "binding_context_scope"):
                binding(changed)

    def test_optional_lease_not_implied(self):
        b = receipt()
        b["lease_sha256"] = None
        result = binding(b).join(event(), observed(b))
        self.assertTrue(result["reference_match"])
        self.assertFalse(result["lease_reference_present"])
        self.assertFalse(result["admission_inferred"])


if __name__ == "__main__":
    unittest.main()

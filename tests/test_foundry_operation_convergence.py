"""Integration of independent local custody and explicit reference workcells."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_anchor as an
import foundry_operation_events as ev
from test_foundry_operation_anchor import FixtureAuthority
from test_foundry_operation_binding import binding, event, observed, receipt
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events


class EvidenceConvergenceTests(unittest.TestCase):
    def setUp(self):
        self.local = tempfile.TemporaryDirectory()
        self.owner = tempfile.TemporaryDirectory()
        self.addCleanup(self.local.cleanup)
        self.addCleanup(self.owner.cleanup)
        self.path = pathlib.Path(self.local.name) / "journal.jsonl"
        self.authority = FixtureAuthority(pathlib.Path(self.owner.name) / "anchor.json")

    def options(self):
        return {"read": self.authority.read, "publish": self.authority.publish}

    def test_exact_correlation_and_committed_arrivals_survive_restart(self):
        b = receipt()
        join = binding(b)
        rows = events()[:3]
        correlations = []
        with an.AnchoredJournal.create(self.path, b["contexts"], **self.options()) as j:
            for n, raw in enumerate(rows):
                result = join.join(raw, observed(b))
                self.assertTrue(result["native_reference_match"])
                self.assertFalse(result["origin_attested"])
                j.ingest(raw, n, delivery="live")
                correlations.append(result["event_sha256"])
            self.assertEqual("RECENT", j.project(3)["streams"][0]["heartbeat_freshness"])
            self.assertEqual(correlations, [r["event_sha256"] for r in j.timeline()["records"]])
        calls = self.authority.calls
        with an.AnchoredJournal.resume(self.path, b["contexts"], **self.options()) as j:
            self.assertEqual(correlations, [r["event_sha256"] for r in j.timeline()["records"]])
            self.assertEqual("UNKNOWN", j.project(3)["streams"][0]["heartbeat_freshness"])
            self.assertFalse(j.project(3)["effects_verified"])
        self.assertEqual(calls, self.authority.calls)

    def test_durable_ack_is_not_native_execution(self):
        b = receipt("dispatch_acknowledged")
        raw = events()[0]
        with an.AnchoredJournal.create(self.path, b["contexts"], **self.options()) as j:
            match = binding(b).join(raw, observed(b))
            self.assertEqual("REFERENCE_MATCH_NO_NATIVE_RUN", match["status"])
            stored = j.ingest(raw, 0, delivery="live")
            self.assertEqual(1, stored["cursor"]["records"])
            self.assertFalse(match["native_reference_match"])
            self.assertFalse(j.timeline()["effects_verified"])
            self.assertFalse(j.timeline()["admission_inferred"])

    def test_readonly_exact_prefix_join_survives_writer_progress(self):
        b = receipt()
        join = binding(b)
        rows = events()[:3]
        with an.AnchoredJournal.create(self.path, b["contexts"], **self.options()) as j:
            digests = []
            for n, raw in enumerate(rows[:2]):
                digests.append(join.join(raw, observed(b))["event_sha256"])
                j.ingest(raw, n, delivery="live")
            first = an.read_timeline(self.path, b["contexts"], read=self.authority.read, limit=1)
            snapshot = first["snapshot_cursor"]
            self.assertTrue(first["has_more"])
            self.assertEqual(digests[0], first["records"][0]["event_sha256"])
            j.ingest(rows[2], 2, delivery="live")
            calls = self.authority.calls
            rest = an.read_timeline(self.path, b["contexts"], read=self.authority.read,
                                    after=first["next_cursor"], through=snapshot, limit=2)
            self.assertEqual(digests[1:], [r["event_sha256"] for r in rest["records"]])
            self.assertEqual(snapshot, rest["next_cursor"])
            self.assertEqual("HISTORICAL_CUSTODY_ONLY", rest["observation"])
            self.assertFalse(rest["origin_attested"])
            self.assertFalse(rest["effects_verified"])
            self.assertEqual(calls, self.authority.calls)
            self.assertEqual(3, j.cursor()["records"])

    def test_foreign_attempt_cannot_be_committed_as_bound_event(self):
        b = receipt()
        raw = event(dict(ctx(), attempt_id="c"*32))
        with an.AnchoredJournal.create(self.path, b["contexts"], **self.options()) as j:
            with self.assertRaisesRegex(ev.EventError, "binding_event_context"):
                binding(b).join(raw, observed(b))
            initial = self.path.read_bytes()
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(raw, 0, delivery="live")
            self.assertEqual(initial, self.path.read_bytes())
            self.assertEqual(1, self.authority.calls)


if __name__ == "__main__":
    unittest.main()

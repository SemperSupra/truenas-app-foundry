"""Combined execution-reference binding, owner commit and independent reading.

Generated receipts and local file authority fixture only; not a native grant.
"""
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


class ObservationIntegrationTests(unittest.TestCase):
    def setUp(self):
        local = tempfile.TemporaryDirectory()
        independent = tempfile.TemporaryDirectory()
        self.addCleanup(local.cleanup)
        self.addCleanup(independent.cleanup)
        self.path = pathlib.Path(local.name) / "journal.jsonl"
        self.owner = FixtureAuthority(pathlib.Path(independent.name) / "anchor.json")

    def create(self, b):
        return an.AnchoredJournal.create(self.path, b["contexts"],
                                         read=self.owner.read, publish=self.owner.publish)

    def test_exact_native_reference_matches_committed_snapshot_during_write(self):
        b = receipt()
        join = binding(b)
        correlations = []
        with self.create(b) as j:
            for n, raw in enumerate(events()[:2]):
                result = join.join(raw, observed(b))
                self.assertTrue(result["native_reference_match"])
                j.ingest(raw, n, delivery="live")
                correlations.append(result["event_sha256"])
            page = an.read_timeline(self.path, b["contexts"], read=self.owner.read)
            self.assertEqual(correlations, [r["event_sha256"] for r in page["records"]])
            self.assertEqual(j.timeline(), {k:v for k,v in page.items()
                                            if k != "read_anchor_sha256"})
            for flag in ("origin_attested", "effects_verified", "admission_inferred",
                         "retry_authorized"):
                self.assertFalse(page[flag])
            self.assertEqual("RECENT", j.project(2)["streams"][0]["heartbeat_freshness"])
            self.assertEqual(3, self.owner.calls)

    def test_matching_uncommitted_event_does_not_enter_published_timeline(self):
        b = receipt()
        join = binding(b)
        rows = events()
        with self.create(b) as j:
            j.ingest(rows[0], 0, delivery="live")
            committed = join.join(rows[0], observed(b))
            pending = join.join(rows[1], observed(b))
            self.assertTrue(pending["native_reference_match"])
            self.owner.mode = "before"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(rows[1], 1, delivery="live")
            self.owner.mode = "normal"
            calls = self.owner.calls
            page = an.read_timeline(self.path, b["contexts"], read=self.owner.read)
            self.assertEqual([committed["event_sha256"]],
                             [r["event_sha256"] for r in page["records"]])
            self.assertGreater(self.path.stat().st_size,
                               page["snapshot_cursor"]["size_bytes"])
            self.assertEqual(calls, self.owner.calls)

    def test_wrong_attempt_and_ack_are_not_native_observation(self):
        b = receipt("dispatch_acknowledged")
        join = binding(b)
        raw = events()[0]
        with self.create(b) as j:
            match = join.join(raw, observed(b))
            self.assertEqual("REFERENCE_MATCH_NO_NATIVE_RUN", match["status"])
            self.assertFalse(match["native_reference_match"])
            j.ingest(raw, 0, delivery="live")
            foreign = dict(ctx(), attempt_id="c"*32)
            with self.assertRaisesRegex(ev.EventError, "binding_event_context"):
                join.join(event(foreign), observed(b))
            with self.assertRaisesRegex(ev.EventError, "anchor_read_unavailable"):
                an.read_timeline(self.path, [foreign], read=self.owner.read)
            page = an.read_timeline(self.path, b["contexts"], read=self.owner.read)
            self.assertEqual([match["event_sha256"]],
                             [r["event_sha256"] for r in page["records"]])
            self.assertFalse(page["effects_verified"])
            self.assertFalse(page["admission_inferred"])
            self.assertEqual(2, self.owner.calls)


if __name__ == "__main__":
    unittest.main()

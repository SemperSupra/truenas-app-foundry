"""Read-only bounded timeline over exact journal prefixes."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_events as ev
import foundry_operation_journal as jo
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "trace.jsonl"

    def test_paged_snapshot_survives_append(self):
        rows = events()
        with jo.Journal.create(self.path, [ctx()]) as j:
            for n, raw in enumerate(rows[:3]):
                j.ingest(raw, n, delivery="live")
            first = j.timeline(limit=1)
            self.assertEqual(1, first["next_cursor"]["records"])
            self.assertTrue(first["has_more"])
            self.assertEqual("started", first["records"][0]["event"]["event"])
            snapshot = first["snapshot_cursor"]
            j.ingest(rows[3], 3, delivery="live")
            page = j.timeline(after=first["next_cursor"], through=snapshot, limit=2)
            self.assertEqual([2, 3], [r["ordinal"] for r in page["records"]])
            self.assertFalse(page["has_more"])
            self.assertEqual(snapshot, page["next_cursor"])
            later = j.timeline(after=page["next_cursor"])
            self.assertEqual([4], [r["ordinal"] for r in later["records"]])
            self.assertEqual("terminal", later["records"][0]["event"]["event"])

    def test_duplicate_gap_refusal_distinct_arrivals(self):
        rows = events()
        bad = json.loads(rows[2])
        bad["evidence_sha256"] = "c"*64
        with jo.Journal.create(self.path, [ctx()]) as j:
            for n, raw in enumerate((rows[0], rows[0], rows[2], json.dumps(bad).encode())):
                j.ingest(raw, n, delivery="live")
            page = j.timeline()
            self.assertEqual(["ACCEPTED", "DUPLICATE", "GAP", "REFUSED"],
                             [r["disposition"] for r in page["records"]])
            self.assertEqual([1, 1, 3, 3], [r["event"]["sequence"] for r in page["records"]])
            self.assertEqual("sequence_conflict", page["records"][-1]["reason"])
            self.assertEqual("HISTORICAL_CUSTODY_ONLY", page["observation"])
            for flag in ("origin_attested", "effects_verified", "admission_inferred", "retry_authorized"):
                self.assertFalse(page[flag])
            self.assertNotIn("event_b64", json.dumps(page))
            self.assertEqual("CONFLICT", j.project(4)["streams"][0]["continuity"])

    def test_wrong_cursor_does_not_poison_journal(self):
        with jo.Journal.create(self.path, [ctx()]) as j:
            initial = j.cursor()
            j.ingest(events()[0], 0, delivery="live")
            for bad in (dict(initial, tail_sha256="b"*64),
                        dict(initial, size_bytes=initial["size_bytes"]+1),
                        dict(initial, journal_id="b"*32),
                        dict(initial, records=True)):
                with self.subTest(bad=bad), self.assertRaises(ev.EventError):
                    j.timeline(after=bad)
            with self.assertRaisesRegex(ev.EventError, "timeline_range"):
                j.timeline(after=j.cursor(), through=initial)
            with self.assertRaisesRegex(ev.EventError, "timeline_limit"):
                j.timeline(limit=True)
            self.assertEqual(1, len(j.timeline()["records"]))
            self.assertEqual([], j.timeline(after=j.cursor())["records"])
            self.assertEqual(initial, j.timeline(through=initial)["next_cursor"])

    def test_recovery_and_readback_are_nonrefreshing(self):
        rows = events()
        with jo.Journal.create(self.path, [ctx()]) as j:
            j.ingest(rows[0], 0, delivery="live")
            j.ingest(rows[1], 1, delivery="live")
            anchor = j.cursor()
            expected = j.timeline()
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            self.assertEqual(expected, j.timeline())
            self.assertEqual("UNKNOWN", j.project(1)["streams"][0]["heartbeat_freshness"])
            self.assertEqual(anchor, j.cursor())

    def test_tampered_snapshot_refuses_projection(self):
        with jo.Journal.create(self.path, [ctx()]) as j:
            j.ingest(events()[0], 0, delivery="live")
            before = self.path.read_bytes()
            self.path.write_bytes(before+b"partial")
            with self.assertRaisesRegex(ev.EventError, "journal_reconcile_required"):
                j.timeline()
            with self.assertRaisesRegex(ev.EventError, "journal_reconcile_required"):
                j.project(1)
            self.assertEqual(before+b"partial", self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()

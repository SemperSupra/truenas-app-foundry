"""Actual owned files plus a *fixture* external anchor adapter.

The fixture uses independent temp-directory storage and a serialized writer;
it is not a production CAS implementation or proof of cross-host durability.
"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_anchor as an
import foundry_operation_events as ev
import foundry_operation_journal as jo
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events


class FixtureAuthority:
    def __init__(self, path):
        self.path = path
        self.calls = 0
        self.mode = "normal"

    def read(self, scope):
        if self.mode == "unavailable":
            raise OSError("fixture")
        return json.loads(self.path.read_bytes()) if self.path.exists() else an.absent(scope)

    def publish(self, expected, desired):
        self.calls += 1
        if self.mode == "before":
            raise OSError("no write")
        if self.read(expected["scope_sha256"]) != expected:
            return {"status": "conflict"}
        if self.mode == "false_ack":
            return {"status": "committed", "expected_sha256": jo.digest(jo.encode(expected)),
                    "committed_sha256": jo.digest(jo.encode(desired))}
        scratch = self.path.with_suffix(".tmp")
        with scratch.open("wb") as stream:
            stream.write(jo.encode(desired))
            stream.flush()
            os.fsync(stream.fileno())
        scratch.replace(self.path)
        parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        if self.mode == "after":
            raise OSError("ack lost")
        return {"status": "committed", "expected_sha256": jo.digest(jo.encode(expected)),
                "committed_sha256": jo.digest(jo.encode(desired))}


class AnchorTests(unittest.TestCase):
    def setUp(self):
        self.local = tempfile.TemporaryDirectory()
        self.independent = tempfile.TemporaryDirectory()
        self.addCleanup(self.local.cleanup)
        self.addCleanup(self.independent.cleanup)
        self.path = pathlib.Path(self.local.name) / "journal.jsonl"
        self.owner = FixtureAuthority(pathlib.Path(self.independent.name) / "anchor.json")
        self.scope = an.scope_for([ctx()])

    def create(self):
        return an.AnchoredJournal.create(self.path, [ctx()], read=self.owner.read,
                                         publish=self.owner.publish)

    def resume(self):
        return an.AnchoredJournal.resume(self.path, [ctx()], read=self.owner.read,
                                         publish=self.owner.publish)

    def test_exact_commit_and_restart(self):
        rows = events()
        with self.create() as j:
            self.assertEqual(0, j.cursor()["records"])
            for n, raw in enumerate(rows[:2]):
                result = j.ingest(raw, n, delivery="live")
                self.assertEqual(self.owner.read(self.scope), result["anchor"])
                self.assertEqual(jo.digest(jo.encode(result["anchor"])), result["anchor_sha256"])
            self.assertEqual("RECENT", j.project(2)["streams"][0]["heartbeat_freshness"])
        self.assertEqual(3, self.owner.calls)
        with self.resume() as j:
            self.assertEqual("UNKNOWN", j.project(2)["streams"][0]["heartbeat_freshness"])
            self.assertEqual(2, j.timeline()["snapshot_cursor"]["records"])
        self.assertEqual(3, self.owner.calls)

    def test_local_advance_without_anchor_holds(self):
        with self.create() as j:
            anchor = self.owner.read(self.scope)
            self.owner.mode = "before"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(events()[0], 0, delivery="live")
            with self.assertRaises(ev.EventError):
                j.project(1)
            self.assertEqual(anchor, self.owner.read(self.scope))
            self.assertEqual(2, self.owner.calls)
        self.owner.mode = "normal"
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            self.resume()
        self.assertEqual(2, self.owner.calls)

    def test_lost_ack_recovery_does_not_repeat_commit(self):
        with self.create() as j:
            self.owner.mode = "after"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(events()[0], 0, delivery="live")
            self.assertEqual(2, self.owner.calls)
        self.owner.mode = "normal"
        with self.resume() as j:
            self.assertEqual(1, j.cursor()["records"])
            self.assertEqual("UNKNOWN", j.project(1)["streams"][0]["heartbeat_freshness"])
        self.assertEqual(2, self.owner.calls)

    def test_ack_without_independent_readback_refuses(self):
        with self.create() as j:
            self.owner.mode = "false_ack"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(events()[0], 0, delivery="live")
        self.assertEqual(2, self.owner.calls)
        self.owner.mode = "normal"
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            self.resume()

    def test_changed_anchor_blocks_before_local_append(self):
        with self.create() as j:
            before = self.path.read_bytes()
            snapshot = self.owner.read(self.scope)
            snapshot["cursor"]["tail_sha256"] = "b"*64
            self.owner.path.write_bytes(jo.encode(snapshot))
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(events()[0], 0, delivery="live")
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(1, self.owner.calls)

    def test_unavailable_is_not_absence(self):
        self.owner.mode = "unavailable"
        with self.assertRaisesRegex(ev.EventError, "anchor_read_unavailable"):
            self.create()
        self.assertFalse(self.path.exists())
        self.assertEqual(0, self.owner.calls)

    def test_invalid_scope_and_reinitialization_refused(self):
        with self.create() as j:
            self.assertEqual(0, j.cursor()["records"])
        with self.assertRaisesRegex(ev.EventError, "anchor_already_exists"):
            self.create()
        snapshot = self.owner.read(self.scope)
        snapshot["scope_sha256"] = "c"*64
        self.owner.path.write_bytes(jo.encode(snapshot))
        with self.assertRaisesRegex(ev.EventError, "anchor_read_unavailable"):
            self.resume()
        self.assertEqual(1, self.owner.calls)

    def test_duplicate_arrivals_commit_distinct_cursors(self):
        with self.create() as j:
            row = events()[0]
            a = j.ingest(row, 0, delivery="live")
            b = j.ingest(row, 1, delivery="live")
            self.assertEqual("DUPLICATE", b["disposition"])
            self.assertEqual(2, b["cursor"]["records"])
            self.assertNotEqual(a["anchor_sha256"], b["anchor_sha256"])
            self.assertEqual([1, 1], [x["event"]["sequence"] for x in j.timeline()["records"]])


if __name__ == "__main__":
    unittest.main()

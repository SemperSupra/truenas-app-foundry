"""Verify batch visibility and reconcile interruption against the owner anchor."""
import pathlib
import subprocess
import sys
import tempfile
import unittest

from test_foundry_operation_anchor import FixtureAuthority
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events
import foundry_operation_anchor as anchor
import foundry_operation_events as ev


class AnchorBatchTests(unittest.TestCase):
    def setUp(self):
        local = self.enterContext(tempfile.TemporaryDirectory())
        independent = self.enterContext(tempfile.TemporaryDirectory())
        self.path = pathlib.Path(local) / "journal.jsonl"
        self.owner = FixtureAuthority(pathlib.Path(independent) / "anchor.json")
        self.contexts = [ctx()]
        self.scope = anchor.scope_for(self.contexts)
        self.rows = events()

    def create(self, publish=None):
        return anchor.AnchoredJournal.create(self.path, self.contexts, read=self.owner.read,
                                             publish=publish or self.owner.publish)

    def resume(self):
        return anchor.AnchoredJournal.resume(self.path, self.contexts, read=self.owner.read,
                                             publish=self.owner.publish)

    def read(self, **options):
        return anchor.read_timeline(self.path, self.contexts, read=self.owner.read, **options)

    def test_batch_moves_one_anchor_and_retains_every_arrival(self):
        during_publish = []

        def observe_then_publish(expected, desired):
            if expected["state"] == "present":
                during_publish.append(self.read())
                self.assertGreater(self.path.stat().st_size, expected["cursor"]["size_bytes"])
            return self.owner.publish(expected, desired)

        with self.create(observe_then_publish) as writer:
            old = writer.cursor()
            result = writer.ingest_batch([
                (self.rows[0], 0, "live"), (self.rows[1], 1, "live"), (self.rows[1], 2, "live"),
            ])
            self.assertEqual(2, self.owner.calls)
            self.assertEqual(old, during_publish[0]["snapshot_cursor"])
            self.assertEqual([], during_publish[0]["records"])
            self.assertEqual([1, 2, 3], [r["cursor"]["records"] for r in result["arrivals"]])
            self.assertEqual(["ACCEPTED", "ACCEPTED", "DUPLICATE"],
                             [r["disposition"] for r in result["arrivals"]])
            self.assertEqual(result["anchor"], self.owner.read(self.scope))
            self.assertEqual(3, len(self.read()["records"]))
            self.assertEqual([], self.read(through=old)["records"])
        with self.resume() as writer:
            self.assertEqual("UNKNOWN", writer.project(2)["streams"][0]["heartbeat_freshness"])
        self.assertEqual(2, self.owner.calls)

    def test_bad_batch_shape_leaves_writer_reusable(self):
        with self.create() as writer:
            old = writer.cursor()
            entry = (self.rows[0], 0, "live")
            for value in ([], (entry,) * (anchor.MAX_BATCH_ARRIVALS + 1), [entry, (b"bad",)]):
                with self.subTest(value_type=type(value)), self.assertRaisesRegex(ev.EventError, "anchor_batch_"):
                    writer.ingest_batch(value)
            self.assertEqual(old, writer.cursor())
            self.assertEqual(1, self.owner.calls)
            accepted = writer.ingest_batch([entry] * anchor.MAX_BATCH_ARRIVALS)
            self.assertEqual(anchor.MAX_BATCH_ARRIVALS, accepted["anchor"]["cursor"]["records"])
            self.assertEqual(2, self.owner.calls)

    def test_failure_after_an_append_leaves_only_old_prefix_visible(self):
        with self.create() as writer:
            old = writer.cursor()
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                writer.ingest_batch([(self.rows[0], 1, "live"), (self.rows[1], 0, "live")])
            self.assertEqual(old, self.read()["snapshot_cursor"])
            self.assertGreater(self.path.stat().st_size, old["size_bytes"])
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                writer.ingest_batch([(self.rows[0], 2, "live")])
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            self.resume()
        self.assertEqual(1, self.owner.calls)

    def test_lost_batch_ack_does_not_repeat_publication_on_restart(self):
        with self.create() as writer:
            self.owner.mode = "after"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                writer.ingest_batch([(row, n, "live") for n, row in enumerate(self.rows[:2])])
            self.assertEqual(2, len(self.read()["records"]))
        self.owner.mode = "normal"
        with self.resume() as writer:
            self.assertEqual(2, writer.cursor()["records"])
            self.assertEqual("UNKNOWN", writer.project(0)["streams"][0]["heartbeat_freshness"])
        self.assertEqual(2, self.owner.calls)

    def test_process_exit_before_batch_publish_preserves_committed_prefix(self):
        with self.create() as writer:
            old = writer.ingest(self.rows[0], 0, delivery="live")["cursor"]
        test_dir = pathlib.Path(__file__).resolve().parent
        program = """
import os, pathlib, sys
sys.path.insert(0, sys.argv[1])
from test_foundry_operation_anchor import FixtureAuthority
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events
import foundry_operation_anchor as anchor
owner = FixtureAuthority(pathlib.Path(sys.argv[3]))
with anchor.AnchoredJournal.resume(pathlib.Path(sys.argv[2]), [ctx()], read=owner.read,
                                   publish=lambda *_: os._exit(37)) as writer:
    writer.ingest_batch([(raw, n, "live") for n, raw in enumerate(events()[1:3], 1)])
"""
        child = subprocess.run([sys.executable, "-c", program, str(test_dir),
                                str(self.path), str(self.owner.path)],
                               timeout=15, capture_output=True)
        self.assertEqual(37, child.returncode, child.stderr.decode())
        self.assertEqual(old, self.read()["snapshot_cursor"])
        self.assertEqual([1], [r["ordinal"] for r in self.read()["records"]])
        self.assertGreater(self.path.stat().st_size, old["size_bytes"])
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            self.resume()
        self.assertEqual(2, self.owner.calls)

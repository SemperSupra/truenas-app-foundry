"""Read-only anchored timeline using actual local files and a separate reader."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_anchor as an
import foundry_operation_events as ev
import foundry_operation_journal as jo
from test_foundry_operation_anchor import FixtureAuthority
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        local = tempfile.TemporaryDirectory()
        independent = tempfile.TemporaryDirectory()
        self.addCleanup(local.cleanup)
        self.addCleanup(independent.cleanup)
        self.path = pathlib.Path(local.name) / "journal.jsonl"
        self.owner = FixtureAuthority(pathlib.Path(independent.name) / "anchor.json")
        self.scope = an.scope_for([ctx()])

    def create(self):
        return an.AnchoredJournal.create(self.path, [ctx()], read=self.owner.read,
                                         publish=self.owner.publish)

    def test_separate_process_reads_while_writer_locked(self):
        rows = events()
        with self.create() as j:
            j.ingest(rows[0], 0, delivery="live")
            j.ingest(rows[1], 1, delivery="live")
            snapshot = self.owner.read(self.scope)
            before = self.path.read_bytes()
            # Existing resume requires the writer lock; inspection must not.
            with self.assertRaisesRegex(ev.EventError, "journal_writer_busy"):
                an.AnchoredJournal.resume(self.path, [ctx()], read=self.owner.read,
                                           publish=self.owner.publish)
            tools = pathlib.Path(__file__).resolve().parents[1] / "tools"
            script = (
                "import json,sys;sys.path.insert(0,sys.argv[1]);"
                "import foundry_operation_anchor as a;"
                "s=json.loads(sys.argv[4]);"
                "print(json.dumps(a.read_timeline(sys.argv[2],json.loads(sys.argv[3]),"
                "read=lambda _:s)))"
            )
            p = subprocess.run([sys.executable, "-c", script, str(tools), str(self.path),
                                json.dumps([ctx()]), json.dumps(snapshot)],
                               capture_output=True, check=True, timeout=8)
            actual = json.loads(p.stdout)
            self.assertEqual(j.timeline(), {k:v for k,v in actual.items()
                                            if k != "read_anchor_sha256"})
            self.assertEqual(jo.digest(jo.encode(snapshot)), actual["read_anchor_sha256"])
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(3, self.owner.calls)
            self.assertEqual("RECENT", j.project(2)["streams"][0]["heartbeat_freshness"])
            self.assertFalse(actual["origin_attested"])
            self.assertFalse(actual["retry_authorized"])

    def test_snapshot_paging_and_uncommitted_suffix(self):
        rows = events()
        with self.create() as j:
            for n, raw in enumerate(rows[:2]):
                j.ingest(raw, n, delivery="live")
            first = an.read_timeline(self.path, [ctx()], read=self.owner.read, limit=1)
            j.ingest(rows[2], 2, delivery="live")
            page = an.read_timeline(self.path, [ctx()], read=self.owner.read,
                                    after=first["next_cursor"],
                                    through=first["snapshot_cursor"])
            self.assertEqual([2], [r["ordinal"] for r in page["records"]])
            self.assertFalse(page["has_more"])
            self.owner.mode = "before"
            with self.assertRaisesRegex(ev.EventError, "anchor_reconcile_required"):
                j.ingest(rows[3], 3, delivery="live")
            self.owner.mode = "normal"
            calls = self.owner.calls
            current = an.read_timeline(self.path, [ctx()], read=self.owner.read)
            self.assertEqual(3, current["snapshot_cursor"]["records"])
            self.assertEqual([1, 2, 3], [r["ordinal"] for r in current["records"]])
            self.assertGreater(self.path.stat().st_size,
                               current["snapshot_cursor"]["size_bytes"])
            self.assertEqual(calls, self.owner.calls)
            self.assertEqual("HISTORICAL_CUSTODY_ONLY", current["observation"])

    def test_read_authority_unavailable_absent_and_wrong_context(self):
        with self.create() as j:
            j.ingest(events()[0], 0, delivery="live")
            self.owner.mode = "unavailable"
            with self.assertRaisesRegex(ev.EventError, "anchor_read_unavailable"):
                an.read_timeline(self.path, [ctx()], read=self.owner.read)
            self.owner.mode = "normal"
            with self.assertRaisesRegex(ev.EventError, "anchor_missing"):
                an.read_timeline(self.path, [ctx()], read=an.absent)
            with self.assertRaisesRegex(ev.EventError, "anchor_read_unavailable"):
                an.read_timeline(self.path, [dict(ctx(), source_sha="b"*40)],
                                 read=self.owner.read)
            self.assertEqual(1, j.cursor()["records"])

    def test_wrong_cursor_is_not_writer_failure(self):
        with self.create() as j:
            initial = j.cursor()
            j.ingest(events()[0], 0, delivery="live")
            with self.assertRaisesRegex(ev.EventError, "timeline_anchor_mismatch"):
                an.read_timeline(self.path, [ctx()], read=self.owner.read,
                                 after=dict(initial, tail_sha256="b"*64))
            self.assertEqual(1, j.cursor()["records"])
            self.assertEqual(1, len(j.timeline()["records"]))

    def test_tampered_prefix_and_unsafe_paths_refuse(self):
        with self.create() as j:
            j.ingest(events()[0], 0, delivery="live")
            before = self.path.read_bytes()
            alias = self.path.with_name("alias")
            alias.symlink_to(self.path)
            with self.assertRaises(OSError):
                an.read_timeline(alias, [ctx()], read=self.owner.read)
            hard = self.path.with_name("hard")
            os.link(self.path, hard)
            with self.assertRaisesRegex(ev.EventError, "journal_file_not_private"):
                an.read_timeline(self.path, [ctx()], read=self.owner.read)
            hard.unlink()
            self.path.chmod(0o644)
            with self.assertRaisesRegex(ev.EventError, "journal_file_not_private"):
                an.read_timeline(self.path, [ctx()], read=self.owner.read)
            self.path.chmod(0o600)
            self.path.write_bytes(before[:-1])
            with self.assertRaisesRegex(ev.EventError, "snapshot_short"):
                an.read_timeline(self.path, [ctx()], read=self.owner.read)
            changed = before.replace(b'"disposition":"ACCEPTED"', b'"disposition":"DUPLICATE"')
            self.path.write_bytes(changed)
            with self.assertRaises(ev.EventError):
                an.read_timeline(self.path, [ctx()], read=self.owner.read)
            self.assertEqual(changed, self.path.read_bytes())

    def test_short_reads_keep_exact_fixed_prefix(self):
        with self.create() as writer:
            rows = events()
            for ordinal, raw in enumerate(rows[:3]):
                writer.ingest(raw, ordinal, delivery="live")
            first = an.read_timeline(self.path, [ctx()], read=self.owner.read, limit=1)
            expected = an.read_timeline(self.path, [ctx()], read=self.owner.read,
                                        after=first["next_cursor"], through=first["snapshot_cursor"])
            pread = os.pread

            def short_read(fd, size, offset):
                return pread(fd, min(size, 37), offset)

            with mock.patch.object(jo.os, "pread", side_effect=short_read) as reads:
                actual = an.read_timeline(self.path, [ctx()], read=self.owner.read,
                                          after=first["next_cursor"], through=first["snapshot_cursor"])
            self.assertEqual(expected, actual)
            self.assertGreater(reads.call_count, 2)

    def test_rewrite_between_full_prefix_reads_refuses(self):
        with self.create() as writer:
            writer.ingest(events()[0], 0, delivery="live")
            before = self.path.read_bytes()
            pread = os.pread
            zero_offset_reads = 0

            def rewrite_before_readback(fd, size, offset):
                nonlocal zero_offset_reads
                if offset == 0:
                    zero_offset_reads += 1
                    if zero_offset_reads == 2:
                        with self.path.open("r+b") as output:
                            output.write(b"!" if before[:1] != b"!" else b"?")
                return pread(fd, size, offset)

            try:
                with mock.patch.object(jo.os, "pread", side_effect=rewrite_before_readback):
                    with self.assertRaisesRegex(ev.EventError, "snapshot_changed"):
                        an.read_timeline(self.path, [ctx()], read=self.owner.read)
            finally:
                self.path.write_bytes(before)
            self.assertEqual(2, zero_offset_reads)
            self.assertEqual(1, writer.cursor()["records"])

    def test_historical_read_does_not_reauthorize_policy(self):
        from test_foundry_operation_policy import OLD, NEW, GRANT, permit
        rows = []
        e = ev.Emitter(ctx(), OLD, lambda s: rows.append(s.encode()), policy_authorizer=permit)
        e.event("started", "runtime_realization")
        e.update_policy("runtime_realization", NEW, expected_revision=0, grant_sha256=GRANT)
        with an.AnchoredJournal.create(self.path, [ctx()], read=self.owner.read,
                                       publish=self.owner.publish,
                                       policy_authorizer=permit) as j:
            for n, raw in enumerate(rows):
                j.ingest(raw, n, delivery="live")
            result = an.read_timeline(self.path, [ctx()], read=self.owner.read)
            self.assertEqual("policy_changed", result["records"][1]["event"]["event"])
            self.assertNotIn("grant_sha256", json.dumps(result))
            self.assertNotIn(GRANT, json.dumps(result))
            self.assertFalse(result["admission_inferred"])


if __name__ == "__main__":
    unittest.main()

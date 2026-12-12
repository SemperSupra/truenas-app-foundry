"""Actual owned temporary file and subprocess restart controls."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_events as ev
import foundry_operation_journal as jo
from test_foundry_operation_events import ctx


def events():
    lines = []
    emitter = ev.Emitter(ctx(), {}, lambda s: lines.append(s.encode()))
    emitter.event("started", "runtime_realization")
    emitter.heartbeat("runtime_realization")
    emitter.event("progress", "runtime_realization", evidence_sha256="b"*64)
    emitter.event("terminal", "runtime_realization", outcome="completed")
    return lines


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "trace.jsonl"

    def replacement_fixture(self):
        original = self.path.parent / "original"
        original.mkdir(mode=0o700)
        moved = self.path.parent / "moved"
        substitute = self.path.parent / "substitute"
        substitute.mkdir(mode=0o755)
        path = original / self.path.name
        open_file = os.open
        replaced = False

        def open_after_replacement(file, flags, mode=0o777, *, dir_fd=None):
            nonlocal replaced
            if pathlib.Path(file).name == path.name and not replaced:
                original.rename(moved)
                substitute.rename(original)
                replaced = True
            return open_file(file, flags, mode, dir_fd=dir_fd)

        return path, moved, open_after_replacement

    def test_create_and_directory_sync_use_the_checked_directory(self):
        path, moved, open_after_replacement = self.replacement_fixture()
        original = path.parent.stat()
        synced_directories = []
        fsync = os.fsync

        def record_sync(fd):
            state = os.fstat(fd)
            if stat.S_ISDIR(state.st_mode):
                synced_directories.append((state.st_dev, state.st_ino))
            fsync(fd)

        with (mock.patch.object(jo.os, "open", side_effect=open_after_replacement),
              mock.patch.object(jo.os, "fsync", side_effect=record_sync)):
            with jo.Journal.create(path, [ctx()]) as writer:
                cursor = writer.ingest(events()[0], 0, delivery="live")["cursor"]
        self.assertFalse(path.exists())
        self.assertEqual([(original.st_dev, original.st_ino)], synced_directories)
        with jo.Journal.resume(moved / path.name, [ctx()], cursor) as resumed:
            self.assertEqual(cursor, resumed.cursor())

    def test_snapshot_uses_the_checked_directory(self):
        path, moved, open_after_replacement = self.replacement_fixture()
        with jo.Journal.create(path, [ctx()]) as writer:
            cursor = writer.ingest(events()[0], 0, delivery="live")["cursor"]
        with mock.patch.object(jo.os, "open", side_effect=open_after_replacement):
            page = jo.read_snapshot(path, [ctx()], cursor)
        self.assertEqual(cursor, page["snapshot_cursor"])
        self.assertEqual([1], [record["ordinal"] for record in page["records"]])
        self.assertFalse(path.exists())


    def test_restart_replays_never_refresh(self):
        rows = events()
        with jo.Journal.create(self.path, [ctx()]) as j:
            for n, raw in enumerate(rows[:3]):
                self.assertEqual("ACCEPTED", j.ingest(raw, n, delivery="live")["disposition"])
            self.assertEqual("RECENT", j.project(3)["streams"][0]["heartbeat_freshness"])
            anchor = j.cursor()
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            self.assertEqual(anchor, j.cursor())
            p = j.project(10)["streams"][0]
            self.assertEqual("UNKNOWN", p["heartbeat_freshness"])
            self.assertIsNone(p["progress_age_ns"])
            self.assertEqual("b"*64, p["progress_digest"])
            self.assertEqual("DUPLICATE", j.ingest(rows[1], 11, delivery="live")["disposition"])
            self.assertEqual("UNKNOWN", j.project(12)["streams"][0]["heartbeat_freshness"])
            j.ingest(rows[3], 13, delivery="live")
            self.assertEqual("completed", j.project(14)["streams"][0]["execution_outcome"])

    def test_out_of_order_and_conflict_persist(self):
        rows = events()
        changed = json.loads(rows[2])
        changed["evidence_sha256"] = "c"*64
        bad = json.dumps(changed).encode()
        with jo.Journal.create(self.path, [ctx()]) as j:
            j.ingest(rows[0], 0, delivery="live")
            self.assertEqual("GAP", j.ingest(rows[2], 1, delivery="live")["disposition"])
            self.assertEqual("REFUSED", j.ingest(bad, 2, delivery="live")["disposition"])
            self.assertEqual("CONFLICT", j.project(2)["streams"][0]["continuity"])
            anchor = j.cursor()
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            self.assertEqual("CONFLICT", j.project(0)["streams"][0]["continuity"])
            self.assertEqual("REFUSED", j.ingest(rows[1], 1, delivery="live")["disposition"])

    def test_semantically_refused_first_bytes_persist(self):
        rows = events()
        bad = json.loads(rows[1])
        bad["last_progress_age_ns"] = None
        raw = json.dumps(bad).encode()
        with jo.Journal.create(self.path, [ctx()]) as j:
            j.ingest(rows[0], 0, delivery="live")
            got = j.ingest(raw, 1, delivery="live")
            self.assertEqual(("REFUSED", "heartbeat_policy_drift"),
                             (got["disposition"], got["reason"]))
            anchor = j.cursor()
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            got = j.ingest(rows[1], 1, delivery="live")
            self.assertEqual(("REFUSED", "sequence_conflict"),
                             (got["disposition"], got["reason"]))
            self.assertEqual("CONFLICT", j.project(1)["streams"][0]["continuity"])

    def test_anchor_torn_tail_and_tamper(self):
        rows = events()
        with jo.Journal.create(self.path, [ctx()]) as j:
            j.ingest(rows[0], 0, delivery="live")
            old = j.cursor()
            j.ingest(rows[1], 1, delivery="live")
            anchor = j.cursor()
        data = self.path.read_bytes()
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            jo.Journal.resume(self.path, [ctx()], old)
        self.path.write_bytes(data[:old["size_bytes"]])
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            jo.Journal.resume(self.path, [ctx()], anchor)
        self.path.write_bytes(data + b'{"partial":')
        with self.assertRaisesRegex(ev.EventError, "journal_torn_or_changed"):
            jo.Journal.resume(self.path, [ctx()], anchor)
        self.assertTrue(self.path.read_bytes().endswith(b'{"partial":'))
        self.path.write_bytes(data.replace(b'"disposition":"ACCEPTED"', b'"disposition":"REFUSED"', 1))
        with self.assertRaises(ev.EventError):
            jo.Journal.resume(self.path, [ctx()], anchor)

    def test_writer_ownership_and_wrong_context(self):
        with jo.Journal.create(self.path, [ctx()]) as j:
            with self.assertRaisesRegex(ev.EventError, "journal_writer_busy"):
                jo.Journal.resume(self.path, [ctx()], j.cursor())
            with self.assertRaises(FileExistsError):
                jo.Journal.create(self.path, [ctx()])
            anchor = j.cursor()
            before = self.path.read_bytes()
            bad = json.loads(events()[0])
            bad["source_sha"] = "b"*40
            with self.assertRaisesRegex(ev.EventError, "journal_unbound_producer"):
                j.ingest(json.dumps(bad).encode(), 0, delivery="live")
            self.assertEqual(before, self.path.read_bytes())
        with self.assertRaisesRegex(ev.EventError, "journal_header"):
            jo.Journal.resume(self.path, [dict(ctx(), source_sha="b"*40)], anchor)
        alias = self.path.with_name("alias")
        alias.symlink_to(self.path)
        with self.assertRaises(OSError):
            jo.Journal.resume(alias, [ctx()], anchor)

    def test_bounded_and_ambiguous_sink(self):
        rows = events()
        with jo.Journal.create(self.path, [ctx()], max_records=1, max_events=1) as j:
            anchor = j.ingest(rows[0], 0, delivery="live")["cursor"]
            with self.assertRaisesRegex(ev.EventError, "journal_budget_exhausted"):
                j.ingest(rows[1], 1, delivery="live")
            with self.assertRaisesRegex(ev.EventError, "journal_reconcile_required"):
                j.project(2)
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            self.assertEqual(anchor, j.cursor())
        other = self.path.with_name("ambiguous")
        with jo.Journal.create(other, [ctx()]) as j:
            old = j.cursor()
            with mock.patch.object(jo.os, "fsync", side_effect=OSError("fixture failure")):
                with self.assertRaisesRegex(ev.EventError, "journal_reconcile_required"):
                    j.ingest(rows[0], 0, delivery="live")
            with self.assertRaises(ev.EventError):
                j.cursor()
        with self.assertRaisesRegex(ev.EventError, "journal_anchor_mismatch"):
            jo.Journal.resume(other, [ctx()], old)

    def test_actual_process_exit_and_fresh_receiver(self):
        tools = pathlib.Path(__file__).resolve().parents[1] / "tools"
        script = (
            "import json,os,sys;sys.path.insert(0,sys.argv[1]);"
            "import foundry_operation_journal as j;"
            "import foundry_operation_events as ev;"
            "c=json.loads(sys.argv[3]);q=j.Journal.create(sys.argv[2],[c]);"
            "e=ev.Emitter(c,{},lambda s:q.ingest(s.encode(),1,delivery='live'));"
            "e.event('started','runtime_realization');e.heartbeat('runtime_realization');"
            "print(json.dumps(q.cursor()),flush=True);os._exit(0)"
        )
        result = subprocess.run([sys.executable, "-c", script, str(tools), str(self.path),
                                 json.dumps(ctx())], check=True, capture_output=True, timeout=10)
        anchor = json.loads(result.stdout)
        with jo.Journal.resume(self.path, [ctx()], anchor) as j:
            self.assertEqual(2, j.cursor()["records"])
            self.assertEqual("UNKNOWN", j.project(1)["streams"][0]["heartbeat_freshness"])

    def test_policy_replay_requires_same_historical_disposition(self):
        from test_foundry_operation_policy import OLD, NEW, GRANT, permit
        rows = []
        e = ev.Emitter(ctx(), OLD, lambda s: rows.append(s.encode()), policy_authorizer=permit)
        e.event("started", "runtime_realization")
        e.update_policy("runtime_realization", NEW, expected_revision=0, grant_sha256=GRANT)
        with jo.Journal.create(self.path, [ctx()], policy_authorizer=permit) as j:
            for n, raw in enumerate(rows):
                self.assertEqual("ACCEPTED", j.ingest(raw, n, delivery="live")["disposition"])
            anchor = j.cursor()
        with self.assertRaisesRegex(ev.EventError, "journal_replay_disposition_changed"):
            jo.Journal.resume(self.path, [ctx()], anchor)
        with jo.Journal.resume(self.path, [ctx()], anchor, policy_authorizer=permit) as j:
            self.assertEqual(1, j.project(0)["streams"][0]["policy_revision"])
            self.assertEqual(NEW, j.project(0)["streams"][0]["effective_policy"])


if __name__ == "__main__":
    unittest.main()

import json
import pathlib
import queue
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_events as ev
import foundry_operation_trace as tr
from test_foundry_operation_events import ctx


def fixture(role="worker"):
    lines = []
    emitter = ev.Emitter(ctx(role), {}, lambda s: lines.append(s.encode()))
    emitter.event("started", "runtime_realization")
    emitter.heartbeat("runtime_realization")
    emitter.event("progress", "runtime_realization", evidence_sha256="b"*64)
    emitter.event("terminal", "runtime_realization", outcome="completed")
    return lines


class TraceTests(unittest.TestCase):
    def test_replay_does_not_refresh_and_duplicates_are_idempotent(self):
        lines = fixture()
        trace = tr.Trace([ctx()])
        for seq, row in enumerate(lines[:3]):
            self.assertEqual("ACCEPTED", trace.ingest(row, seq, delivery="replay"))
        self.assertEqual("DUPLICATE", trace.ingest(lines[1], 100, delivery="live"))
        state = trace.project(200)["streams"][0]
        self.assertEqual("UNKNOWN", state["heartbeat_freshness"])
        self.assertIsNone(state["progress_age_ns"])
        self.assertEqual("b"*64, state["progress_digest"])

    def test_gap_cannot_refresh_then_replayed_gap_recovers(self):
        lines = fixture()
        trace = tr.Trace([ctx()])
        trace.ingest(lines[0], 0, delivery="live")
        self.assertEqual("GAP", trace.ingest(lines[2], 1, delivery="live"))
        self.assertEqual("GAP", trace.project(1)["streams"][0]["continuity"])
        trace.ingest(lines[1], 2, delivery="replay")
        trace.ingest(lines[2], 3, delivery="replay")
        state = trace.project(3)["streams"][0]
        self.assertEqual("CONTIGUOUS", state["continuity"])
        self.assertEqual("UNKNOWN", state["heartbeat_freshness"])

    def test_pending_heartbeat_cannot_be_relabelled_live(self):
        lines = []
        emitter = ev.Emitter(ctx(), {}, lambda s: lines.append(s.encode()))
        emitter.event("started", "runtime_realization")
        emitter.event("phase_enter", "runtime_realization")
        emitter.heartbeat("runtime_realization")
        for initial in ("live", "replay"):
            trace = tr.Trace([ctx()])
            trace.ingest(lines[0], 0, delivery="live")
            self.assertEqual("GAP", trace.ingest(lines[2], 1, delivery=initial))
            trace.ingest(lines[1], 2, delivery="replay")
            trace.ingest(lines[2], 3, delivery="live")
            state = trace.project(3)["streams"][0]
            self.assertEqual("CONTIGUOUS", state["continuity"])
            self.assertEqual("UNKNOWN", state["heartbeat_freshness"])
            self.assertIsNone(state["heartbeat_age_ns"])

    def test_replayed_progress_digest_does_not_inherit_old_live_age(self):
        lines = []
        e = ev.Emitter(ctx(), {}, lambda s: lines.append(s.encode()))
        e.event("progress", "runtime_realization", evidence_sha256="b"*64)
        e.event("progress", "runtime_realization", evidence_sha256="c"*64)
        trace = tr.Trace([ctx()])
        trace.ingest(lines[0], 1, delivery="live")
        self.assertEqual(4, trace.project(5)["streams"][0]["progress_age_ns"])
        trace.ingest(lines[1], 6, delivery="replay")
        state = trace.project(7)["streams"][0]
        self.assertEqual("c"*64, state["progress_digest"])
        self.assertIsNone(state["progress_age_ns"])

    def test_projection_policy_is_not_mutable_receiver_state(self):
        lines = fixture()
        trace = tr.Trace([ctx()])
        trace.ingest(lines[0], 0, delivery="live")
        trace.ingest(lines[1], 1, delivery="live")
        exported = trace.project(2)["streams"][0]["effective_policy"]
        exported["stale_after_s"] = 86400
        state = trace.project(16 * 10**9)["streams"][0]
        self.assertEqual(15, state["effective_policy"]["stale_after_s"])
        self.assertEqual("SUSPECT", state["heartbeat_freshness"])

    def test_conflicting_future_sequence_and_pending_budget(self):
        lines = fixture()
        trace = tr.Trace([ctx()], max_events=3)
        trace.ingest(lines[0], 0, delivery="live")
        self.assertEqual("GAP", trace.ingest(lines[2], 1, delivery="live"))
        row = json.loads(lines[2])
        row["evidence_sha256"] = "c"*64
        with self.assertRaisesRegex(ev.EventError, "sequence_conflict"):
            trace.ingest(json.dumps(row).encode(), 2, delivery="live")
        self.assertEqual("CONFLICT", trace.project(2)["streams"][0]["continuity"])
        small = tr.Trace([ctx()], max_events=2)
        small.ingest(lines[0], 0, delivery="live")
        small.ingest(lines[2], 1, delivery="live")
        with self.assertRaisesRegex(ev.EventError, "event_budget_exhausted"):
            small.ingest(lines[1], 2, delivery="replay")
        self.assertEqual("GAP", small.project(2)["streams"][0]["continuity"])

    def test_conflicting_duplicate_stays_unknown(self):
        lines = fixture()
        trace = tr.Trace([ctx()])
        trace.ingest(lines[0], 0, delivery="live")
        row = json.loads(lines[0])
        row["phase"] = "dispatch"
        with self.assertRaisesRegex(ev.EventError, "sequence_conflict"):
            trace.ingest(json.dumps(row).encode(), 1, delivery="live")
        self.assertEqual("CONFLICT", trace.project(1)["streams"][0]["continuity"])
        with self.assertRaises(ev.EventError):
            trace.ingest(lines[1], 2, delivery="live")

    def test_heartbeat_role_and_terminal_independent(self):
        worker, observer = ctx(), dict(ctx("observer"), span_id="c"*16)
        lines = []
        w = ev.Emitter(worker, {}, lambda s: lines.append(s.encode()))
        o = ev.Emitter(observer, {}, lambda s: lines.append(s.encode()))
        w.heartbeat("runtime_realization")
        o.heartbeat("qualification")
        w.event("terminal", "runtime_realization", outcome="completed")
        t = tr.Trace([worker, observer])
        for i, line in enumerate(lines):
            t.ingest(line, i, delivery="live")
        p = t.project(16 * 10**9)
        self.assertEqual("TERMINAL_REPORTED", p["streams"][0]["heartbeat_freshness"])
        self.assertEqual("SUSPECT", p["streams"][1]["heartbeat_freshness"])
        self.assertIsNone(p["streams"][0]["retirement"])
        self.assertFalse(p["effects_verified"])
        self.assertFalse(p["retry_authorized"])

    def test_bad_origin_shape_and_limits(self):
        lines = fixture()
        t = tr.Trace([ctx()], max_events=1)
        for key, value in (("role", "observer"), ("trace_id", "d"*32),
                           ("event_time", "not-a-time"), ("secret", "synthetic")):
            row = json.loads(lines[0])
            row[key] = value
            with self.subTest(key=key), self.assertRaises(ev.EventError):
                t.ingest(json.dumps(row).encode(), 0, delivery="live")
        t.ingest(lines[0], 0, delivery="live")
        with self.assertRaisesRegex(ev.EventError, "event_budget_exhausted"):
            t.ingest(lines[1], 1, delivery="live")

    def test_real_worker_cadence(self):
        # Actual subprocess sends cooperative pulses with a one-second minimum.
        # The producer's monotonic intervals are measured, not inferred from sleeps.
        c = ctx()
        code = ("import sys,time,json; sys.path.insert(0,sys.argv[1]); "
                "import foundry_operation_events as ev; "
                "e=ev.Emitter(json.loads(sys.argv[2]), "
                "{'heartbeat_interval_s':1,'stale_after_s':3,'heartbeat_detail':'detailed'},"
                "lambda line: print(line,end='',flush=True)); "
                "e.event('started','runtime_realization'); "
                "e.heartbeat('runtime_realization'); e.heartbeat('runtime_realization'); "
                "time.sleep(1.05); e.heartbeat('runtime_realization'); "
                "e.event('terminal','runtime_realization',outcome='completed')")
        tools = pathlib.Path(__file__).resolve().parents[1] / "tools"
        result = subprocess.run([sys.executable, "-u", "-c", code, str(tools), json.dumps(c)],
                                capture_output=True, check=True, timeout=8)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        pulses = [row for row in rows if row["event"] == "worker_heartbeat"]
        self.assertEqual(2, len(pulses))
        self.assertGreaterEqual(pulses[1]["elapsed_ns"] - pulses[0]["elapsed_ns"], 10**9)
        self.assertEqual(1, pulses[1]["suppressed_since_last_event"]["heartbeat"])
        self.assertTrue(all(row["last_progress_age_ns"] is None for row in pulses))
        self.assertEqual("completed", rows[-1]["outcome"])

    def test_real_owned_worker_pulse_and_stall(self):
        # Actual child emits one worker pulse, then intentionally stops reporting.
        # A separate receiver observes timeout without inferring completion.
        c = ctx()
        code = ("import sys,time,json; sys.path.insert(0,sys.argv[1]); "
                "import foundry_operation_events as ev; "
                "e=ev.Emitter(json.loads(sys.argv[2]), "
                "{'heartbeat_interval_s':1,'stale_after_s':2},"
                "lambda line: print(line,end='',flush=True)); "
                "e.event('started','runtime_realization'); "
                "e.heartbeat('runtime_realization'); time.sleep(20)")
        tools = pathlib.Path(__file__).resolve().parents[1] / "tools"
        child = subprocess.Popen([sys.executable, "-u", "-c", code, str(tools), json.dumps(c)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        q = queue.Queue()
        def reader():
            for line in child.stdout:
                q.put((line, time.monotonic_ns()))
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            trace = tr.Trace([c])
            for _ in range(2):
                line, observed = q.get(timeout=5)
                trace.ingest(line, observed, delivery="live")
            self.assertEqual("RECENT", trace.project(time.monotonic_ns())["streams"][0]["heartbeat_freshness"])
            self.assertIsNone(child.poll())
            time.sleep(2.1)
            p = trace.project(time.monotonic_ns())
            self.assertEqual("SUSPECT", p["streams"][0]["heartbeat_freshness"])
            self.assertIsNone(p["streams"][0]["execution_outcome"])
            self.assertIsNone(child.poll())
            self.assertFalse(p["retry_authorized"])
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            thread.join(timeout=5)
            child.stdout.close()
            child.stderr.close()


if __name__ == "__main__":
    unittest.main()

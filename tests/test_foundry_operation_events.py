"""Generated lifecycle signals only. No site, provider, or private data."""
import json
import pathlib
import sys
import subprocess
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_events as ev


def ctx(role="worker"):
    data = {k: "a" * n for k, n in ev.IDENTITIES.items()}
    data.update(component="foundry", role=role, parent_span_id="b" * 16)
    return data


class Clock:
    ns = 0

    def __call__(self):
        return self.ns


class EventsTest(unittest.TestCase):
    def make(self, policy=None, role="worker", sink=None):
        self.lines, self.clock = [], Clock()
        return ev.Emitter(ctx(role), policy or {}, sink or self.lines.append, self.clock)

    def rows(self):
        return [json.loads(line) for line in self.lines]

    def test_mandatory_trace(self):
        e = self.make({"event_detail": "minimal", "log_level": "error"})
        e.event("started", "admission")
        e.event("admission", "admission", outcome="accepted")
        e.event("dispatch", "dispatch", outcome="accepted")
        e.event("phase_enter", "runtime_realization")
        e.event("progress", "runtime_realization", evidence_sha256="b" * 64)
        e.event("verification", "qualification", outcome="verified")
        e.event("reconciliation", "reconciliation", outcome="completed")
        e.event("retirement", "retirement", outcome="unknown")
        e.event("terminal", "retirement", outcome="completed")
        rows = self.rows()
        self.assertEqual(list(range(1, 10)), [r["sequence"] for r in rows])
        self.assertEqual(1, len({r["traceparent"] for r in rows}))
        self.assertEqual(1, len({r["operation_id"] for r in rows}))
        self.assertEqual("unknown", rows[-2]["outcome"])
        with self.assertRaises(ev.EventError):
            e.heartbeat("retirement")

    def test_independent_rates_and_progress(self):
        e = self.make({"log_level": "debug", "log_interval_s": 2,
                       "event_interval_s": 3, "heartbeat_interval_s": 4,
                       "stale_after_s": 12, "heartbeat_detail": "detailed",
                       "event_detail": "detailed"})
        e.event("started", "runtime_realization")
        self.assertTrue(e.heartbeat("runtime_realization"))
        self.assertTrue(e.log("runtime_realization", "debug", "observation"))
        self.assertTrue(e.sample("runtime_realization", "resource"))
        self.assertFalse(e.heartbeat("runtime_realization"))
        self.assertFalse(e.log("runtime_realization", "debug", "observation"))
        self.assertFalse(e.sample("runtime_realization", "resource"))
        self.clock.ns = 2 * 10**9
        self.assertTrue(e.log("runtime_realization", "debug", "observation"))
        self.assertFalse(e.sample("runtime_realization", "resource"))
        self.clock.ns = 3 * 10**9
        self.assertTrue(e.sample("runtime_realization", "resource"))
        self.assertFalse(e.heartbeat("runtime_realization"))
        e.event("progress", "runtime_realization", evidence_sha256="b" * 64)
        self.clock.ns = 4 * 10**9
        self.assertTrue(e.heartbeat("runtime_realization"))
        pulses = [r for r in self.rows() if r["event"] == "worker_heartbeat"]
        self.assertIsNone(pulses[0]["last_progress_age_ns"])
        self.assertEqual(10**9, pulses[1]["last_progress_age_ns"])
        self.assertEqual(1, len([r for r in self.rows() if r["event"] == "progress"]))
        self.assertTrue(any(sum(r["suppressed_since_last_event"].values()) > 0
                            for r in self.rows()))

    def test_observer_not_worker_and_staleness(self):
        e = self.make(role="observer")
        e.heartbeat("qualification")
        self.assertEqual("observer_heartbeat", self.rows()[0]["event"])
        self.assertEqual("UNKNOWN", ev.freshness(None, {}))
        self.assertEqual("UNKNOWN", ev.freshness(-1, {}))
        self.assertEqual("RECENT", ev.freshness(14 * 10**9, {}))
        self.assertEqual("SUSPECT", ev.freshness(15 * 10**9, {}))
        with self.assertRaises(ev.EventError):
            self.make(role="control").heartbeat("dispatch")

    def test_policy_refusals(self):
        for p in ({"heartbeat_interval_s": 0}, {"heartbeat_interval_s": True},
                  {"stale_after_s": 9}, {"log_level": []}, {"event_detail": "off"},
                  {"heartbeat_detail": "off"}, {"event_interval_s": -1},
                  {"log_interval_s": 3601}, {"unknown": True}):
            with self.subTest(p=p), self.assertRaises(ev.EventError):
                self.make(p)

    def test_reject_raw_fields_and_mandatory_unsampled(self):
        e = self.make({"log_level": "error", "event_detail": "minimal"})
        for action in (lambda: e.event("phase_enter", "secret path"),
                       lambda: e.event("progress", "verify"),
                       lambda: e.event("started", "plan", code="raw credential"),
                       lambda: e.event("evidence", "verify", evidence_sha256="0" * 64),
                       lambda: e.event("terminal", "verify")):
            with self.assertRaises(ev.EventError):
                action()
        self.assertFalse(e.log("plan", "debug", "observation"))
        self.assertFalse(e.sample("plan", "resource"))
        self.assertTrue(e.log("plan", "warning", "provider_unavailable"))
        e.event("phase_enter", "plan")
        self.assertEqual(["diagnostic_log", "phase_enter"], [r["event"] for r in self.rows()])

    def test_sink_error_no_retry(self):
        calls = []
        def broken(line):
            calls.append(line)
            raise OSError("private payload")
        e = self.make(sink=broken)
        with self.assertRaisesRegex(ev.EventError, "^sink_failure_reconcile$"):
            e.event("started", "plan")
        with self.assertRaisesRegex(ev.EventError, "^stream_unavailable$"):
            e.event("started", "plan")
        self.assertEqual(1, len(calls))

    def test_bad_context_and_clock(self):
        for key, val in (("trace_id", "0" * 32), ("parent_span_id", "a" * 16),
                         ("assignment_id", []), ("role", "unknown"),
                         ("source_sha", "raw")):
            with self.subTest(key=key), self.assertRaises(ev.EventError):
                ev.Emitter(dict(ctx(), **{key: val}), {}, self.lines.append if hasattr(self, "lines") else lambda _: None)
        e = self.make()
        self.clock.ns = -1
        with self.assertRaisesRegex(ev.EventError, "monotonic_clock_regressed"):
            e.event("started", "plan")

    def test_attempt_correlation_distinct_incarnations(self):
        events = []
        first = ev.Emitter(ctx(), {}, events.append)
        second = ev.Emitter(dict(ctx(), attempt_id="c"*32, incarnation_id="d"*32,
                                 span_id="c"*16, parent_span_id="a"*16), {}, events.append)
        first.event("started", "dispatch")
        second.event("started", "runtime_realization")
        a, b = map(json.loads, events)
        self.assertEqual(a["operation_id"], b["operation_id"])
        self.assertEqual(a["trace_id"], b["trace_id"])
        self.assertEqual(a["span_id"], b["parent_span_id"])
        self.assertNotEqual(a["attempt_id"], b["attempt_id"])
        self.assertEqual((1, 1), (a["sequence"], b["sequence"]))

    def test_existing_lifecycle_cli_compatibility_and_event_stream(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "tools/foundry_lifecycle.py"
        with tempfile.TemporaryDirectory() as tmp:
            context = pathlib.Path(tmp) / "context.json"
            context.write_text(json.dumps({"context": ctx("control"), "policy": {}}))
            plain = subprocess.run([sys.executable, str(script), "recipe"],
                                   capture_output=True, check=True)
            traced = subprocess.run([sys.executable, str(script), "recipe",
                                     "--event-context", str(context)],
                                    capture_output=True, check=True)
            self.assertEqual(plain.stdout, traced.stdout)
            self.assertEqual(b"", plain.stderr)
            rows = [json.loads(line) for line in traced.stderr.splitlines()]
            self.assertEqual(["started", "phase_enter", "evidence", "phase_exit", "terminal"],
                             [row["event"] for row in rows])
            self.assertEqual("completed", rows[-1]["outcome"])
            self.assertEqual(5, rows[-1]["sequence"])
            import hashlib
            self.assertEqual(hashlib.sha256(traced.stdout).hexdigest(),
                             rows[2]["evidence_sha256"])
            refused = subprocess.run([sys.executable, str(script), "plan",
                                      "--event-context", str(context)], capture_output=True)
            self.assertEqual(2, refused.returncode)
            failed = [json.loads(line) for line in refused.stderr.splitlines()]
            self.assertEqual("failed", failed[-1]["outcome"])
            context.write_text('{"context":{},"context":{},"policy":{}}')
            invalid = subprocess.run([sys.executable, str(script), "recipe",
                                      "--event-context", str(context)], capture_output=True)
            self.assertEqual(2, invalid.returncode)
            self.assertEqual(b"", invalid.stderr)


if __name__ == "__main__":
    unittest.main()

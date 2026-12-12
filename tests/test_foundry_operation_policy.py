"""Authorized in-process policy tuning, not deployed access control."""
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import foundry_operation_events as ev
import foundry_operation_trace as tr
from test_foundry_operation_events import ctx, Clock

GRANT = "d"*64
OLD = ev.validate_policy({})
NEW = ev.validate_policy({"heartbeat_interval_s": 1, "heartbeat_detail": "detailed",
                          "stale_after_s": 60, "event_detail": "minimal",
                          "log_level": "debug", "log_interval_s": 0,
                          "event_interval_s": 2})


def permit(proposal):
    return proposal == ev.policy_transition(ctx(), OLD, NEW, 1, GRANT)


class PolicyTests(unittest.TestCase):
    def make(self, authorizer=permit):
        self.lines, self.clock = [], Clock()
        e = ev.Emitter(ctx(), OLD, lambda s: self.lines.append(s.encode()), self.clock,
                       policy_authorizer=authorizer)
        e.event("started", "runtime_realization")
        return e

    def change(self, e, **kw):
        return e.update_policy("runtime_realization", kw.pop("policy", NEW),
                               expected_revision=kw.pop("revision", 0),
                               grant_sha256=kw.pop("grant", GRANT), **kw)

    def test_authorized_change_and_effective_behavior(self):
        e = self.make()
        e.heartbeat("runtime_realization")
        self.clock.ns = 16 * 10**9
        self.assertEqual(1, self.change(e))
        self.assertTrue(e.heartbeat("runtime_realization"))
        self.assertFalse(e.heartbeat("runtime_realization"))
        self.assertTrue(e.log("runtime_realization", "debug", "observation"))
        self.assertTrue(e.log("runtime_realization", "debug", "observation"))
        self.assertFalse(e.sample("runtime_realization", "resource"))
        self.clock.ns += 10**9
        self.assertTrue(e.heartbeat("runtime_realization"))
        e.event("terminal", "runtime_realization", outcome="completed")
        rows = [json.loads(r) for r in self.lines]
        self.assertEqual("policy_changed", rows[2]["event"])
        self.assertEqual(NEW, rows[2]["new_policy"])
        self.assertEqual(GRANT, rows[2]["grant_sha256"])
        self.assertEqual(1, rows[2]["policy_revision"])
        self.assertIsNone(rows[3]["last_progress_age_ns"])

    def test_receiver_never_resurrects_pre_change_pulse(self):
        e = self.make()
        e.heartbeat("runtime_realization")
        self.clock.ns = 16 * 10**9
        self.change(e)
        e.heartbeat("runtime_realization")
        trace = tr.Trace([ctx()], policy_authorizer=permit)
        trace.ingest(self.lines[0], 0, delivery="live")
        trace.ingest(self.lines[1], 0, delivery="live")
        self.assertEqual("SUSPECT", trace.project(16*10**9)["streams"][0]["heartbeat_freshness"])
        trace.ingest(self.lines[2], 16*10**9, delivery="live")
        state = trace.project(16*10**9)["streams"][0]
        self.assertEqual("UNKNOWN", state["heartbeat_freshness"])
        self.assertEqual(NEW, state["effective_policy"])
        self.assertEqual(1, state["policy_revision"])
        trace.ingest(self.lines[3], 17*10**9, delivery="replay")
        self.assertEqual("UNKNOWN", trace.project(17*10**9)["streams"][0]["heartbeat_freshness"])
        self.assertEqual("DUPLICATE", trace.ingest(self.lines[3], 18*10**9, delivery="live"))
        self.assertEqual("UNKNOWN", trace.project(18*10**9)["streams"][0]["heartbeat_freshness"])

    def test_unbound_policy_change_refuses(self):
        e = self.make()
        self.change(e)
        for auth in (None, lambda _: False, lambda _: 1):
            trace = tr.Trace([ctx()], policy_authorizer=auth)
            trace.ingest(self.lines[0], 0, delivery="live")
            with self.assertRaisesRegex(ev.EventError, "policy_change_not_authorized"):
                trace.ingest(self.lines[1], 1, delivery="live")
            state = trace.project(1)["streams"][0]
            self.assertEqual(OLD, state["effective_policy"])
            self.assertEqual(0, state["policy_revision"])
            self.assertEqual("GAP", state["continuity"])
        trace = tr.Trace([ctx()], policy_authorizer=permit)
        trace.ingest(self.lines[0], 0, delivery="live")
        bad = json.loads(self.lines[1])
        bad["new_policy"]["stale_after_s"] = 86400
        with self.assertRaises(ev.EventError):
            trace.ingest(json.dumps(bad).encode(), 1, delivery="live")

    def test_refused_policy_cannot_be_replaced_at_same_sequence(self):
        e = self.make()
        self.change(e)
        trace = tr.Trace([ctx()], policy_authorizer=lambda _: False)
        trace.ingest(self.lines[0], 0, delivery="live")
        with self.assertRaisesRegex(ev.EventError, "policy_change_not_authorized"):
            trace.ingest(self.lines[1], 1, delivery="live")
        replacement = json.loads(self.lines[0])
        replacement["sequence"] = 2
        del replacement["effective_policy"]
        with self.assertRaisesRegex(ev.EventError, "sequence_conflict"):
            trace.ingest(json.dumps(replacement).encode(), 2, delivery="live")
        state = trace.project(3)["streams"][0]
        self.assertEqual("CONFLICT", state["continuity"])
        self.assertEqual(0, state["policy_revision"])
        self.assertEqual(OLD, state["effective_policy"])

    def test_refused_initial_pulse_cannot_establish_policy(self):
        lines = []
        e = ev.Emitter(ctx(), OLD, lambda s: lines.append(s.encode()), Clock())
        e.heartbeat("runtime_realization")
        invalid = json.loads(lines[0])
        invalid["last_progress_age_ns"] = None
        trace = tr.Trace([ctx()])
        with self.assertRaisesRegex(ev.EventError, "heartbeat_policy_drift"):
            trace.ingest(json.dumps(invalid).encode(), 0, delivery="live")
        state = trace.project(1)["streams"][0]
        self.assertIsNone(state["effective_policy"])
        self.assertEqual("GAP", state["continuity"])
        with self.assertRaisesRegex(ev.EventError, "sequence_conflict"):
            trace.ingest(lines[0], 2, delivery="live")

    def test_refused_clock_record_cannot_be_replaced_at_same_sequence(self):
        e = self.make()
        self.clock.ns = 2 * 10**9
        e.event("phase_enter", "runtime_realization")
        self.clock.ns += 10**9
        e.heartbeat("runtime_realization")
        trace = tr.Trace([ctx()])
        trace.ingest(self.lines[0], 0, delivery="live")
        trace.ingest(self.lines[1], 1, delivery="live")
        invalid = json.loads(self.lines[2])
        invalid["elapsed_ns"] = 0
        with self.assertRaisesRegex(ev.EventError, "producer_clock"):
            trace.ingest(json.dumps(invalid).encode(), 2, delivery="live")
        with self.assertRaisesRegex(ev.EventError, "sequence_conflict"):
            trace.ingest(self.lines[2], 3, delivery="live")
        self.assertEqual("UNKNOWN", trace.project(4)["streams"][0]["heartbeat_freshness"])

    def test_rejected_producer_changes_are_audited(self):
        for auth in (None, lambda _: False, lambda _: 1):
            e = self.make(auth)
            with self.assertRaisesRegex(ev.EventError, "policy_authorization_refused"):
                self.change(e)
            self.assertEqual("policy_refused", json.loads(self.lines[-1])["event"])
            e.heartbeat("runtime_realization")
            self.assertNotIn("last_progress_age_ns", json.loads(self.lines[-1]))
        e = self.make()
        for kw in ({"revision": True}, {"revision": 1}, {"grant": "0"*64},
                   {"policy": {}}, {"policy": OLD}):
            with self.subTest(kw=kw), self.assertRaises(ev.EventError):
                self.change(e, **kw)
        self.assertEqual(1, self.change(e))
        with self.assertRaisesRegex(ev.EventError, "policy_revision_conflict"):
            self.change(e)

    def test_callback_cannot_mutate_policy_and_sink_failure_holds(self):
        def mutate(p):
            valid = permit(p)
            p["new_policy"]["stale_after_s"] = 86400
            return valid
        e = self.make(mutate)
        self.change(e)
        self.assertEqual(NEW, json.loads(self.lines[-1])["new_policy"])
        trace = tr.Trace([ctx()], policy_authorizer=mutate)
        trace.ingest(self.lines[0], 0, delivery="live")
        trace.ingest(self.lines[1], 1, delivery="live")
        self.assertEqual(NEW, trace.project(1)["streams"][0]["effective_policy"])
        def sink(line):
            if json.loads(line)["event"] == "policy_changed":
                raise OSError("private diagnostic")
        e = ev.Emitter(ctx(), OLD, sink, self.clock, policy_authorizer=permit)
        e.event("started", "runtime_realization")
        with self.assertRaisesRegex(ev.EventError, "sink_failure_reconcile"):
            self.change(e)
        with self.assertRaisesRegex(ev.EventError, "stream_unavailable"):
            e.heartbeat("runtime_realization")


if __name__ == "__main__":
    unittest.main()

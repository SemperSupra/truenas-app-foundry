"""Bounded read-only correlation of Foundry operation events.

The caller supplies expected context and trusted live-vs-replay delivery mode.
Correlation is not authentication, effect verification or admission. A receiver
cannot refresh liveness from old bytes or compare foreign monotonic clocks.
"""
from __future__ import annotations

import hashlib
import json

if __package__:
    from . import foundry_operation_events as ev
else:
    import foundry_operation_events as ev

MAX_BYTES = 16384
CONTEXT_KEYS = set(ev.IDENTITIES) | {"parent_span_id", "component", "role"}
COMMON = CONTEXT_KEYS | {"schema", "traceparent", "sequence", "event_time",
    "elapsed_ns", "event", "phase", "suppressed_since_last_event"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        ev.require(key not in result, "duplicate_event_key")
        result[key] = value
    return result


def decode(raw):
    ev.require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "event_size")
    try:
        row = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise ev.EventError("invalid_event_json") from None
    ev.require(type(row) is dict and COMMON <= set(row), "event_shape")
    context = ev.validate_context({k: row[k] for k in CONTEXT_KEYS})
    ev.require(row["schema"] == ev.SCHEMA and row["traceparent"] ==
               "00-%s-%s-01" % (context["trace_id"], context["span_id"]), "trace_identity")
    ev.require(type(row["sequence"]) is int and row["sequence"] > 0 and
               type(row["elapsed_ns"]) is int and row["elapsed_ns"] >= 0 and
               ev.member(row["phase"], ev.PHASES), "event_order")
    ev.require(type(row["event_time"]) is str and len(row["event_time"]) <= 40,
               "event_time")
    try:
        stamp = ev.dt.datetime.fromisoformat(row["event_time"])
        ev.require(stamp.utcoffset() == ev.dt.timedelta(0), "event_time_utc")
    except ValueError:
        raise ev.EventError("event_time_invalid") from None
    suppressed = row["suppressed_since_last_event"]
    ev.require(type(suppressed) is dict and set(suppressed) == {"log", "sample", "heartbeat"}
               and all(type(v) is int and v >= 0 for v in suppressed.values()), "suppression")
    extra = set(row) - COMMON
    if row["sequence"] == 1:
        ev.require("effective_policy" in extra, "initial_policy_required")
        ev.require(ev.validate_policy(row["effective_policy"]) == row["effective_policy"],
                   "effective_policy")
        extra.remove("effective_policy")
    kind = row["event"]
    if ev.member(kind, ev.KINDS):
        ev.require(extra == {"outcome", "reason_code", "evidence_sha256"}, "lifecycle_shape")
        ev.require(row["outcome"] is None or ev.member(row["outcome"], ev.OUTCOMES), "outcome")
        ev.require(ev.member(row["reason_code"], ev.CODES), "reason_code")
        digest = row["evidence_sha256"]
        ev.require(digest is None or ev.hexid(digest, 64), "evidence_digest")
        ev.require(kind not in {"progress", "evidence"} or digest is not None, "evidence_required")
        ev.require(kind != "terminal" or row["outcome"] is not None, "terminal_outcome")
    elif kind == "policy_changed":
        ev.require(row["sequence"] > 1 and extra == {"policy_revision", "new_policy", "grant_sha256"},
                   "policy_change_shape")
        ev.require(type(row["policy_revision"]) is int and row["policy_revision"] >= 1
                   and ev.hexid(row["grant_sha256"], 64), "policy_change_identity")
        ev.require(ev.validate_policy(row["new_policy"]) == row["new_policy"], "full_policy_required")
    elif ev.member(kind, {"worker_heartbeat", "observer_heartbeat"}):
        ev.require(kind == context["role"] + "_heartbeat", "heartbeat_origin")
        ev.require(extra in (set(), {"last_progress_age_ns"}), "heartbeat_shape")
        age = row.get("last_progress_age_ns")
        ev.require(age is None or (type(age) is int and 0 <= age <= row["elapsed_ns"]), "progress_age")
    elif kind == "diagnostic_log":
        ev.require(extra == {"severity", "reason_code"} and ev.member(row["severity"], ev.LEVELS)
                   and ev.member(row["reason_code"], ev.CODES), "log_shape")
    elif kind == "diagnostic_sample":
        ev.require(extra in ({"reason_code"}, {"reason_code", "producer_age_ns"})
                   and ev.member(row["reason_code"], ev.CODES), "sample_shape")
        if "producer_age_ns" in row:
            ev.require(type(row["producer_age_ns"]) is int and
                       row["producer_age_ns"] == row["elapsed_ns"], "sample_age")
    else:
        raise ev.EventError("unknown_event")
    return row, context


class Trace:
    def __init__(self, contexts, max_events=4096, *, policy_authorizer=None):
        ev.require(type(contexts) is list and 0 < len(contexts) <= 64, "context_inventory")
        ev.require(type(max_events) is int and 1 <= max_events <= 65536, "event_budget")
        self._states, self._max, self._count, self._last_received = {}, max_events, 0, None
        self._pending_count = 0
        self._policy_authorizer = policy_authorizer
        operation = trace = None
        for expected in contexts:
            c = ev.validate_context(expected)
            if operation is None:
                operation, trace = c["operation_id"], c["trace_id"]
            ev.require((operation, trace) == (c["operation_id"], c["trace_id"]), "trace_scope")
            ev.require(c["span_id"] not in self._states, "span_collision")
            self._states[c["span_id"]] = {"context": c, "digests": {}, "pending": {}, "highest": 0,
                "conflict": False, "last": None, "policy": None, "policy_revision": 0, "live_heartbeat": None,
                "live_progress": None, "progress_digest": None,
                "verification": None, "retirement": None, "terminal": None}
        self.operation_id, self.trace_id = operation, trace

    def ingest(self, raw, received_ns, *, delivery):
        ev.require(type(received_ns) is int and received_ns >= 0 and
                   (self._last_received is None or received_ns >= self._last_received),
                   "receiver_clock")
        ev.require(ev.member(delivery, {"live", "replay"}), "delivery_mode")
        row, c = decode(raw)
        state = self._states.get(c["span_id"])
        ev.require(state is not None and state["context"] == c, "unbound_producer")
        seq, digest = row["sequence"], hashlib.sha256(raw).hexdigest()
        self._last_received = received_ns
        if seq in state["digests"]:
            if state["digests"][seq] != digest:
                state["conflict"] = True
                raise ev.EventError("sequence_conflict")
            return "DUPLICATE"
        ev.require(not state["conflict"], "stream_conflict")
        pending = state["pending"]
        if seq in pending and pending[seq] != digest:
            state["conflict"] = True
            raise ev.EventError("sequence_conflict")
        state["highest"] = max(state["highest"], seq)
        ev.require(state["terminal"] is None, "after_terminal")
        # Preserve the first structurally valid, context-bound bytes even
        # when subsequent semantic validation refuses them. Replacement is
        # a sequence conflict, not a way to erase the rejected observation.
        # This is bounded receiver custody, NOT source authentication.
        first_seen = seq not in pending
        if first_seen:
            ev.require(self._count + self._pending_count < self._max, "event_budget_exhausted")
            pending[seq] = digest
            self._pending_count += 1
        if seq != len(state["digests"]) + 1:
            return "GAP"
        last = state["last"]
        ev.require(last is None or row["elapsed_ns"] >= last["elapsed_ns"], "producer_clock")
        policy = dict(row["effective_policy"]) if seq == 1 else state["policy"]
        kind = row["event"]
        # A previously refused or out-of-order record is historical.
        fresh_delivery = delivery == "live" and first_seen
        if kind == "policy_changed":
            p = ev.policy_transition(c, state["policy"], row["new_policy"],
                                     row["policy_revision"], row["grant_sha256"])
            ev.require(p["revision"] == state["policy_revision"] + 1 and
                       p["old_policy"] != p["new_policy"] and
                       ev.authorized(self._policy_authorizer, p), "policy_change_not_authorized")
            state["policy"] = dict(p["new_policy"])
            state["policy_revision"] = p["revision"]
            # A larger stale threshold must never resurrect the old pulse.
            # Only a fresh subsequent producer pulse establishes freshness.
            state["live_heartbeat"] = None
        elif kind in {"worker_heartbeat", "observer_heartbeat"}:
            detailed = policy["heartbeat_detail"] == "detailed"
            ev.require(("last_progress_age_ns" in row) is detailed, "heartbeat_policy_drift")
            if fresh_delivery:
                state["live_heartbeat"] = received_ns
        elif kind == "progress":
            state["progress_digest"] = row["evidence_sha256"]
            # The progress timestamp must refer to the current digest, not
            # an older live checkpoint subsequently superseded by replay.
            state["live_progress"] = received_ns if fresh_delivery else None
        elif kind in {"verification", "retirement", "terminal"}:
            state[kind] = row["outcome"]
        if seq == 1:
            state["policy"] = policy
        if seq in pending:
            del pending[seq]
            self._pending_count -= 1
        state["digests"][seq] = digest
        state["last"] = row
        self._count += 1
        return "ACCEPTED"

    def project(self, now_ns):
        ev.require(type(now_ns) is int and now_ns >= 0 and
                   (self._last_received is None or now_ns >= self._last_received), "receiver_clock")
        streams = []
        for state in self._states.values():
            c, last = state["context"], state["last"]
            seq = len(state["digests"])
            continuity = ("CONFLICT" if state["conflict"] else
                          "GAP" if state["highest"] > seq else "CONTIGUOUS" if seq else "EMPTY")
            def age(key):
                return None if state[key] is None else now_ns - state[key]
            heartbeat_age = age("live_heartbeat")
            freshness = (ev.freshness(heartbeat_age, state["policy"])
                         if continuity == "CONTIGUOUS" else "UNKNOWN")
            if state["terminal"] is not None:
                freshness = "TERMINAL_REPORTED" if continuity == "CONTIGUOUS" else "UNKNOWN"
            streams.append({"span_id": c["span_id"], "parent_span_id": c["parent_span_id"],
                "attempt_id": c["attempt_id"], "assignment_id": c["assignment_id"],
                "incarnation_id": c["incarnation_id"], "component": c["component"],
                "role": c["role"], "last_sequence": seq, "continuity": continuity,
                "phase": None if last is None else last["phase"],
                "heartbeat_age_ns": heartbeat_age, "heartbeat_freshness": freshness,
                "progress_age_ns": age("live_progress"), "progress_digest": state["progress_digest"],
                "execution_outcome": state["terminal"], "verification": state["verification"],
                "retirement": state["retirement"], "policy_revision": state["policy_revision"], "effective_policy": (None if state["policy"] is None else dict(state["policy"]))})
        return {"schema": "foundry-operation-trace-projection/v1",
                "operation_id": self.operation_id, "trace_id": self.trace_id,
                "streams": streams, "origin_attested": False, "effects_verified": False,
                "admission_inferred": False, "retry_authorized": False}

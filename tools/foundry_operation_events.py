"""Public-safe lifecycle event producer, no scheduler or execution authority.

One writer per producer incarnation; callers persist/reconcile their own native
identities and evidence. Worker pulses must be called by the worker, not a
supervisor timer. No raw messages, arguments or exception bodies in this stream.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time

SCHEMA = "foundry-operation-event/v1"
PHASES = frozenset(("admission", "dispatch", "source_rendering", "normalized_ir",
    "target_lowering", "deployment_artifact", "runtime_realization", "qualification",
    "plan", "verify", "recipe", "reconciliation", "retirement", "waiting"))
COMPONENTS = frozenset(("admission", "dispatch", "executor", "foundry", "runtime",
    "validator", "reconciler", "observer"))
ROLES = frozenset(("worker", "observer", "control", "validator"))
KINDS = frozenset(("started", "admission", "dispatch", "phase_enter", "phase_exit",
    "progress", "waiting", "cancel_requested", "evidence", "verification",
    "reconciliation", "retirement", "terminal", "policy_refused"))
OUTCOMES = frozenset(("accepted", "refused", "started", "completed", "failed",
    "cancelled", "unknown", "blocked", "verified", "verify_failed", "no_op",
    "reconcile_required", "waiting"))
CODES = frozenset(("none", "input_invalid", "contract_refused", "effect_unknown",
    "provider_unavailable", "deadline", "resource", "checkpoint", "observation",
    "sink_failure", "unexpected_error"))
LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
DEFAULTS = {"log_level": "info", "log_interval_s": 1, "event_detail": "normal",
    "event_interval_s": 1, "heartbeat_interval_s": 5, "heartbeat_detail": "minimal",
    "stale_after_s": 15}
IDENTITIES = {"operation_id": 32, "attempt_id": 32, "assignment_id": 32,
    "incarnation_id": 32, "clock_domain_id": 32, "trace_id": 32,
    "span_id": 16, "source_sha": 40, "target_sha256": 64}


class EventError(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise EventError(code)


def hexid(value, size):
    return (type(value) is str and re.fullmatch("[0-9a-f]{%d}" % size, value)
            is not None and value != "0" * size)


def member(value, choices):
    return type(value) is str and value in choices


def validate_context(context):
    require(type(context) is dict and set(context) == set(IDENTITIES) |
            {"parent_span_id", "component", "role"}, "context_shape")
    require(all(hexid(context[key], size) for key, size in IDENTITIES.items()),
            "context_identity")
    parent = context["parent_span_id"]
    require(parent is None or (hexid(parent, 16) and parent != context["span_id"]),
            "parent_span")
    require(member(context["component"], COMPONENTS) and member(context["role"], ROLES),
            "producer_role")
    return dict(context)


def validate_policy(policy):
    require(type(policy) is dict and set(policy) <= set(DEFAULTS), "policy_shape")
    p = dict(DEFAULTS, **policy)
    require(member(p["log_level"], LEVELS), "log_level")
    require(member(p["event_detail"], {"minimal", "normal", "detailed"}), "event_detail")
    require(member(p["heartbeat_detail"], {"minimal", "detailed"}), "heartbeat_detail")
    for key in ("log_interval_s", "event_interval_s"):
        require(type(p[key]) is int and 0 <= p[key] <= 3600, key)
    require(type(p["heartbeat_interval_s"]) is int and 1 <= p["heartbeat_interval_s"] <= 3600,
            "heartbeat_interval")
    require(type(p["stale_after_s"]) is int and
            2 * p["heartbeat_interval_s"] <= p["stale_after_s"] <= 86400, "stale_after")
    return p


def policy_transition(context, old_policy, new_policy, revision, grant_sha256):
    """Exact proposal for the caller's existing authorization boundary."""
    require(type(revision) is int and revision >= 1, "policy_revision")
    require(hexid(grant_sha256, 64), "policy_grant_digest")
    return {"context": validate_context(context), "old_policy": validate_policy(old_policy),
            "new_policy": validate_policy(new_policy), "revision": revision,
            "grant_sha256": grant_sha256}


def authorized(authorizer, proposal):
    # A digest alone is never authorization. No default allow, no exception
    # bodies. The adapter owns authenticated grant/identity verification.
    if not callable(authorizer):
        return False
    try:
        # Isolate callback mutations from the candidate and caller state.
        return authorizer(json.loads(json.dumps(proposal))) is True
    except Exception:
        return False


def freshness(age_ns, policy):
    """Age since receipt on the observer's own monotonic clock, not sender clock."""
    p = validate_policy(policy)
    if type(age_ns) is not int or age_ns < 0:
        return "UNKNOWN"
    return "SUSPECT" if age_ns >= p["stale_after_s"] * 10**9 else "RECENT"


class Emitter:
    def __init__(self, context, policy, sink, clock=time.monotonic_ns, *, policy_authorizer=None):
        self._context = validate_context(context)
        self._policy = validate_policy(policy)
        self._policy_revision = 0
        self._policy_authorizer = policy_authorizer
        self._sink, self._clock = sink, clock
        self._lock = threading.Lock()
        self._seq = 0
        self._origin = self._last = clock()
        self._pulse = self._progress = self._log = self._sample = None
        self._suppressed = {"log": 0, "sample": 0, "heartbeat": 0}
        self._closed = self._broken = False

    def _time(self):
        require(not self._broken and not self._closed, "stream_unavailable")
        now = self._clock()
        require(type(now) is int and now >= self._last, "monotonic_clock_regressed")
        self._last = now
        return now

    def _write(self, now, kind, phase, **fields):
        require(member(phase, PHASES), "phase")
        c = self._context
        event = {"schema": SCHEMA, **c, "traceparent":
                 "00-%s-%s-01" % (c["trace_id"], c["span_id"]),
                 "sequence": self._seq + 1,
                 "event_time": dt.datetime.now(dt.timezone.utc).isoformat(),
                 "elapsed_ns": now - self._origin, "event": kind, "phase": phase,
                 "suppressed_since_last_event": dict(self._suppressed), **fields}
        if self._seq == 0:
            event["effective_policy"] = dict(self._policy)
        try:
            self._sink(json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n")
        except Exception:
            self._broken = True
            raise EventError("sink_failure_reconcile") from None
        self._seq += 1
        self._suppressed = dict.fromkeys(self._suppressed, 0)
        return True

    def event(self, kind, phase, *, outcome=None, code="none", evidence_sha256=None):
        require(member(kind, KINDS) and member(phase, PHASES), "event_kind_or_phase")
        require(outcome is None or member(outcome, OUTCOMES), "outcome")
        require(member(code, CODES), "reason_code")
        require(evidence_sha256 is None or hexid(evidence_sha256, 64), "evidence_digest")
        require(kind not in {"progress", "evidence"} or evidence_sha256 is not None,
                "evidence_required")
        require(kind != "terminal" or outcome is not None, "terminal_outcome")
        with self._lock:
            now = self._time()
            self._write(now, kind, phase, outcome=outcome, reason_code=code,
                        evidence_sha256=evidence_sha256)
            if kind == "progress":
                self._progress = now
            if kind == "terminal":
                self._closed = True

    def update_policy(self, phase, new_policy, *, expected_revision, grant_sha256):
        """Apply one externally authorized tuning revision; no effect grant.

        Call only at an existing controlled adapter boundary. The callback
        must be bounded and non-reentrant. Unconfigured callback refuses.
        """
        require(member(phase, PHASES), "phase")
        with self._lock:
            now = self._time()
            require(self._seq > 0, "policy_change_requires_started_stream")
            try:
                require(type(expected_revision) is int and expected_revision == self._policy_revision,
                        "policy_revision_conflict")
                require(type(new_policy) is dict and set(new_policy) == set(DEFAULTS),
                        "full_policy_required")
                p = policy_transition(self._context, self._policy, new_policy,
                                      expected_revision + 1, grant_sha256)
                require(p["old_policy"] != p["new_policy"], "policy_no_change")
                require(authorized(self._policy_authorizer, p), "policy_authorization_refused")
            except EventError:
                self._write(now, "policy_refused", phase, outcome="refused",
                            reason_code="contract_refused", evidence_sha256=None)
                raise
            # Emit the audit record BEFORE changing settings; an ambiguous
            # sink failure leaves the producer broken and policy unchanged.
            self._write(now, "policy_changed", phase, policy_revision=p["revision"],
                        new_policy=p["new_policy"], grant_sha256=p["grant_sha256"])
            self._policy = dict(p["new_policy"])
            self._policy_revision = p["revision"]
            return self._policy_revision

    def heartbeat(self, phase):
        """Explicit producer pulse: does not imply progress or successful effect."""
        require(member(phase, PHASES), "phase")
        role = self._context["role"]
        require(role in {"worker", "observer"}, "heartbeat_role")
        with self._lock:
            now = self._time()
            p = self._policy
            if self._pulse is not None and now - self._pulse < p["heartbeat_interval_s"] * 10**9:
                self._suppressed["heartbeat"] += 1
                return False
            details = {}
            if p["heartbeat_detail"] == "detailed":
                details["last_progress_age_ns"] = (None if self._progress is None
                                                   else now - self._progress)
            self._write(now, role + "_heartbeat", phase, **details)
            self._pulse = now
            return True

    def log(self, phase, level, code):
        require(member(phase, PHASES) and member(level, LEVELS) and member(code, CODES),
                "diagnostic_shape")
        with self._lock:
            now = self._time()
            p = self._policy
            if LEVELS[level] < 30 and (LEVELS[level] < LEVELS[p["log_level"]] or
                    (self._log is not None and now - self._log < p["log_interval_s"] * 10**9)):
                self._suppressed["log"] += 1
                return False
            self._write(now, "diagnostic_log", phase, severity=level, reason_code=code)
            self._log = now
            return True

    def sample(self, phase, code):
        """Optional diagnostic event; never use for transitions or evidence."""
        require(member(phase, PHASES) and member(code, CODES), "sample_shape")
        with self._lock:
            now = self._time()
            p = self._policy
            if p["event_detail"] == "minimal" or (self._sample is not None and
                    now - self._sample < p["event_interval_s"] * 10**9):
                self._suppressed["sample"] += 1
                return False
            fields = {"reason_code": code}
            if p["event_detail"] == "detailed":
                fields["producer_age_ns"] = now - self._origin
            self._write(now, "diagnostic_sample", phase, **fields)
            self._sample = now
            return True

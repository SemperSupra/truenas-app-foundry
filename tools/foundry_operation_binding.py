"""Read-only, explicit cross-component execution reference join.

The existing authority must supply the exact scoped binding receipt and its
independently verified digest. No derivation/truncation of native refs into
Foundry IDs, no new grant/registry, no conversion of native diagnostic logs
into worker events, and no inferred execution effect or source authentication.
"""
from __future__ import annotations

import hashlib
import json
import re

if __package__:
    from . import foundry_operation_events as ev
    from . import foundry_operation_trace as tr
else:
    import foundry_operation_events as ev
    import foundry_operation_trace as tr

SCHEMA = "foundry-execution-binding/v1"
MAX_BYTES = 32768
REFS = {"work_ref", "delegation_ref", "assignment_ref", "request_sha256",
        "grant_sha256"}
STAGES = {"admitted", "dispatch_acknowledged", "native_observed"}
NATIVE_KEYS = {"provider", "run_ref", "run_id", "run_attempt", "workflow_source_sha",
               "readback_sha256"}
KEYS = REFS | {"schema", "stage", "claim_commit_sha", "lease_sha256",
               "native", "contexts"}


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def optional_hex(value, length):
    return value is None or ev.hexid(value, length)


def validate(value):
    ev.require(type(value) is dict and set(value) == KEYS and
               value["schema"] == SCHEMA and ev.member(value["stage"], STAGES),
               "binding_shape")
    ev.require(all(ev.hexid(value[k], 64) for k in REFS), "binding_reference")
    ev.require(optional_hex(value["claim_commit_sha"], 40) and
               optional_hex(value["lease_sha256"], 64), "binding_optional_reference")
    stage = value["stage"]
    native = value["native"]
    if stage == "admitted":
        ev.require(value["claim_commit_sha"] is None and native is None, "binding_admission_stage")
    else:
        ev.require(ev.hexid(value["claim_commit_sha"], 40), "binding_claim_required")
        if stage == "dispatch_acknowledged":
            ev.require(native is None, "binding_ack_is_not_run")
        else:
            ev.require(type(native) is dict and set(native) == NATIVE_KEYS and
                       native["provider"] == "github-actions" and
                       ev.hexid(native["run_ref"], 64) and
                       type(native["run_id"]) is str and
                       re.fullmatch(r"[1-9][0-9]{0,19}", native["run_id"]) is not None and
                       type(native["run_attempt"]) is int and native["run_attempt"] == 1 and
                       ev.hexid(native["workflow_source_sha"], 40) and
                       ev.hexid(native["readback_sha256"], 64), "binding_native_identity")
    contexts = value["contexts"]
    ev.require(type(contexts) is list and 0 < len(contexts) <= 64, "binding_contexts")
    keys = ("operation_id", "attempt_id", "assignment_id", "trace_id")
    shared, spans = None, set()
    for c in contexts:
        c = ev.validate_context(c)
        identity = tuple(c[k] for k in keys)
        if shared is None:
            shared = identity
        ev.require(identity == shared and c["span_id"] not in spans, "binding_context_scope")
        spans.add(c["span_id"])
    return json.loads(encode(value))


def parse(raw, expected_sha256):
    ev.require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES and
               ev.hexid(expected_sha256, 64) and digest(raw) == expected_sha256,
               "binding_exact_bytes")
    try:
        value = json.loads(raw, object_pairs_hook=tr.unique)
        ev.require(encode(value) == raw, "binding_canonical")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ev.EventError("binding_invalid_json") from None
    return validate(value)


def exact_projection(actual, expected):
    # Traverse only the fixed expected structure. Do not serialize a giant
    # foreign payload, arbitrary objects or extra fields just to reject it.
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        return (len(actual) == len(expected) and
                all(k in actual and exact_projection(actual[k], v)
                    for k, v in expected.items()))
    return actual == expected


class Binding:
    """One finite attempt scope, with externally authenticated receipt custody."""

    def __init__(self, raw, expected_sha256, *, verify_receipt=None):
        value = parse(raw, expected_sha256)
        # Exact byte identity alone does not establish trusted provenance.
        # The existing private owning adapter verifies the receipt; no
        # default allow and no effect is performed by this callback contract.
        accepted = False
        if callable(verify_receipt):
            try:
                accepted = verify_receipt(raw, expected_sha256) is True
            except Exception:
                pass
        ev.require(accepted, "binding_authority_unverified")
        self._receipt = value
        self._sha = expected_sha256
        self._contexts = {c["span_id"]: c for c in value["contexts"]}

    def join(self, event_raw, observed):
        """Compare a separately read, minimized native binding projection.

        observed is not arbitrary stderr: it must be supplied by the owning
        authenticated read path. Unknown/missing shared refs stay unknown.
        This returns a scoped correlation, never an authenticated event or
        authorization to execute or retry. No synthetic sequence or pulse.
        """
        row, c = tr.decode(event_raw)
        ev.require(self._contexts.get(c["span_id"]) == c, "binding_event_context")
        b = self._receipt
        expected = {k: b[k] for k in REFS | {"claim_commit_sha", "lease_sha256"}}
        expected["native"] = b["native"]
        # Exact comparison of typed values, including bool-vs-int, and no
        # acceptance of extra free-form payloads.
        matched = exact_projection(observed, expected)
        if not matched:
            status = "UNKNOWN_OR_MISMATCHED"
        elif b["stage"] != "native_observed":
            status = "REFERENCE_MATCH_NO_NATIVE_RUN"
        else:
            status = "MATCHED_SCOPED_NATIVE_REFERENCES"
        native = b["native"]
        return {
            "schema": "foundry-execution-correlation/v1",
            "binding_sha256": self._sha, "event_sha256": digest(event_raw),
            "operation_id": c["operation_id"], "attempt_id": c["attempt_id"],
            "assignment_id": c["assignment_id"], "trace_id": c["trace_id"],
            "span_id": c["span_id"], "event_sequence": row["sequence"],
            "stage": b["stage"], "status": status, "reference_match": matched,
            "native_reference_match": bool(matched and native is not None),
            "lease_reference_present": b["lease_sha256"] is not None,
            "origin_attested": False, "worker_liveness_inferred": False,
            "effects_verified": False, "admission_inferred": False,
            "retry_authorized": False,
        }

"""Independent public-only acceptance-classification fixture; no private data."""
from __future__ import annotations

FIELDS = (
    "source_digest_verified",
    "platform_release_verified",
    "private_binary_verified",
    "native_auth_observed",
    "confirmed_logout_observed",
    "origin_effect_witness_verified",
    "origin_isolation_verified",
    "owned_cleanup_verified",
    "separate_acceptance_authority",
)


def classify(candidate: dict) -> str:
    """Fail closed: a protocol receipt is not a native product acceptance."""
    if not isinstance(candidate, dict) or candidate.get("schema") != "public.qual-evidence/v1":
        return "UNSUPPORTED"
    if candidate.get("raw_secrets") or candidate.get("public_runtime_has_private_source"):
        return "DISCLOSURE_BOUNDARY"
    if candidate.get("historical_verdict") == "FAIL" and candidate.get("rewrote_history"):
        return "HISTORY_TAMPER"
    if not isinstance(candidate.get("run_id"), str) or not candidate["run_id"].startswith("synthetic-"):
        return "PROVENANCE_MISSING"
    if not isinstance(candidate.get("source_sha256"), str) or len(candidate["source_sha256"]) != 64:
        return "PROVENANCE_MISSING"
    if candidate.get("platform_only"):
        return "PLATFORM_ONLY"
    if all(candidate.get(field) is True for field in FIELDS):
        if candidate.get("same_actor_self_accepted") is True:
            return "SELF_ACCEPTANCE_FORBIDDEN"
        return "EVIDENCE_SHAPE_COMPLETE_NOT_INDEPENDENTLY_AUTHENTICATED"
    return "NATIVE_EVIDENCE_INCOMPLETE"

"""Read-only Tool Belt handler for one owner-selected Foundry timeline."""
from __future__ import annotations

if __package__:
    from . import foundry_operation_anchor as anchor
    from . import foundry_operation_events as events
    from . import foundry_operation_journal as journal
else:
    import foundry_operation_anchor as anchor
    import foundry_operation_events as events
    import foundry_operation_journal as journal


CURSOR_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": sorted(anchor.CURSOR_FIELDS),
    "properties": {
        "journal_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
        "records": {"type": "integer", "minimum": 0, "maximum": journal.HARD_RECORDS},
        "tail_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "size_bytes": {"type": "integer", "minimum": 1, "maximum": journal.HARD_BYTES},
    },
}
INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "after": CURSOR_SCHEMA,
        "through": CURSOR_SCHEMA,
        "limit": {"type": "integer", "minimum": 1, "maximum": 128, "default": 64},
    },
    "dependentRequired": {"after": ["through"]},
}


def read_operation_timeline(arguments, *, authorized_source):
    """Project historical custody using a fresh authorization decision.

    The host supplies a no-argument callback closed over its verified
    principal and selected binding. It resolves (path, contexts, anchor read)
    for this invocation, or returns None on denial. No client argument guides
    source selection. The host owns authentication and tool registration.
    """
    events.require(type(arguments) is dict and arguments.keys() <= INPUT_SCHEMA["properties"].keys(),
                   "timeline_arguments")
    limit = arguments.get("limit", 64)
    events.require(type(limit) is int and 1 <= limit <= 128, "timeline_limit")
    # Freeze the validated, finite primitive request before invoking the
    # owner adapter. The caller's mutable cursor dictionaries are not the
    # authority's selected source and cannot drift across that call.
    options = {"limit": limit}
    for field in ("after", "through"):
        if field in arguments:
            cursor = arguments[field]
            events.require(anchor.valid_cursor(cursor), "timeline_cursor")
            options[field] = dict(cursor)
    events.require("after" not in options or "through" in options, "timeline_snapshot_required")

    try:
        source = authorized_source()
        if type(source) is tuple and len(source) == 3:
            path, contexts, read = source
            if callable(read):
                return anchor.read_timeline(path, contexts, read=read, **options)
    except Exception:
        # Owner adapter failures, including unexpected exceptions, are not
        # suitable for client-facing detail. The owner retains diagnostics.
        # Do not swallow process cancellation or SystemExit (BaseException).
        pass
    raise events.EventError("timeline_unavailable")

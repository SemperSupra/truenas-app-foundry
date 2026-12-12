"""Bounded local event custody for the existing Foundry Trace receiver.

Linux owned private directory, one writer, external exact tail anchor. No
transport, authorization service, automatic repair, effect, or deployment.
The owner is responsible for a protected directory and independent cursor
custody. Filesystem/fsync guarantees are conditional on the storage stack.
"""
from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

if __package__:
    from . import foundry_operation_events as ev
    from . import foundry_operation_trace as tr
else:
    import foundry_operation_events as ev
    import foundry_operation_trace as tr

SCHEMA = "foundry-operation-journal/v1"
HARD_BYTES = 16 * 1024**2
HARD_RECORDS = 8192
MAX_RECORD_BYTES = 24 * 1024
OUTCOMES = frozenset({"ACCEPTED", "DUPLICATE", "GAP", "REFUSED"})


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def strict(raw):
    try:
        value = json.loads(raw, object_pairs_hook=tr.unique)
        ev.require(type(value) is dict and encode(value) == raw, "journal_canonical")
        return value
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise ev.EventError("journal_invalid_json") from None


def limits(max_events, max_records, max_bytes):
    ev.require(type(max_events) is int and type(max_records) is int and
               1 <= max_events <= max_records <= HARD_RECORDS and
               type(max_bytes) is int and 4096 <= max_bytes <= HARD_BYTES,
               "journal_limits")


def context_digest(contexts):
    ev.require(type(contexts) is list and 0 < len(contexts) <= 64, "context_inventory")
    return digest(encode([ev.validate_context(c) for c in contexts]))


@contextmanager
def owned_directory(path, *, sync=False):
    """Check the same directory descriptor used for file operations."""
    # Existing read/restart callers only need search access to the directory.
    access = os.O_RDONLY if sync else os.O_PATH
    try:
        directory = os.open(path.parent, access | os.O_DIRECTORY | os.O_CLOEXEC)
    except NotADirectoryError:
        raise ev.EventError("journal_directory_not_private") from None
    try:
        state = os.fstat(directory)
        ev.require(state.st_uid == os.geteuid() and not state.st_mode & 0o077,
                   "journal_directory_not_private")
        yield directory
    finally:
        os.close(directory)


def acquire(name, directory, *, create):
    flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        st = os.fstat(fd)
        ev.require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and
                   st.st_nlink == 1 and not st.st_mode & 0o077, "journal_file_not_private")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ev.EventError("journal_writer_busy") from None
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_all(fd, raw):
    view = memoryview(raw)
    while view:
        count = os.write(fd, view)
        if count <= 0:
            raise OSError("short journal write")
        view = view[count:]
    os.fsync(fd)


def read_all(fd):
    size = os.fstat(fd).st_size
    ev.require(0 < size <= HARD_BYTES, "journal_size")
    os.lseek(fd, 0, os.SEEK_SET)
    result = bytearray()
    while len(result) < size:
        chunk = os.read(fd, min(65536, size - len(result)))
        ev.require(bool(chunk), "journal_short_read")
        result.extend(chunk)
    ev.require(os.fstat(fd).st_size == size and result.endswith(b"\n"), "journal_torn_or_changed")
    return bytes(result)


def parse_record(line, number, previous):
    ev.require(0 < len(line) <= MAX_RECORD_BYTES, "journal_record_size")
    r = strict(line)
    ev.require(set(r) == {"ordinal", "previous_sha256", "event_b64", "event_sha256",
                          "disposition", "reason"}, "journal_record_shape")
    ev.require(type(r["ordinal"]) is int and r["ordinal"] == number and
               r["previous_sha256"] == previous, "journal_chain")
    ev.require(type(r["event_b64"]) is str and ev.member(r["disposition"], OUTCOMES),
               "journal_disposition")
    reason = r["reason"]
    ev.require((r["disposition"] == "REFUSED" and type(reason) is str and
                re.fullmatch(r"[a-z0-9_]{1,80}", reason) is not None) or
               (r["disposition"] != "REFUSED" and reason is None), "journal_reason")
    try:
        raw = base64.b64decode(r["event_b64"], validate=True)
    except (ValueError, binascii.Error):
        raise ev.EventError("journal_event_encoding") from None
    ev.require(base64.b64encode(raw).decode() == r["event_b64"] and
               0 < len(raw) <= tr.MAX_BYTES and digest(raw) == r["event_sha256"],
               "journal_event_bytes")
    return r, raw


def _timeline_request(current, after, through, limit):
    ev.require(type(limit) is int and 1 <= limit <= 128, "timeline_limit")
    through = current if through is None else through
    for cursor in (through, after):
        if cursor is None:
            continue
        ev.require(type(cursor) is dict and set(cursor) == set(current) and
                   cursor["journal_id"] == current["journal_id"] and
                   type(cursor["records"]) is int and
                   0 <= cursor["records"] <= current["records"] and
                   type(cursor["size_bytes"]) is int and cursor["size_bytes"] > 0 and
                   ev.hexid(cursor["tail_sha256"], 64), "timeline_cursor")
    start = 0 if after is None else after["records"]
    end = through["records"]
    ev.require(start <= end, "timeline_range")
    return start, end, through


def _timeline_scan(blob, header, current, expected, start, end, limit):
    header_end = blob.find(b"\n")
    ev.require(header_end >= 0 and blob.endswith(b"\n") and
               blob[:header_end] == encode(header), "timeline_header_changed")
    size = header_end + 1
    view = memoryview(blob)
    prev = digest(view[:size])
    prefix = {"journal_id": current["journal_id"], "records": 0,
              "tail_sha256": prev, "size_bytes": size}
    anchors = {0: dict(prefix)}
    page, next_cursor = [], None
    # Keep one record slice at a time while checking the entire anchored chain.
    ordinal = 0
    while size < len(blob):
        line_end = blob.find(b"\n", size)
        ordinal += 1
        record, raw = parse_record(blob[size:line_end], ordinal, prev)
        row, ctx = tr.decode(raw)
        ev.require(expected.get(ctx["span_id"]) == ctx, "journal_unbound_producer")
        prev = digest(view[size:line_end + 1])
        size = line_end + 1
        prefix = {"journal_id": current["journal_id"], "records": ordinal,
                  "tail_sha256": prev, "size_bytes": size}
        if ordinal in (start, end):
            anchors[ordinal] = dict(prefix)
        if start < ordinal <= end and len(page) < limit:
            fields = ("operation_id", "attempt_id", "assignment_id",
                      "incarnation_id", "trace_id", "span_id",
                      "parent_span_id", "component", "role", "phase",
                      "event", "sequence", "event_time", "elapsed_ns",
                      "outcome", "reason_code", "evidence_sha256",
                      "policy_revision", "severity")
            page.append({
                "ordinal": ordinal, "event_sha256": record["event_sha256"],
                "disposition": record["disposition"], "reason": record["reason"],
                "event": {k: row[k] for k in fields if k in row},
            })
            next_cursor = dict(prefix)
    ev.require(encode(prefix) == encode(current), "timeline_tail_changed")
    return anchors, page, next_cursor


def _timeline_finish(scan, start, end, after, through):
    anchors, page, next_cursor = scan
    ev.require(encode(anchors[end]) == encode(through) and
               (after is None or encode(anchors[start]) == encode(after)),
               "timeline_anchor_mismatch")
    next_cursor = next_cursor or anchors[start]
    return {
        "schema": "foundry-operation-timeline/v1",
        "snapshot_cursor": dict(through), "next_cursor": next_cursor,
        "has_more": next_cursor["records"] < end, "records": page,
        "observation": "HISTORICAL_CUSTODY_ONLY",
        "origin_attested": False, "effects_verified": False,
        "admission_inferred": False, "retry_authorized": False,
    }


def read_snapshot(path, contexts, expected_cursor, *, after=None, through=None, limit=64):
    """Read only the externally anchored prefix; never take the writer lock.

    A protected owning adapter supplies path, contexts and trusted anchor.
    Bytes after that exact prefix are unexamined, not implicitly committed.
    No replay, policy callback, freshness update, effect or repair.
    """
    ev.require(type(expected_cursor) is dict and set(expected_cursor) ==
               {"journal_id", "records", "tail_sha256", "size_bytes"} and
               ev.hexid(expected_cursor["journal_id"], 32) and
               ev.hexid(expected_cursor["tail_sha256"], 64) and
               type(expected_cursor["records"]) is int and
               0 <= expected_cursor["records"] <= HARD_RECORDS and
               type(expected_cursor["size_bytes"]) is int and
               0 < expected_cursor["size_bytes"] <= HARD_BYTES,
               "snapshot_cursor")
    current = dict(expected_cursor)
    start, end, through = _timeline_request(current, after, through, limit)
    inventory_digest = context_digest(contexts)
    expected = {c["span_id"]: ev.validate_context(c) for c in contexts}
    ev.require(len(expected) == len(contexts), "context_inventory")
    path = Path(path)
    with owned_directory(path) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                     dir_fd=directory)
    try:
        st = os.fstat(fd)
        ev.require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and
                   st.st_nlink == 1 and not st.st_mode & 0o077,
                   "journal_file_not_private")
        size = current["size_bytes"]
        ev.require(st.st_size >= size, "snapshot_short")
        blob = bytearray(size)
        offset = 0
        while offset < size:
            part = os.pread(fd, min(65536, size - offset), offset)
            ev.require(bool(part), "snapshot_short")
            next_offset = offset + len(part)
            blob[offset:next_offset] = part
            offset = next_offset
        ev.require(blob.endswith(b"\n"), "snapshot_torn")
        header = strict(blob[:blob.find(b"\n")])
        ev.require(set(header) == {"schema", "journal_id", "context_sha256",
                    "max_events", "max_records", "max_bytes"} and
                    header["schema"] == SCHEMA and
                    header["journal_id"] == current["journal_id"] and
                    header["context_sha256"] == inventory_digest, "journal_header")
        limits(header["max_events"], header["max_records"], header["max_bytes"])
        ev.require(size <= header["max_bytes"] and
                   current["records"] <= header["max_records"], "journal_budget")
        scan = _timeline_scan(blob, header, current, expected, start, end, limit)
        # Re-read the same bounded prefix to refuse ordinary concurrent
        # truncation/rewrite. A protected directory and trusted anchor remain
        # prerequisites; this is not a malicious-filesystem oracle.
        view = memoryview(blob)
        offset = 0
        while offset < size:
            chunk = os.pread(fd, min(65536, size - offset), offset)
            ev.require(bool(chunk) and chunk == view[offset:offset + len(chunk)],
                       "snapshot_changed")
            offset += len(chunk)
        final = os.fstat(fd)
        ev.require(final.st_size >= size and final.st_nlink == 1 and
                   final.st_uid == os.geteuid() and not final.st_mode & 0o077,
                   "snapshot_changed")
        return _timeline_finish(scan, start, end, after, through)
    finally:
        os.close(fd)


class Journal:
    """Single-writer custody adapter. Restart requires the exact trusted cursor."""

    def __init__(self, fd, header, trace, contexts):
        self._fd, self._header, self._trace = fd, header, trace
        self._expected = {c["span_id"]: ev.validate_context(c) for c in contexts}
        initial = encode(header) + b"\n"
        self._cursor = {"journal_id": header["journal_id"], "records": 0,
                        "tail_sha256": digest(initial), "size_bytes": len(initial)}
        self._last_ns = None
        self._broken = False

    @classmethod
    def create(cls, path, contexts, *, max_events=2048, max_records=4096,
               max_bytes=8 * 1024**2, policy_authorizer=None):
        limits(max_events, max_records, max_bytes)
        trace = tr.Trace(contexts, max_events=max_events, policy_authorizer=policy_authorizer)
        header = {"schema": SCHEMA, "journal_id": uuid.uuid4().hex,
                  "context_sha256": context_digest(contexts), "max_events": max_events,
                  "max_records": max_records, "max_bytes": max_bytes}
        path = Path(path)
        with owned_directory(path, sync=True) as directory:
            fd = acquire(path.name, directory, create=True)
            try:
                obj = cls(fd, header, trace, contexts)
                write_all(fd, encode(header) + b"\n")
                os.fsync(directory)
                return obj
            except BaseException:
                os.close(fd)
                # Never erase a possibly committed file on uncertainty.
                raise

    @classmethod
    def resume(cls, path, contexts, expected_cursor, *, policy_authorizer=None):
        path = Path(path)
        with owned_directory(path) as directory:
            fd = acquire(path.name, directory, create=False)
        try:
            blob = read_all(fd)
            lines = blob[:-1].split(b"\n")
            header = strict(lines[0])
            ev.require(set(header) == {"schema", "journal_id", "context_sha256",
                        "max_events", "max_records", "max_bytes"} and
                        header["schema"] == SCHEMA and ev.hexid(header["journal_id"], 32)
                        and header["context_sha256"] == context_digest(contexts), "journal_header")
            limits(header["max_events"], header["max_records"], header["max_bytes"])
            ev.require(len(blob) <= header["max_bytes"] and
                       len(lines) - 1 <= header["max_records"], "journal_budget")
            trace = tr.Trace(contexts, max_events=header["max_events"],
                             policy_authorizer=policy_authorizer)
            obj = cls(fd, header, trace, contexts)
            records = []
            previous = obj._cursor["tail_sha256"]
            for ordinal, line in enumerate(lines[1:], 1):
                r, raw = parse_record(line, ordinal, previous)
                obj._check_bound(raw)
                previous = digest(line + b"\n")
                records.append((r, raw))
            actual = {"journal_id": header["journal_id"], "records": len(records),
                      "tail_sha256": previous, "size_bytes": len(blob)}
            ev.require(type(expected_cursor) is dict and
                       encode(expected_cursor) == encode(actual), "journal_anchor_mismatch")
            # Verify custody before invoking any callback; all old receipts are
            # historical in the new receiver clock domain. No auto-repair.
            for r, raw in records:
                status, reason = obj._classify(raw, 0, "replay")
                ev.require((status, reason) == (r["disposition"], r["reason"]),
                           "journal_replay_disposition_changed")
            obj._cursor = actual
            obj._last_ns = 0 if records else None
            return obj
        except BaseException:
            os.close(fd)
            raise

    def _available(self):
        ev.require(self._fd is not None and not self._broken, "journal_reconcile_required")

    def _check_bound(self, raw):
        _, ctx = tr.decode(raw)
        ev.require(self._expected.get(ctx["span_id"]) == ctx, "journal_unbound_producer")

    def _classify(self, raw, received_ns, delivery):
        try:
            return self._trace.ingest(raw, received_ns, delivery=delivery), None
        except ev.EventError as exc:
            code = str(exc)
            ev.require(re.fullmatch(r"[a-z0-9_]{1,80}", code) is not None, "journal_reason")
            return "REFUSED", code

    def ingest(self, raw, received_ns, *, delivery):
        """Return disposition only after fsync; no raw invalid/unbound capture."""
        self._available()
        ev.require(type(received_ns) is int and received_ns >= 0 and
                   (self._last_ns is None or received_ns >= self._last_ns), "receiver_clock")
        ev.require(ev.member(delivery, {"live", "replay"}), "delivery_mode")
        self._check_bound(raw)
        ordinal = self._cursor["records"] + 1
        record = {"ordinal": ordinal, "previous_sha256": self._cursor["tail_sha256"],
                  "event_b64": base64.b64encode(raw).decode(), "event_sha256": digest(raw),
                  "disposition": "REFUSED", "reason": "x" * 80}
        upper = len(encode(record)) + 1
        if (ordinal > self._header["max_records"] or upper > MAX_RECORD_BYTES or
                self._cursor["size_bytes"] + upper > self._header["max_bytes"]):
            self._broken = True
            raise ev.EventError("journal_budget_exhausted")
        try:
            status, reason = self._classify(raw, received_ns, delivery)
            record.update(disposition=status, reason=reason)
            line = encode(record) + b"\n"
            write_all(self._fd, line)
        except BaseException:
            self._broken = True
            raise ev.EventError("journal_reconcile_required") from None
        self._cursor.update(records=ordinal, tail_sha256=digest(line),
                            size_bytes=self._cursor["size_bytes"] + len(line))
        self._last_ns = received_ns
        return {"disposition": status, "reason": reason, "cursor": self.cursor()}

    def cursor(self):
        self._available()
        return dict(self._cursor)

    def project(self, now_ns):
        self._available()
        return self._trace.project(now_ns)

    def timeline(self, *, after=None, through=None, limit=64):
        """Read a bounded historical page from an exact retained prefix."""
        self._available()
        current = self.cursor()
        start, end, through = _timeline_request(current, after, through, limit)
        try:
            scan = _timeline_scan(read_all(self._fd), self._header, current,
                                  self._expected, start, end, limit)
        except (OSError, ev.EventError):
            self._broken = True
            raise ev.EventError("journal_reconcile_required") from None
        # A bad caller cursor is a request refusal, not failed writer custody.
        return _timeline_finish(scan, start, end, after, through)

    def close(self):
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)

    def __enter__(self):
        self._available()
        return self

    def __exit__(self, *_):
        self.close()

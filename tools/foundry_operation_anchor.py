"""Bind existing local journal custody to an independently owned CAS adapter.

The supplied read/publish callbacks are the *existing* authority boundary.
This module is not a trusted storage implementation, authorization service,
or native execution controller. No auto-retry, repair, adoption or rotation.
"""
from __future__ import annotations

import json

if __package__:
    from . import foundry_operation_events as ev
    from . import foundry_operation_journal as jo
else:
    import foundry_operation_events as ev
    import foundry_operation_journal as jo


SCHEMA = "foundry-operation-anchor/v1"
MAX_BATCH_ARRIVALS = 16
CURSOR_FIELDS = {"journal_id", "records", "tail_sha256", "size_bytes"}


def copy(value):
    return json.loads(jo.encode(value))


def valid_cursor(cursor):
    return (type(cursor) is dict and set(cursor) == CURSOR_FIELDS
            and ev.hexid(cursor["journal_id"], 32)
            and type(cursor["records"]) is int and 0 <= cursor["records"] <= jo.HARD_RECORDS
            and ev.hexid(cursor["tail_sha256"], 64)
            and type(cursor["size_bytes"]) is int and 0 < cursor["size_bytes"] <= jo.HARD_BYTES)


def scope_for(contexts):
    # The opaque context digest binds this exact finite producer inventory.
    return jo.context_digest(contexts)


def validate(snapshot, scope):
    ev.require(type(snapshot) is dict and snapshot.get("schema") == SCHEMA
               and snapshot.get("scope_sha256") == scope, "anchor_scope")
    if snapshot.get("state") == "absent":
        ev.require(set(snapshot) == {"schema", "scope_sha256", "state"}, "anchor_absent_shape")
    else:
        ev.require(snapshot.get("state") == "present" and
                   set(snapshot) == {"schema", "scope_sha256", "state", "cursor"}
                   and valid_cursor(snapshot["cursor"]), "anchor_present_shape")
    return copy(snapshot)


def absent(scope):
    return {"schema": SCHEMA, "scope_sha256": scope, "state": "absent"}


def present(scope, cursor):
    ev.require(valid_cursor(cursor), "anchor_cursor")
    return {**absent(scope), "state": "present", "cursor": copy(cursor)}


def successor(old, new, *, arrivals):
    ev.require(old["scope_sha256"] == new["scope_sha256"] and
               new["state"] == "present", "anchor_successor_scope")
    if old["state"] == "absent":
        ev.require(arrivals == 0 and new["cursor"]["records"] == 0, "anchor_initial_cursor")
    else:
        a, b = old["cursor"], new["cursor"]
        ev.require(1 <= arrivals <= MAX_BATCH_ARRIVALS and
                   a["journal_id"] == b["journal_id"] and
                   b["records"] == a["records"] + arrivals and
                   b["size_bytes"] > a["size_bytes"] and
                   b["tail_sha256"] != a["tail_sha256"], "anchor_successor_cursor")


class AnchoredJournal:
    """Serial owner adapter; each committed result includes a verified anchor.

    External read must distinguish an authenticated absence from unavailable.
    External publish must atomically compare the complete expected snapshot,
    commit the desired snapshot and return its exact acknowledgement. The
    subsequent independent readback is still required. Callback truth and
    storage durability are supplied by the owning deployment, not this class.
    """

    def __init__(self, journal, scope, snapshot, read, publish):
        self._journal, self._scope, self._snapshot = journal, scope, copy(snapshot)
        self._read, self._publish = read, publish
        self._held = False

    @staticmethod
    def _read_exact(read, scope):
        try:
            return validate(read(scope), scope)
        except Exception:
            raise ev.EventError("anchor_read_unavailable") from None

    @classmethod
    def create(cls, path, contexts, *, read, publish, **options):
        scope = scope_for(contexts)
        expected = cls._read_exact(read, scope)
        ev.require(expected == absent(scope), "anchor_already_exists")
        journal = jo.Journal.create(path, contexts, **options)
        obj = cls(journal, scope, expected, read, publish)
        try:
            obj._advance(present(scope, journal.cursor()), arrivals=0)
            return obj
        except BaseException:
            obj.close()
            # Do not erase a local file or repeat a possibly committed CAS.
            raise

    @classmethod
    def resume(cls, path, contexts, *, read, publish, **options):
        scope = scope_for(contexts)
        expected = cls._read_exact(read, scope)
        ev.require(expected["state"] == "present", "anchor_missing")
        journal = jo.Journal.resume(path, contexts, expected["cursor"], **options)
        obj = cls(journal, scope, expected, read, publish)
        try:
            obj._check()
            return obj
        except BaseException:
            obj.close()
            raise

    def _check(self):
        ev.require(not self._held, "anchor_reconcile_required")
        try:
            ev.require(self._read_exact(self._read, self._scope) == self._snapshot,
                       "anchor_changed")
            if self._snapshot["state"] == "present":
                ev.require(self._journal.cursor() == self._snapshot["cursor"],
                           "anchor_local_mismatch")
        except Exception:
            self._held = True
            raise ev.EventError("anchor_reconcile_required") from None

    def _advance(self, desired, *, arrivals):
        try:
            successor(self._snapshot, desired, arrivals=arrivals)
            expected_digest = jo.digest(jo.encode(self._snapshot))
            desired_digest = jo.digest(jo.encode(desired))
            wanted = {"status": "committed", "expected_sha256": expected_digest,
                      "committed_sha256": desired_digest}
            # Callback arguments are isolated from internal state; no implicit
            # retry even if it reports failure after applying the write.
            result = self._publish(copy(self._snapshot), copy(desired))
            ev.require(type(result) is dict and result == wanted, "anchor_commit_ack")
            ev.require(self._read_exact(self._read, self._scope) == desired,
                       "anchor_readback_mismatch")
            ev.require(self._journal.cursor() == desired["cursor"], "anchor_local_mismatch")
        except Exception:
            self._held = True
            raise ev.EventError("anchor_reconcile_required") from None
        self._snapshot = copy(desired)

    def ingest(self, raw, received_ns, *, delivery):
        committed = self.ingest_batch(((raw, received_ns, delivery),))
        return {**committed.pop("arrivals")[0], **committed}

    def ingest_batch(self, arrivals):
        """Append a bounded ordered batch and commit its exact final cursor.

        Each tuple is (event bytes, receipt clock, delivery mode). The local
        journal fsyncs each arrival. Only the complete batch is returned after
        one owner CAS and exact independent readback. A partially appended or
        ambiguously published batch requires reconciliation before reuse.
        """
        ev.require(type(arrivals) in (tuple, list) and
                   1 <= len(arrivals) <= MAX_BATCH_ARRIVALS, "anchor_batch_size")
        batch = tuple(arrivals)
        ev.require(all(type(entry) is tuple and len(entry) == 3 for entry in batch),
                   "anchor_batch_entry")
        self._check()
        try:
            results = [self._journal.ingest(raw, received_ns, delivery=delivery)
                       for raw, received_ns, delivery in batch]
            desired = present(self._scope, results[-1]["cursor"])
            self._advance(desired, arrivals=len(results))
        except Exception:
            self._held = True
            raise ev.EventError("anchor_reconcile_required") from None
        return {"arrivals": results, "anchor": copy(self._snapshot),
                "anchor_sha256": jo.digest(jo.encode(self._snapshot))}

    def cursor(self):
        self._check()
        return copy(self._snapshot["cursor"])

    def project(self, now_ns):
        self._check()
        result = self._journal.project(now_ns)
        self._check()
        return result

    def timeline(self, **options):
        self._check()
        result = self._journal.timeline(**options)
        self._check()
        return result

    def close(self):
        self._held = True
        self._journal.close()

    def __enter__(self):
        self._check()
        return self

    def __exit__(self, *_):
        self.close()


def read_timeline(path, contexts, *, read, after=None, through=None, limit=64):
    """Historical inspection via the existing independently protected read.

    No publish capability, writer lock or policy replay is needed. The
    returned page covers only the exact owner-committed prefix selected at
    the beginning of the call; it is not a current operational assertion.
    """
    scope = scope_for(contexts)
    snapshot = AnchoredJournal._read_exact(read, scope)
    ev.require(snapshot["state"] == "present", "anchor_missing")
    result = jo.read_snapshot(path, contexts, snapshot["cursor"],
                              after=after, through=through, limit=limit)
    return {**result, "read_anchor_sha256": jo.digest(jo.encode(snapshot))}

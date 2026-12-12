# Independent cursor commit (candidate)

This is a serialized adapter around the existing Foundry operation journal,
not a new database or execution authority. The caller supplies its existing
independently protected owner read/CAS callbacks. The scope is the SHA-256
of the exact context inventory; do not silently substitute another inventory.

A read must return an explicit scoped absent or present snapshot. Unavailable
is not absence. Publish atomically compares the complete expected snapshot and
commits the exact next cursor, returning the previous and committed snapshot
digests. An exact independent readback is required after the acknowledgement.
Initial create requires authoritative absence and the zero-record cursor.
Each arrival occupies a distinct record, including duplicate delivery.
Read-only projections verify the current anchor before and after use. Local
fsync precedes external publication.

The serialized writer can use `ingest_batch` for one to 16 ordered arrival
tuples. It retains and fsyncs each arrival using the ordinary journal rules.
One owner CAS compares the previous complete snapshot and commits the exact
final cursor. Per-arrival dispositions are returned only after independent
readback confirms that cursor. Historical readers see the previous committed
prefix during local append. Once the owner commits the new anchor, readers
can verify the entire batch even if the writer loses its acknowledgement.
A writer interrupted before commit leaves an uncommitted suffix. It stays
outside historical reads and requires owner reconciliation on restart. The
existing single-arrival API keeps its result shape and commit behavior.

If publication fails or the result is ambiguous, the wrapper is held. Never
retry the same write automatically, roll back the file, or adopt the newest
local tail. Restart by reading the independent current anchor and verifying
the complete journal. A lost acknowledgement after actual commit may then
recover without any additional publication. A locally advanced journal with
an old external anchor remains a reconciliation case. All recovery is
historical replay, not a new live observation.

The contract requires existing authenticated read/CAS, independent cursor
custody, protected storage, bounded callbacks and caller serialization. It
does not authenticate its own callbacks or guarantee physical storage
durability; no production CAS backend, automatic retention/rotation,
native storage or deployment is included. The test adapter is an owned
local-file fixture in a separate directory.

## Independent historical readers

Use `read_timeline(path, contexts, read=authorized_existing_anchor_reader, after=cursor, through=snapshot, limit=64)` in an authorized host-side adapter. The reader needs no publication callback, writer lock or policy replay, and checks only the committed prefix of the independently supplied anchor. Keep path/context selection and authorization with the owner, not untrusted remote callers. A later uncommitted suffix is deliberately unexamined, not certified absent. A historical page does not renew liveness or establish origin, effect, admission or retry authority. A fixed through-cursor remains a stable historical view across later append. Production storage, authenticated read path and deployed access controls remain separate qualification gates.

## Tool Belt invocation

An existing authenticated Tool Belt host may expose `read_operation_timeline`
using `INPUT_SCHEMA`. For each invocation its owner callback uses the verified
principal and active binding to authorize and resolve the journal path, exact
contexts and independent anchor reader. Recheck the grant on every call,
including paginated continuation. Use the same handler for CLI, API, MCP and UI
adapters. Remote arguments are limited to cursors and a page size. To continue,
pass the returned `next_cursor` as `after` and the same `snapshot_cursor` as
`through`. The handler returns the canonical historical page. Treat
`timeline_unavailable` as a read refusal and keep detailed diagnostics with
the owner. The source fixture verifies identical pages for two modeled clients.
Gateway registration, authenticated delivery and live client access require
separate evidence.

The handler freezes validated pagination primitives before calling the owner
adapter. The owner returns an exact three-item tuple (path, contexts, callable
anchor reader), or denies. Unexpected owner/reader exceptions return only
`timeline_unavailable`; the protected host adapter is responsible for detailed
diagnostics. Process cancellation is not translated into an ordinary refusal.
These checks do not replace invoke-time authentication, storage integrity or
actual authorization.

# Independent cursor commit (candidate)

This is a serialized adapter around the existing Foundry operation journal,
not a new database or execution authority. The caller supplies its existing
independently protected owner read/CAS callbacks. The scope is the SHA-256
of the exact context inventory; do not silently substitute another inventory.

A read must return an explicit scoped absent or present snapshot. Unavailable
is not absence. Publish atomically compares the complete expected snapshot and
commits the exact next cursor, returning the previous and committed snapshot
digests. An exact independent readback is required after the acknowledgement.
A cursor advances only one arrival at a time; duplicate delivery is still a
distinct retained arrival. Initial create requires authoritative absence and
the zero-record cursor. Read-only projections verify current anchor before and
after use; local fsync precedes external publication.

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

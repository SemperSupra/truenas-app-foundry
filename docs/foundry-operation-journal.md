# Bounded local operation journal (candidate)

The existing trace receiver remains the only event-state reducer. This adapter
adds a Linux local append-only evidence file in an explicitly caller-owned 0700
directory. One writer, 0600 regular file, exclusive lock, no symlink or hardlink
adoption, fixed byte and record budget. The caller must serialize calls and own
the directory against concurrent replacement. No central telemetry service,
arbitrary command, scheduler or native lifecycle authority.

Every structurally valid context-bound arrival is recorded as exact bytes,
including accepted, duplicate, gap and semantic refusal dispositions. Malformed
or unbound input is refused before custody. Each canonical record binds its
predecessor SHA-256; fsync precedes return of the new cursor. Keep that cursor in
an independently trusted owning DLE/evidence record, not solely beside the
journal. Recovery requires the exact expected tail; a valid hash chain without
a trusted external anchor cannot attest absence of rollback or rewriting.
A crash after write but before cursor publication, torn tail, differing replay
disposition or budget exhaustion requires reconciliation, never automatic retry,
repair, deletion or rotation. The journal adapter must not be used concurrently
by multiple threads without an external serialization boundary.

Resume verifies the complete bounded file and exact anchor before reducing all
events as historical replay. It requires the same historical policy-decision
evidence; do not reauthorize effects. Replay does not restore receiver-monotonic
ages, and duplicate or replayed pulses do not establish current worker health.
Source identity and delivery authentication remain external. Local fsync is not
proof of physical power-loss durability on all storage stacks.

Initial candidate tests use owned temporary files and subprocesses, not native
TrueNAS storage, NFS, shared writer failover or production. Rotation, retention,
external anchor publication, authenticated delivery, and deployed storage
qualification remain separate gates.

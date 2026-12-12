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

## Historical timeline

The owning serialized adapter may call `journal.timeline(after=cursor, through=snapshot, limit=64)`. The first page may omit both cursors. The returned snapshot cursor freezes an exact prefix for later pages even if the owning writer appends more records. Use the returned next cursor to continue. Omit through to read a later exact snapshot. Limit 1–128. Cursor mismatch refuses the request without changing the underlying writer. File/anchor mismatch puts the journal into reconciliation-required state.

Each record is an arrival ordinal plus original event sequence, disposition, reason and a minimized typed event projection. Duplicate deliveries remain distinct arrivals. Pages do not expose raw event bytes or grant digests; source identity and policy decision material remain in protected custody. These historical pages do not renew liveness or infer effect, admission or retry. This is a local read-only building block for human, automation and agent views, not a deployed watch service or permission to expose the journal.

For independently committed historical pages while the writer holds its lock,
use the existing [anchor adapter's read-only timeline](foundry-operation-anchor.md#independent-historical-readers).
It requires an authorized host-side path/context and independent cursor
read, not a remote arbitrary path selector. It does not expose uncommitted
suffixes or renew live freshness.

Journal creation, restart and historical inspection open the file relative
to the checked owner-only directory descriptor. Creation syncs that same
directory. A pathname replacement during the call cannot redirect the file
open or directory sync. The owner resolves the path again for later calls.

The historical reader uses one byte buffer for the full anchored prefix and
validates each record in sequence. It rereads and compares that same bounded
prefix before returning a page. Older cursors still verify against the full
current committed chain, including records beyond the requested page.

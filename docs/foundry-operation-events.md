# Foundry lifecycle event producer (candidate v1)

This source-only adapter extends the existing lifecycle contract; it does not
replace desired-state planning, admission, native job handling, evidence custody
or reconciliation. No central telemetry service is required.

A caller maps its durable logical operation, assignment and attempt into opaque
lowercase hex IDs; preserve operation and trace across handoffs; use a new
attempt for each execution attempt and a new incarnation/span per producer
restart. The parent span links the handoff. Source and target digests are
caller-supplied bindings, not independent source or host attestation. Sequence
and monotonic elapsed time are per producer incarnation/clock domain. UTC
timestamps are diagnostic, not cross-clock proof. Receivers calculate freshness
from local receive time and must detect missing, duplicate and reordered
sequences. No new effects or retries may be inferred from telemetry.

Event producer configuration defaults (initial proving values, not universal SLAs):

| Setting | Default | Scope |
|---|---:|---|
| log_level | info | debug/info filtering; warnings/errors always emitted |
| log_interval_s | 1 | optional low-severity logs |
| event_detail | normal | minimal disables optional samples; detailed includes elapsed time |
| event_interval_s | 1 | optional diagnostic samples |
| heartbeat_interval_s | 5 | minimum between explicit same-producer pulses |
| heartbeat_detail | minimal | detailed includes age of last explicit progress |
| stale_after_s | 15 | receiver-local silence becomes SUSPECT, never terminal failure |

Mandatory lifecycle transitions, progress/evidence, refusals and terminal events
are not sampled. Suppression counters accompany the next emitted event.
The emitter is single-writer per incarnation, thread-serialized, and becomes
unavailable after ambiguous sink failure; reconcile rather than retry.
It accepts typed diagnostic reason codes only, not raw payloads or secrets.
A worker must call heartbeat at genuine cooperative safe points. An observer
pulse is labeled separately; no timer or UI may claim worker liveness. A short
synchronous planner emits lifecycle events, not fake periodic worker pulses.
A long blocking worker needs a separately qualified external observer and
bounded native callback or worker instrumentation.

CLI adapter: supply --event-context with a JSON document containing exactly
"context" (see IDENTITIES and producer fields in the module) and "policy".
Events go to stderr as JSONL; existing stdout result remains unchanged.
The caller owns durable capture/rotation, authenticated access and any replay.
For existing callers telemetry is opt-in until their admission/dispatch adapters
are migrated. Do not treat this compatibility bridge as full-system acceptance.

## Revision-bound in-flight policy changes

The host adapter may configure an explicit existing-authority callback when
constructing `Emitter` and `Trace`. The default refuses policy changes. Use
`Emitter.update_policy(phase, full_policy, expected_revision=revision, grant_sha256=receipt_digest)`.
Both producer and receiver require the exact old and new complete policy,
successor revision, context and external verification of the receipt. The
digest is not authority. Changes and refusals are mandatory audit records.
Ambiguous sink results hold rather than retry. Accepted changes reset
receiver heartbeat freshness; a longer threshold cannot revive an earlier
pulse. Historical replay requires the matching historical decision evidence.
The short lifecycle CLI still uses startup configuration; no deployed
management API or remote RBAC is implied.

## Receiver and custody

Use the existing `Trace` for bounded sequence, replay and correlation checks.
Use the [journal](foundry-operation-journal.md) and
[anchor adapter](foundry-operation-anchor.md) for retained evidence and
independently committed historical views. External source/receipt
authentication remains with the owning adapter; see
[execution binding](foundry-operation-binding.md). No telemetry grants
admission, effect or retry authority.

# BCE disposable native qualification consumer

Source-safe qualification adapters, not a registered provider or production
controller. Use the existing Foundry generic lifecycle, native executor, and
shared evidence/telemetry owners. This directory is the candidate source
surface; authoritative admission and acceptance are outside this public repo.

## Discover and compose

| Module | Interface / responsibility | Boundary |
| --- | --- | --- |
| bce_native_control_input.py | read_control_zip, seed_compose | exact frozen synthetic input; prepare only |
| bce_native_transport_binding.py | plan, observe_before, observe_after | fixed registry/pull readback; never submits |
| bce_native_http_readback.py | PhaseReadback.call/fetch_download/wait_job/get | scoped read-only observer, one-use graph download |
| bce_native_provider_readback.py | collect_native_phase | native-shaped app, storage and graph observations |
| bce_native_method_binding.py | binding, run_split_api_fixture (legacy run_api_fixture) | fixed lifecycle intent; separate **fixture-only** effect and terminal-observation callbacks |
| bce_native_runtime_evidence.py | correlate, project_views | separate runtime witness; missing remains UNKNOWN |
| bce_native_kernel_evidence.py | correlate, project_views | add independently bound guest/kernel plane; no admission |

The TLS graph download adapter requires a caller-owned verified SSLContext
and independently supplied lowercase SHA-256 of the expected peer leaf
certificate DER. It validates certificate chain/name and exact peer pin before
sending the graph token. A mutable weakened trust context or mismatch refuses
the occurrence, no retry. A pin obtained from the untrusted endpoint alone
does not authenticate a guest. TLS trust acquisition, authorized forward
origin, RPC cancellation and whole-capsule deadline belong to the existing
outer execution boundary. Plain HTTP is only a disposable synthetic-fixture
path; this module does not select or admit native transport. Do not retain
tokens, raw credentials, private graph data, or TLS fixture keys in receipts.

The ordered fixture can compose the existing `PhaseReadback.call`,
`fetch_download`, `wait_job` and `get` with separate
`submit_lifecycle(method, params)` and `observe_lifecycle_job(job_id)`
callbacks using `run_split_api_fixture`. Graph download job observations
remain on the scoped observer; lifecycle submissions and observations do
not traverse its readback allowlist. The legacy fixture entrypoint retains
the original combined callback behavior for compatibility. Both require
the fixture-only scope, and neither can register or authorize native
execution. The eventual existing outer native executor must independently
bind, authorize and fence each effect, handle ambiguity without resubmission,
and observe the actual lifecycle job. Callback separation alone does not
prove independent authority or durable recovery.

## Run bounded source qualification

From the repository root, use the existing
[qualification workflow](../../../.github/workflows/r085-bce-runtime-evidence.yml)
for the full exact-predecessor comparisons and ordinary/optimized suites.
A local partial unittest discovery can omit predecessor comparisons unless the
workflow's pinned source files and environment are supplied; skipped tests
are not qualified. This workflow uses ordinary public Linux runners and
temporary loopback-only certificate fixtures; no TrueNAS guest is started.

The current candidate does not grant effects, claim native registration or
native F2–F6, prove actual guest identity, or infer native resource admission
from measured hosted limits. The outer authority must provide one-use execution
grant and exact attempt, guest, boot, pool, source and clock binding; actual
guest-local transport, independent runtime/ownership, resource measurements
and complete retirement evidence. Hosted or synthetic evidence cannot be
promoted to native by changing a classification string. Retain the immutable
application artifact separately from this qualification source revision.

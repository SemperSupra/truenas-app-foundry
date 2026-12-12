# Explicit execution binding (candidate)

The existing execution owner supplies a bounded canonical binding receipt and
its independently retained SHA-256 through its authenticated read path. The
caller must verify that receipt with its existing authority verifier. Digest
equality, callback invocation and correlated logs are not authorization.

The receipt preserves full opaque work, delegation, assignment, request and
grant references. Claim commit and optional lease evidence are separate.
Admission, dispatch acknowledgement and independently matched native identity
are distinct stages. This initial native profile accepts one first-attempt
GitHub Actions run reference, canonical decimal run ID, workflow source and
native readback digest. Other profiles and later native attempts need their
own qualified mappings. No synthetic lease is created if absent.

Each receipt carries the exact Foundry producer-context inventory for one
logical operation/attempt/assignment/trace. A producer source revision and
target fingerprint are checked as part of that context. Native opaque hashes
are never truncated or assumed equal to Foundry's 32-hex identities. A native
run or its acknowledgement does not mint a worker heartbeat.

The pure read-only join checks the raw Foundry event and a separately observed
minimized native reference projection. Missing, mismatched or unavailable
references remain UNKNOWN. The result is deliberately low information:
correlation status, exact input digests and scoped Foundry identities.
It does not expose the shared opaque native refs or grant material, attest
event origin, infer admission/effects/worker freshness, authorize retry or
produce new events. The adapter does not replace existing producer, receiver,
admission or native evidence gates. It is not a new identity registry.

Tests use only synthetic values and verifier doubles; real private authority
receipt/transport integration, access scope, authenticated source origin and
native runtime qualification are outstanding.

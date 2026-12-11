# Public causal-witness qualification

This is an independently authored **public, synthetic** Go 1.25 test model.
It does not include, call, or translate private identity-broker source,
real provider APIs, actual observer credentials, NAS accounts, or deployment
configuration. Its signing key is deterministic, public and useful only as
a fictional fixture; it is **not** an attestation key.

## Question under test

A management receipt, provider-object locator or successful HTTP response
does not by itself establish the terminal effect of an external provider.
An independently attested observation must be bound to the exact owner,
actor, resource, grant, intent, nonce, authorization epoch and resource
incarnation, and it must be fresh. A terminal *no-effect* verdict requires
an additional independent no-late-effects barrier rather than simply a
failed invocation.

`witness.go` defines a synthetic observation envelope and narrow verifier.
It checks an Ed25519 test signature, binding, freshness/expiry and
well-formed terminal outcome. It does **not** query a provider, manage
real secrets, prove the truth of a signer's observations or replace a
production authorization system. The model's `NoLateEffects` field
is fictional evidence supplied by its test fixture, not an actual fence.

## Public execution

The companion public `qualify-public-auth-effect-25107.yml` workflow
runs `go vet ./...` and `go test -race -v -count=1 ./...` on
standard GitHub-hosted Ubuntu amd64 with Go 1.25. It runs concurrently
with distinct public synthetic and stock-platform workcells, and it
never fetches private repositories or credentials.

The explicit negative matrix covers tampering, signed evidence about a
different principal/resource/incarnation, stale expiry, untrusted key,
unknown outcome, lack of independent no-late-effect proof and concurrent
read-only verification. A 32-cell factorial (issuer, epoch, incarnation,
freshness, terminality) admits exactly one complete synthetic evidence shape.

**Acceptance:** passing this suite qualifies its public model only.
Actual private identity/credential issuer revocation, provider terminality,
no-late-effect witnessing, use-without-reveal, real TrueNAS identity and
Foundry deployment remain separate private acceptance gates. Do not
derive production readiness, a runtime endpoint or real cryptographic
trust from this public model.

## Repeated-run control

The separate Go-witness job runs on public source changes and the
workflow's explicit path filter, without starting a TrueNAS guest.
A native guest is gated by a deliberately authored `[native-t2]`
commit marker; no default successful Go/provider/evidence outcome may
implicitly schedule native HIL. The test/fixture signing key is public
and cannot serve as a real provider attestation root.

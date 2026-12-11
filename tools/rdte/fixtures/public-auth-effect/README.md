# Public authorization/effect RDT&E (original clean-room fixture)

This directory contains original, generic, **public-synthetic-only** fixtures for
qualification techniques shared by identity, storage and application projects.

It contains **no** private source code, host configuration, real account records,
production credentials, private image references, or proprietary adapters.
Its test inputs are entirely fictional. The Go implementation is an independent
toy ledger, **not** any identity broker's implementation, and it must not be used
to issue authorization or control resources.

## Independent batches

The public GitHub Actions workflow runs:

1. Go 1.25 `go test -race -count=1` and `go vet` of the fictional
   authorize/admit/commit/revoke/idempotency and incarnation model.
2. Python stdlib negative tests of evidence-shape acceptance. Even all
   positive boolean fields are explicitly classified as **not independently
   authenticated**. No field or fixture can approve a release.
3. Separately, the already public, verified TrueNAS SCALE 25.10.7 KVM
   vendor fixture's **T2 installer/middleware** rung. This proves only
   the public platform boundary, not a private product, broker binary,
   deployment, catalog, or credential provider.

The stock TrueNAS 25.10.7 guest is **explicit opt-in only**: the exact
head commit message must contain `[native-t2]`. Ordinary source, test,
README and workflow changes never authorize an additional guest run.
The source workflow also restricts push triggers to test and workflow
files, reducing redundant runs. The GHA workflow itself is public and
uses no private hosted runner minutes.

The first live public T2 execution passed all four asserted native platform
oracles and verified owned state removal, but its artifact upload path
was incorrectly set to `/tmp` instead of `runner.temp`. This was a
reporting defect, **not** evidence of product acceptance. A later source
change corrected artifact paths. Several intermediate code commits
queued duplicate T2 jobs before the explicit opt-in gate was added;
the existing concurrency group canceled most pending jobs, but
one extra vendor guest run started. Future duplicates are prevented
by explicit opt-in and a checked regression test.

The heavyweight guest uses the existing Foundry exclusive
`foundry-native-truenas-heavyweight` concurrency group. Each job has a
separate terminal status and nonsecret run artifact. The tests run directly
from `push` on a bounded public RDT&E branch; **Agent Dispatch is not
involved**. On the pull request, the public security workflow also runs.

## Acceptance boundaries

A successful public job never changes the historical status of any prior
private appliance run. A TrueNAS T2 PASS is not a private identity broker
authenticator PASS. A synthetic effect witness cannot verify any actual
provider effect. No credentials, real accounts, private source, publication,
real site host or release actions are authorized.

Do not copy private source into this public tree, and do not point any public
workflow at a private checkout. Use independent private qualification and
owner review for the actual product and security acceptance.

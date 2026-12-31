# `sf-canary-app`

Synthetic, stateless, zero-secret diagnostic canary for verifying the TrueNAS
App Foundry lifecycle end-to-end:

1. **Sanitization gate (Go):**
   `go run ./tools/foundry-sanitize -candidate sf-canary-app -candidates-root candidates`
2. **Secret gate (`gitleaks`):**
   `gitleaks dir --redact --no-banner --exit-code 2 --config .gitleaks.toml candidates/sf-canary-app`
3. **Promotion gate (`pandora-runner-foundry-01`):**
   `workflow_dispatch` on `promote-to-public.yml` with `candidate=sf-canary-app`
4. **Live observation (pure Go):**
   `foundryctl observe -target app -context truenas`

Runs non-root (`65532:65532`), `read_only: true`, capped at `0.5` CPU / `128 MiB`,
with full `org.sempersupra.foundry.*` labels.

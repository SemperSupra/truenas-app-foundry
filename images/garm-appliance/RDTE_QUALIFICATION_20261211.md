# Independent GARM appliance build qualification

This document is an isolated, public-safe trigger for the existing `.github/workflows/build-garm-appliance.yml` workflow on December 11, 2026. It is not a request to publish, update, retag or deploy any image.

The existing workflow's pull-request `validate` job uses only the source and image digests locked in `.foundry/garm-appliance/mvp-v1.json`. It builds the controller, CLI and TrueNAS provider in a multi-stage Docker image, using public upstream Git checkouts at exact pinned commits. Its validator checks the assembled runtime inventory, upstream stock providers, configured TrueNAS provider executable, source labels and source/image-preservation properties.

**Public execution scope:** standard GitHub-hosted Ubuntu runner, with `contents:read` only. The workflow's separate `publish` job is guarded by `github.event_name == 'push'` and `github.ref == 'refs/heads/main'`, so it must **not** run on this pull request. Do not change main, the lockfile, release tags, credentials, the Dockerfile or build arguments to make the experiment pass. Do not run `docker push` or create any new privileged CI workflow.

The `Dockerfile` builds via exact remote Git SHAs and copies only its compiled artifacts from the builder into the runtime. This Markdown file is not selected by any `COPY` instruction. It can therefore trigger the existing release-build qualification while leaving the assembled application inputs unmodified.

**Evidence boundary:** a completed public PR build and source-label validation qualifies a specific public source/assembly candidate; it is not exact-bit binary reproducibility, a cryptographic OCI release signature, private promotion, the currently installed TrueNAS digest, native Scale Set assignment, certificate parity, host cleanup or capacity-two authorization. Retain the native CI run and job identities, summarize any failure, and keep physical release decisions with the existing Foundry/GARM authorities.

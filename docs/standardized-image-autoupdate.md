# Standardized Public App Image Build & Release Flow

To conserve private GitHub Actions minutes on the free tier, **all CI image
builds for deployed TrueNAS Apps live in this public repository**, not in
`truenas-app-foundry-private`.

## Promotion Model
1. **RDT&E (`truenas-app-foundry-private`):** Iterate locally; build test
   images locally (never rely on private Actions minutes for routine builds).
2. **Sanitize & Promote:** When ready for release, sanitize the app chart/source
   (no secrets, hostnames, private fixtures, or internal paths) and promote it
   to `SemperSupra/truenas-app-foundry` (public).
3. **Public GHCR Build:** This repository runs
   `.github/workflows/build-and-publish-app-image.yml` to build with Buildx,
   attach SBOM/provenance, push to `ghcr.io/<owner>/<app_name>`, and emit an
   immutable `@sha256:...` digest.
4. **Deployed Tracking / Autoupdate:** Deployed TrueNAS containers track the
   **public GHCR release digest**. `renovate.json` opens digest-pinned bump PRs
   across `ix_values.yaml` and `compose*.yaml` / `docker-compose*.yml`
   (`automerge: false` so stateful apps aren't restarted blindly).

## Example Caller Workflow
```yaml
name: Publish App Image
on:
  push:
    tags: ["v*"]

jobs:
  publish:
    uses: SemperSupra/truenas-app-foundry/.github/workflows/build-and-publish-app-image.yml@main
    with:
      app_name: bitmagnet-concept-explorer
      context: .
      dockerfile: Dockerfile
      platforms: linux/amd64
      tag: ${{ github.ref_name }}
```

## Safe Re-Lower Checklist
1. Run the app's preflight lowering hook (e.g., `deploy/truenas/lower-check.py`).
2. Confirm explicit CPU/memory limits remain set in `questions.yaml` /
   `compose.truenas.yaml`.
3. Re-lower through TrueNAS App Foundry / `midclt`.

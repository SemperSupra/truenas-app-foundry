# GARM controller App public RDT&E — December 11, 2026

This document requests the existing **public GitHub-hosted controller-App qualification** on a narrow, source-isolated PR. It is not a new packaging, deployment, release or authority grant.

The existing [candidate declaration](../candidate.json) pins a public digest reference to the GARM appliance and pins the public TrueNAS Apps materializer source. The upstream controller App test validates: exact rendered two-service Compose; ixVolume-only persistence (no arbitrary host paths or Docker socket); least-privilege cap-drop/no-new-privileges settings; a seed helper that creates configuration once and refuses an existing empty file while preserving non-empty state; source-rendered certificate configuration; and live container HTTPS loopback readiness using only qualification fixture credentials.

The public workflow [qualify-garm-controller-app.yml](../../../.github/workflows/qualify-garm-controller-app.yml) is already present, and a PR changing a file under `candidates/garm-controller-app/` triggers it. It runs on GitHub-hosted `ubuntu-24.04` with `contents:read` and `packages:read` and invokes the current, public-only candidate pinned by `candidate.json`. This document does not modify that candidate's source, image digest, provisioning settings or TLS secrets.

**Claims:** A green result establishes source-render and actual hosted Docker smoke for the exact public artifact, plus the test fixture's seed and loopback TLS behavior. It does **not** establish external certificate trust, a live TrueNAS middleware/App, GitHub Scale Set assignment, independent GARM registration, physical host runner retirement, or promotion of a newer source to an already accepted appliance. A failed runtime smoke is a release-blocking source/package finding for this candidate—not evidence the existing physical appliance is broken.

Keep this PR and its evidence independent of the upstream stock provider-bundle gate, of the private R0 collector/owner workset, and of the capacity-two held campaign. No production host action is authorized by the public workflow.

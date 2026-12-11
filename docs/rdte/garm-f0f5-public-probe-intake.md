# GARM F0–F5 native probe — public donor source intake

This branch introduces **one already-public, previously authored native GARM controller probe** into the Foundry's existing disposable TrueNAS/QEMU test source tree. It is an incremental source-intake experiment; it does not run T6, change the production appliance or grant permission to modify a physical host.

## Provenance and exact transformations

The donor is public `SemperSupra/agent-dispatch` at commit `8744304c3c0a332460b1c5db97a2fb1e9562b222`, path `scripts/truenas_middleware_garm_f0_f5_probe.py`, exact donor Git blob `5b7d1b218af0099b631932a85d181b1085df72cd`. The source was not reconstructed from private corpus. A public GitHub Actions source-diff job fetches that exact public commit, confirms the donor blob, and verifies **only three literal source-pin substitutions** in the imported file:

- GARM appliance image: old public digest `1af67841...` → published public digest `422d1e14...` as qualified in public Foundry PR #307;
- GARM controller source: `8a72cb23...` → `59eeda11...`;
- TrueNAS provider source: `14535745...` → `9b42592f...`.

The imported Python client retains the original conservative state machine, explicit supported API method set, ephemeral fixture configuration, source/control validation, ownership checks and cleanup behavior. Its only nonstandard import is the already-vendored public `truenas_middleware_ddp_probe`.

## Why this does not make T6 runnable

The **existing vendored** `gha_kvm_truenas_rdte.sh` still records the older GARM image in its T6 requested-shape metadata and is subject to exact Git-blob pins in older workflows. We have **not** changed that shared harness, its historical source-provenance record, or any of the established T0–T5 workflow guards.

Consequently, the separate [public GARM T6 fail-closed readiness gate](../../.github/workflows/qualify-garm-disposable-t6-preflight.yml) remains **blocked** for the public main checkout until this intake and a separately reviewed, coherent image-identity binding are incorporated. Merely adding this Python file does not make the GARM T6 product lifecycle native-qualified. T3/T5 prerequisite evidence remains required.

The [source-only CI workflow](../../.github/workflows/qualify-garm-f0f5-public-source.yml) compiles and tests the client, verifies donor/source parity and the published public source triple, and emits a sanitized source-only receipt. It performs no native TrueNAS calls, creates no Apps or datasets, and never handles production secrets.

Do not merge or advertise the native T6 mode until exact source-intake provenance, GARM image/control identity, existing base workflow invariants, disposable native lifecycle and zero-residue cleanup have all been independently qualified. The capacity-two and physical-site R0 holds remain separate and unchanged.

# Disposable TrueNAS GARM T6 — public source readiness

The public Foundry already has a qualified source-pinned QEMU/KVM harness for TrueNAS SCALE disposable T0–T6 experiments. The harness kills its VM and deletes its guest-state directory at the end of a run. Public GitHub-hosted runners do not provide a persistent TrueNAS instance between jobs. Reuse the **harness, exact vendor image checks, source profiles, and immutable run artifacts**, not a presumed warm guest.

This preflight checks two source-only gates that must be resolved *before* a real GARM product T6 run against a newer published candidate:

1. The public harness must include the GARM F0–F5 native probe it references. Advertising `--t6-product garm-controller-f0f5` is insufficient when the named probe file is absent.
2. The harness's recorded GARM T6 image reference must match the **exact immutable published candidate image** in the separately checked-out public candidate descriptor. A requested-shape image from another build must never become supposed evidence of the image that actually ran.

The public workflow binds an exact public candidate source commit, `6c75264ec6bf13bf42fc2b377fa990c28f7b7cfa`, not a mutable branch. It runs a synthetic source-contract matrix, evaluates the real public source tree, and retains a minimized JSON evidence receipt. The source-readiness step **fails intentionally** when prerequisites are missing or inconsistent, rather than inventing native T6 support. It performs no TrueNAS guest boot, registry publication, app creation, GARM runner registration, API call, site connection or secret retrieval.

This is a non-authorizing source preflight. It is not a request to merge or launch T6, and it cannot lift a T3/T5 prerequisite, physical-site R0 hold, or capacity-two hold. A later source correction must independently qualify the missing native probe, exact package and control image binding, native lifecycle, external runner placement and zero-residue cleanup before a T6 release disposition.

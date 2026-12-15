# Disposable TrueNAS mirror clone qualification

The [workflow](../../.github/workflows/disposable-mirror-clones.yml) runs only on changes to that workflow on the isolated qualification branch. Use a standard Ubuntu 24.04 hosted runner with KVM. Never run this privileged harness against a persistent host. The checkout uses pinned public vendor and CRE commits. No registry writes or disk uploads.

## What is measured

The cold preparation interval starts with the vendor shell and ends after the disposable installer exits. It includes download, verification, media preparation and installation. Each warm interval starts before overlay creation and ends at authenticated middleware health. Add cold preparation to the first warm time for an approximate cold-to-ready comparison. This excludes runner setup, observer compilation and package installation. The same-run warm path omits remote image transfer. It is not a forecast of GHCR performance.

One guest runs at a time with two vCPUs and 8192 MiB. A 24 GiB sparse boot disk becomes a read-only backing file before the first installed boot. Each run creates a fresh writable overlay and two new 8 GiB sparse disks. The guest must find the expected disk serials, verify pool absence, create the same named mirror and verify health and membership. Compare pool GUIDs, TLS fingerprints and identity observations separately. Allocation covers the overlay and both data disks immediately before deletion, excluding the common base, ISO and runner tools.

## Boundaries

The installer generates a run-local bootstrap credential inherited by both overlays. Never publish this backing image. Device identity, OS identity, broker enrollment and effective permissions require separate verification. The QEMU processes are host-terminated. Process disappearance and workspace removal do not prove graceful guest shutdown. Before cross-run reuse, independently qualify credential removal and first-boot rotation, identity regeneration, clean shutdown, release rights, authenticated artifact provenance and cold restore parity.

## Recorded experiment

[Initial run](https://github.com/SemperSupra/truenas-app-foundry/actions/runs/49640941065) completed both mirrors but failed retirement accounting. The harness recorded three PIDs and expected two. [Corrected run](https://github.com/SemperSupra/truenas-app-foundry/actions/runs/49643282448/job/152895708043) at d29fc1975bff5d8dda38a343d0d808a8230b5f62 verified all three absent and the VM directory absent.

| Metric | A | B |
|---|---:|---:|
| Middleware ready (seconds) | 146 | 147 |
| Through mirror and retirement (seconds) | 157 | 157 |
| Allocated bytes | 196788224 | 195866624 |

Cold preparation was 258 seconds. Both base hashes remained unchanged. QMP UUID and TrueNAS SMBIOS serial matched each assigned identifier. Pool GUIDs and certificate fingerprints differed. Middleware omitted the UUID fields, so the logged false UUID comparisons indicate missing evidence. Serial and certificate comparisons require manual log review even on a green workflow. These results cover same-run local disk reuse only.

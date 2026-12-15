# Disposable OCI overlay qualification

[Verified run](https://github.com/SemperSupra/truenas-app-foundry/actions/runs/49639953755) at `990efd83de93fc5b780842c52a597d1635a14bc3`. The [workflow](../../.github/workflows/oci-overlay-reuse.yml) targets the isolated qualification branch on relevant pushes. Use a disposable Ubuntu 24.04 x86-64 KVM runner only. It needs Go, Python 3, umoci, qemu-utils and qemu-system-x86.

## Reproduce

From the repository root with public SemperSupra/qemu-cre checked out under cre at `5a6c85cad54d7a118aaee65e1a94622b21a50849`:

```bash
set -eu
test -c /dev/kvm
test "$(git -C cre rev-parse HEAD)" = "5a6c85cad54d7a118aaee65e1a94622b21a50849"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
(cd cre && CGO_ENABLED=0 go build -trimpath -o "$work/observer" ./cmd/creqmp)
sudo timeout 150 python3 -I -B tools/rdte/oci_overlay_reuse.py "$work/observer"
```

Only use the trusted observer built from this clean checkout. The script runs with privileges on a disposable runner. It takes no external disk or OCI input. It creates its own local OCI image and checks the manifest, config and layer digests and sizes against the local build. A wrong pin must be refused. After deleting the build tree it unpacks the verified local tag and compares both payload hashes. This checks local integrity only. A future remote consumer must authenticate the expected digest independently.

## Evidence and bounds

Two sparse QCOW2 overlays share a blank 64 MiB base. Overlay A receives a 4 KiB pattern. Overlay B must still read zeroes. The restored observer checks both paused QEMU instances via QMP. Each uses one vCPU, 256 MiB RAM and no network device. Instances run sequentially. The baseline hash must remain unchanged, both processes must exit, and the temporary directory must disappear. The first run allocated 532480 bytes across both overlays. Allocation varies by filesystem. The 150 second command timeout and 12 minute job timeout bound execution. Forced interruption can prevent cleanup, so discard the entire runner on interruption.

This exercise does not boot an OS, publish to a registry, bundle QEMU itself or establish guest shutdown. Before using an appliance template, separately verify redistribution rights, identity regeneration across clones, cold versus warm boot equivalence, resource budgets and disk retirement.

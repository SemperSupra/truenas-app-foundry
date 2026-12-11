# R81 — public stock TrueNAS 25.10.7 ordinary-account RDT&E

This public fixture uses an official stock TrueNAS 25.10.7 ISO in a **fresh,
isolated, disposable GitHub-hosted KVM guest**. Its accounts, groups, password
values, and zero-role privilege are generated inside that guest's run-owned
test context. No source, secret, application image, or site network from an
existing private identity broker is used or fetched.

The full product-sensitive native HLIB broker remains a separately held test.
Stock platform account observations do **not** substitute for product identity,
provider effect, protected Unix-origin authorization, or deployment evidence.

## Executable source and admission

The fixture reuses the already-public vendor TrueNAS T2 installer/health
harness with immutable Git blob aee419c4a97829da4d2d7e833aa070d943b2f66e.
The shared vendor source is not modified in Git. A public Python helper
`patch_vendor.py` refuses any other source blob and writes a *temporary copy*
beside the public vendor's modules inside the disposable GitHub runner checkout.
It inserts one exact, version-constrained account probe into the existing
T2 post-install/health boundary. The installed guest is reached only over
the existing QEMU localhost middleware forward.

**Safety**: the guest test requires explicit `[native-account]` commit-marker
opt-in, the existing `foundry-native-truenas-heavyweight` serialized
capacity group, read-only checkout, pinned Actions, and a standard free public
runner. Pushes of source files alone run only offline unit/preflight tests
(Go/other project PRs are not involved). There is no Agent Dispatch dependency.
No private hosted Actions minutes, real site accounts, or production mutation.

## Scope of native RDT&E

The synthetic, ordinary nonmanagement user is granted only a new local
supplementary-group empty-role login privilege. The test observes eight native
account states through real middleware sessions:

1. Fresh password and eligibility: native `auth.login_ex`, matching
   `auth.me`, confirmed `auth.logout`, typed postlogout denial.
2. Removed eligible supplementary group: explicit authentication denial.
3. Group restored: current password, same native UID and fresh logout.
4. Old password after rotation: explicit denial.
5. Current password: new login, unchanged native UID, fresh logout.
6. Locked: explicit denial.
7. Unlocked: authenticated login and confirmed logout.
8. Deleted account: explicit denial.

Every positive response must have a strict local principal with no roles,
allowlist, Web Shell or WebUI privileges, and the same original primary GID.
Admin/group/user/privilege IDs and credentials are not serialized into the
public receipt. Cleanup independently removes run-owned user, privilege, and
groups and confirms admin logout; the existing vendor harness retires the
entire QEMU guest and owned disks even when an oracle fails.

The script treats malformed responses, unsupported schema, transport failures,
unknown postlogout categories and ambiguous cleanup as **HOLD/INCONCLUSIVE**;
no automatic retry of account-changing operations is permitted.

## Evidence boundaries

`test_fixture.py` exercises the exact public vendor source pin and synthetic
policy rejection; `test_verify_native.py` challenges native result/digest,
every account phase, privileged/unknown evidence, and cleanup. The browser,
site or private-product layer is explicitly outside scope.

A native T2 public account PASS is **not** a private HLIB product PASS.
No private R30 native FAIL is rewritten. Any version difference, source
change, unexpected account privilege behavior, or unconfirmed logout must
remain a durable first failure before changing the oracle.

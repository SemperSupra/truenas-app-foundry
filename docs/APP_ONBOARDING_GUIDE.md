# TrueNAS App Foundry — Onboarding & O&M Guide

This guide covers how **humans**, **automation/CI**, and **agents/actors**
prepare, qualify, publish, lower, and operate an app using the TrueNAS App
Foundry lifecycle.

---

## 1. Architecture & Workcell Model

| Tier | Where It Lives | CI Runners | Purpose |
| :--- | :--- | :--- | :--- |
| **Private RDT&E** | `truenas-app-foundry-private` (and private app repos) | Self-hosted (`pandora` / private GARM runners) & local Buildx | Frothy development, private configs, personal-only apps, sanitization. **Zero free-tier hosted minutes.** |
| **Ephemeral Public Workcell** | Temporary public repo created by `agent-dispatch` | Free public `ubuntu-*` runners | Isolated actor RDT&E with authority commensurate to responsibility; produces candidate patches & receipts, deleted after reconciliation. |
| **Public Foundry** | `SemperSupra/truenas-app-foundry` | Free public `ubuntu-*` runners | Sanitized, reusable public apps (`garm-controller-app`, `wow-sidecar-app`), GHCR release builds, Renovate digest-pinned bumps. |
| **TrueNAS Host** | `sf-app-*` / `sf-lxc-*` / `sf-vm-*` / `sf-cre-*` | `midclt` / `docker --context truenas` | Deployed runtime with explicit CPU/RAM limits, `org.sempersupra.foundry.*` labels, and non-hidden persistent paths under `/mnt/Apps/sf-app-<name>/` (or `sf-lxc-<name>/`, `sf-cre-<name>/`). |

---

## 2. Preparing an App (Checklist)

Every foundry-managed app **must** meet these requirements before lowering:

1. **Declare Visibility (`candidate.json`):**
   - `"visibility": "public"` — sanitized, reusable, promoted to public foundry.
   - `"visibility": "private"` — personal-only, built locally to private GHCR.
2. **Enforce Explicit Resource Limits (TrueNAS runs with `0B` swap):**
   - In `ix-dev` charts: set `resources.limits.cpus` and `resources.limits.memory` in both `questions.yaml` and `templates/test_values/basic-values.yaml`.
   - In compose wrappers: set `mem_limit` and `cpus` on **every** service.
3. **Add Foundry Labels (never reuse the `ix-*` prefix):**
   ```yaml
   labels:
     org.sempersupra.foundry.managed: "true"
     org.sempersupra.foundry.visibility: "public" # or "private"
     org.sempersupra.foundry.source: "<org>/<repo>"
   ```
   In `ix_lib` Jinja templates, use `{% do container.labels.add_label(key, value) %}`.
4. **Use Standardized Names & Non-Hidden Persistent Paths:**
   - **App (`foundry-custom`):** **`sf-app-<name>`** → host path **`/mnt/Apps/sf-app-<name>/data`** *(or `/tls`, `/config`)*
   - **System Container (Incus/LXC):** **`sf-lxc-<name>`** → host path **`/mnt/Apps/sf-lxc-<name>/`**
   - **VM (`vm.*` / `virt.*`):** **`sf-vm-<name>`** *(templates: `sf-vm-tpl-<os>-<ver>`, ephemeral JIT: `sf-vm-jit-<pool>-<id>`)*
   - **QEMU CRE VM:** **`sf-cre-<name>`** → host path **`/mnt/Apps/sf-cre-<name>/`** *(disposable OCI-wrapped QEMU VMs)*
   - **No dot/hidden directories** for persistent data; do not rename stateful apps without backing up ZFS datasets first.
5. **Pin Images & Artifacts by Digest (`@sha256:...`) and Separate State:**
   - Every target (`sf-app-*`, `sf-lxc-*`, `sf-vm-*`, `sf-cre-*`) is an **ephemeral, disposable, stateless runtime** provisioned from a versioned GHCR artifact (`@sha256:...` digest + release tag) following the same public/private split:
     - `sf-app-*`: OCI container image
     - `sf-lxc-*`: OCI-wrapped LXC rootfs / Incus image artifact
     - `sf-vm-*`: OCI-wrapped VM disk/cloud-image artifact (e.g., via `oras`)
     - `sf-cre-*`: OCI-wrapped QEMU CRE VM image
   - Store **all** durable state separately under `/mnt/Apps/sf-<type>-<name>/data` (or dedicated zvol `Apps/sf-vm-<name>-data`) — never inside the rootfs or OS disk.
   - Never leave `pull_policy: never` or local dev tags (`*-local:*`) in production configs.
   - Add a preflight hook (`deploy/truenas/lower-check.py`) returning a JSON receipt (`0` = ready, `2` = blocked; never print secret values).

---

## 3. Personas & Workflows

### Humans (UI / CLI)
- **Check all foundry-managed containers on TrueNAS:**
  ```bash
  docker --context truenas ps --filter "label=org.sempersupra.foundry.managed=true"
  ```
- **Build & push a private app image (0 private Actions minutes):**
  ```powershell
  .\scripts\Publish-PrivateAppImage.ps1 -AppName <app> -Owner <owner> -Context <dir> -Builder truenas-builder
  ```
- **Check sanitization before promoting a `public` app:**
  ```powershell
  .\scripts\Check-PublicPromotion.ps1 -Candidate <candidate-name>
  ```
- **Trigger a public GHCR release:** push a release tag (`garm-v*`, `wow-sidecar-v*`) or run `publish-public-apps.yml` via `workflow_dispatch` (test with `push: false` first).

### Automation / CI
- **Public repo:** `publish-public-apps.yml` calls `build-and-publish-app-image.yml` (Buildx, provenance, SBOM, immutable `@sha256:...` output). All action refs are SHA-pinned and verified by `zizmor`.
- **Digest bumps:** `renovate.json` opens weekly digest-pinned PRs across `ix_values.yaml` and `compose*.yaml` / `docker-compose*.yml` with `automerge: false` (no blind restarts of stateful apps).
- **Private repo:** Keep workflows on self-hosted runners (`pandora` / private GARM). Do **not** add hosted `ubuntu-*` build jobs or cron schedules to private repos.

### Agents / Actors (AX)
- Always consume **JSON receipts** and deterministic exit codes (`0` = pass/ready, `2` = blocked) from:
  - `Check-PublicPromotion.ps1` (private → public sanitization gate)
  - `Publish-PrivateAppImage.ps1` (local private GHCR publisher)
  - `deploy/truenas/lower-check.py` (host prerequisite check before lowering)
- Respect workcell boundaries: perform RDT&E in ephemeral public workcells when granted, never commit secrets/hostnames/private IPs, and never claim an app is auto-updating until a digest-pinned image and passing re-lower receipt exist.

---

## 4. Ongoing O&M
- **Verify zero uncapped containers on TrueNAS** after any deploy/update.
- **Periodic maintenance:** run `docker builder prune --filter until=168h -f` on TrueNAS/WSL2 and compact WSL2 `ext4.vhdx` when free disk tightens.
- **Consolidate BuildKit:** keep a single capped `truenas-builder0` (`4g / 4c`) rather than leaving duplicate daemons running.
- **Stateful upgrades:** back up `/mnt/Apps/sf-app-<name>/data` (or take a ZFS snapshot) before re-lowering or migrating any stateful app.

---

## 5. `pandora` Podman Quadlet Target & "Build Where It Runs"
Treat `pandora` as an additional target (`org.sempersupra.foundry.target=quadlet`)
inside this same Foundry lifecycle — do **not** create a separate repo.

- **Auto-updates:** set `AutoUpdate=registry` in `/etc/containers/systemd/*.container`
  so `podman-auto-update.timer` updates registry-backed Quadlets automatically.
- **Resource caps:** set `MemoryMax=` and `CPUQuota=` under `[Service]` (Podman 4.9
  rejects them under `[Container]`).
- **Build where it runs:**
  - **Small native `linux/arm64` images (for `pandora`):** build with
    `/opt/foundry-runner/build-pandora-image.sh` (capped at `--memory=3g --cpus=1.5`).
  - **All `linux/amd64` and heavy/ML/GPU images (for TrueNAS):** build on
    `truenas-builder0` (`4g / 4c`) via `Publish-PrivateAppImage.ps1`.
- **Single consolidated runner (`pandora-runner-foundry-01`):**
  - Runs as a hardened Podman Quadlet (`ghcr.io/sempersupra/foundry-runner:v2.338.2`,
    `User=1001:1001`, `DropCapability=ALL`, `NoNewPrivileges=true`, `AutoUpdate=registry`).
  - **Workspace mode:** single boolean flag — **`FOUNDRY_PERSISTENT=false`** *(default,
    ephemeral: auto-wipes `_work` after every job)* or **`FOUNDRY_PERSISTENT=true`**
    *(opt-in: copies `$GITHUB_WORKSPACE` to `/var/lib/foundry-runner/persistent/<run-id>-<job>`)*.

---

## 6. Worked Example: Lowering a Stateless `sf-app-*` via `midclt`
```bash
sudo midclt call -j app.create '{
  "custom_app": true,
  "app_name": "sf-app-example",
  "custom_compose_config": {
    "services": {
      "example": {
        "image": "ghcr.io/<owner>/<app>@sha256:<digest>",
        "restart": "unless-stopped",
        "deploy": { "resources": { "limits": { "cpus": "1.0", "memory": "512M" } } },
        "labels": {
          "org.sempersupra.foundry.managed": "true",
          "org.sempersupra.foundry.visibility": "private",
          "org.sempersupra.foundry.target": "app",
          "org.sempersupra.foundry.source": "<org>/<repo>"
        },
        "volumes": [
          { "type": "bind", "source": "/mnt/Apps/sf-app-example/config", "target": "/config", "read_only": true }
        ]
      }
    }
  }
}'
```

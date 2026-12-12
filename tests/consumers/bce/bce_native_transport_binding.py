"""BCE guest transport preflight/readback, composing existing Foundry donors.

No mutation callback, shell, credentials, connection bootstrap, provider
registration or admission. A future admitted outer harness owns guest identity,
one-use pull authority, registry creation/retirement and authentic capture.
The existing BCE R079 registry verifier must read the runner-loopback forward
of that owned guest, not a local replacement registry. This consumer checks its
normalized output; matching input bytes/rows alone do not attest origin.
"""
from __future__ import annotations

import copy
from pathlib import Path
import sys

import bce_native_consumer as bce
import bce_native_control_input as control
import bce_native_observer as observer
import bce_native_runtime_evidence as evidence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model_compass import native_guest_registry as donor

REGISTRY_APP = "rdte-bce-registry"
NAMESPACE = "bce-guest-fixture"
SCOPE = "source_transport_binding_only"
OCCURRENCE = ("attempt_sha256", "guest_identity_sha256", "boot_identity_sha256",
              "pool_identity_sha256")


def plan(control_zip):
    """Fixed pull preview and donor-based registry configuration, no authority."""
    frozen, _ = control.read_control_zip(control_zip)
    # Reuse the donor's bounded registry service/forwarding recipe, not its
    # Model Compass identity or source-build action. BCE uses the frozen archive.
    recipe = donor.plan(product_commit=bce.SOURCE, target_version=bce.TARGET,
                        isolated_kvm=True, public_source_only=True)
    bce.require(recipe["qemu_hostfwd"] == "hostfwd=tcp:127.0.0.1:15431-:15431" and
                recipe["registry_source_digest"] == donor.REGISTRY_REF.split("@")[1],
                "registry donor drift")
    compose = copy.deepcopy(recipe["guest_registry_compose"])
    service = compose["services"]["registry"]
    service["labels"] = {"org.sempersupra.rdte.owner": bce.OWNER}
    ref = "127.0.0.1:15431/" + NAMESPACE + "@" + control.RUNNER_MANIFEST
    bce.require(frozen["runner_registry_manifest"] == control.RUNNER_MANIFEST and
                bce.GUEST_REF.fullmatch(ref), "frozen guest digest drift")
    return {
        "classification": "PREPARED_ONLY", "scope": SCOPE,
        "source_sha": bce.SOURCE, "archive_sha256": bce.ARCHIVE_SHA,
        "control_sha256": control.CONTROL_SHA, "target_version": bce.TARGET,
        "registry_app": REGISTRY_APP, "registry_compose": compose,
        "registry_config_identity": bce.identity(compose),
        "qemu_hostfwd": recipe["qemu_hostfwd"],
        "host_push_tag": "127.0.0.1:15431/" + NAMESPACE + ":" + bce.SOURCE[:12],
        "guest_ref": ref, "manifest_digest": control.RUNNER_MANIFEST,
        "pull_intent": {"method": "app.image.pull", "params": [{"image": ref}]},
        "resource_caps_not_measurement": {
            "registry_memory_bytes": service["mem_limit"],
            "registry_pids": service["pids_limit"],
            "registry_tmpfs": service["tmpfs"],
            "seed_memory_bytes": control.SEED_MEMORY, "seed_pids": control.SEED_PIDS,
            "product_memory_bytes": 268435456, "product_pids": 64,
            "seed_and_product_overlap_permitted": False,
            "native_guest_budget": "UNKNOWN"},
        "provider_registered": False, "native_apply_authorized": False,
        "native_F2_F6": "NOT_RUN", "release_admitted": False,
    }


def occurrence(expected):
    bce.require(type(expected) is dict and set(expected) == set(OCCURRENCE) |
                {"session_identity", "before_id", "after_id"} and
                all(evidence.valid_hash(expected[k]) for k in OCCURRENCE) and
                all(evidence.valid_identity(expected[k])
                    for k in ("session_identity", "before_id", "after_id")) and
                expected["before_id"] != expected["after_id"], "expected occurrence required")
    return dict(expected)


def registry_readback(call, p):
    bce.require(call("system.version", []) in (bce.TARGET, "TrueNAS-" + bce.TARGET),
                "native target drift")
    status = call("docker.status", [])
    bce.require(type(status) is dict and status.get("status") == "RUNNING",
                "native Apps unavailable")
    rows = call("app.query", [[["id", "=", REGISTRY_APP]]])
    bce.require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict and
                rows[0].get("id") == rows[0].get("name") == REGISTRY_APP and
                rows[0].get("custom_app") is True and rows[0].get("state") == "RUNNING",
                "registry app not observed RUNNING")
    bce.observed_config_matches(p["registry_compose"], call("app.config", [REGISTRY_APP]))


def verify_registry_result(verify, p):
    # Existing public BCE R079 verifier: bytes by tag AND digest, config and
    # both layer diff IDs. Its scope label is runner loopback even if the
    # caller routes that forward to a guest. Outer provenance remains separate.
    result = verify(p["manifest_digest"])
    expected = {
        "classification": "RUNNER_REGISTRY_BYTES_VERIFIED",
        "scope": "public_disposable_runner_loopback_only",
        "source_sha": bce.SOURCE, "archive_sha256": bce.ARCHIVE_SHA,
        "manifest_digest": p["manifest_digest"], "manifest_config_id": bce.IMAGE_ID,
        "verified_layer_count": 2, "native_guest_image_pull": "NOT_RUN",
        "native_F2_F6": "NOT_RUN", "release_admitted": False,
    }
    bce.require(observer.json_identity(result) == observer.json_identity(expected),
                "registry byte verifier output mismatch")


def image_readback(call, p, present):
    rows = call("app.image.query", [[["id", "=", bce.IMAGE_ID]]])
    bce.require(type(rows) is list, "native image inventory shape")
    if not present:
        bce.require(not rows, "preexisting frozen image; reconcile rather than adopt")
        return
    bce.require(len(rows) == 1 and type(rows[0]) is dict and rows[0].get("id") == bce.IMAGE_ID,
                "exact native image inventory missing or ambiguous")
    digests = rows[0].get("repo_digests")
    bce.require(type(digests) is list and all(isinstance(d, str) and d for d in digests) and
                digests.count(p["guest_ref"]) == 1 and len(set(digests)) == len(digests),
                "native manifest/config identity mismatch")


def before_receipt(p, expected):
    return {"classification": "PULL_PRECONDITIONS_CONSISTENT_NOT_ADMITTED",
            "scope": SCOPE, "occurrence": expected, "observation_id": expected["before_id"],
            "source_sha": p["source_sha"], "archive_sha256": p["archive_sha256"],
            "control_sha256": p["control_sha256"], "target_version": p["target_version"],
            "registry_config_identity": p["registry_config_identity"],
            "manifest_digest": p["manifest_digest"], "image_inventory": "ABSENT",
            "source_custody_attested": False, "native_execution_proven": False,
            "native_apply_authorized": False, "native_F2_F6": "NOT_RUN"}


def observe_before(control_zip, expected, *, call, verify_registry):
    p, e = plan(control_zip), occurrence(expected)
    try:
        registry_readback(call, p)
        image_readback(call, p, False)
        verify_registry_result(verify_registry, p)
        image_readback(call, p, False)
        registry_readback(call, p)
    except Exception:
        # External callbacks can contain auth/transport details. No retry.
        raise bce.ContractError("pull preconditions not independently reconciled") from None
    return before_receipt(p, e)


def observe_after(control_zip, expected, before, submitted_job_id, *, call, verify_registry):
    """Reconcile a separately submitted fixed pull; NEVER submits or retries it."""
    p, e = plan(control_zip), occurrence(expected)
    bce.require(observer.json_identity(before) == observer.json_identity(before_receipt(p, e)),
                "pre-pull occurrence or receipt drift")
    bce.require(type(submitted_job_id) is int and submitted_job_id > 0,
                "external submitted job identity required")
    try:
        registry_readback(call, p)
        # Pinned middleware job.py exposes id/method/arguments/state. The
        # exact pull API has optional auth_config default None; no secret input.
        row = call("core.get_jobs", [[["id", "=", submitted_job_id]], {"get": True}])
        bce.require(type(row) is dict and type(row.get("id")) is int and
                    row["id"] == submitted_job_id and row.get("method") == "app.image.pull" and
                    row.get("state") == "SUCCESS", "pull job not independently reconciled")
        args = row.get("arguments")
        bce.require(type(args) is list and len(args) == 1 and type(args[0]) is dict and
                    set(args[0]) in ({"image"}, {"image", "auth_config"}) and
                    args[0].get("image") == p["guest_ref"] and args[0].get("auth_config") is None,
                    "pull job arguments drift")
        image_readback(call, p, True)
        verify_registry_result(verify_registry, p)
        image_readback(call, p, True)
        registry_readback(call, p)
    except Exception:
        raise bce.ContractError("pull outcome not independently reconciled; no retry") from None
    return {"classification": "TRANSPORT_OBSERVATIONS_CONSISTENT_NOT_ADMITTED",
            "scope": SCOPE, "occurrence": e, "observation_id": e["after_id"],
            "source_sha": bce.SOURCE, "archive_sha256": bce.ARCHIVE_SHA,
            "control_sha256": control.CONTROL_SHA, "target_version": bce.TARGET,
            "manifest_digest": p["manifest_digest"], "image_config_id": bce.IMAGE_ID,
            "guest_ref": p["guest_ref"], "observed_job_id": submitted_job_id,
            "image_inventory": "MATCHED", "registry_cleanup": "UNKNOWN",
            "native_guest_image_pull": "NOT_RUN", "native_F2_F6": "NOT_RUN",
            "source_custody_attested": False, "native_execution_proven": False,
            "native_apply_authorized": False, "provider_registered": False,
            "release_admitted": False}

#!/usr/bin/env python3
"""Public-GHA Docker metadata observation; NEVER a TrueNAS site observation.

Inspects one disposable container from a public Alpine image on the runner.
The test records config-image ID separately from a registry RepoDigest.
It does not prove registry signatures, physical host state, or release approval.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

SCHEMA = "public-garm-docker-r0/v1"
DOCKER = "/usr/bin/docker"
CID = re.compile(r"^[0-9a-f]{64}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
PUBLIC_IMAGE = re.compile(r"^(?:(?:docker\.io/)?(?:library/)?alpine)@sha256:[0-9a-f]{64}$")
MAX_RESPONSE_BYTES = 16_384
MAX_WINDOW_SECONDS = 60
VERDICT = "HOSTED_DOCKER_METADATA_ONLY_NOT_TRUENAS"
RECEIPT_FIELDS = frozenset({
    "schema", "verdict", "source", "container_id_sha256", "runtime_config_digest",
    "registry_reference", "container_running", "container_identity_stable",
    "before_utc", "image_utc", "after_utc", "elapsed_ms",
    "native_truenas_observed", "release_authority", "mutation_attempted_on_truenas",
})


class ObservationError(ValueError):
    """Fixed-code errors only; never interpolate native stdout, stderr or host data."""


def dock(*argv: str) -> str:
    proc = subprocess.run(
        [DOCKER, *argv], capture_output=True, check=False, timeout=20,
    )
    if proc.returncode != 0:
        raise ObservationError("DOCKER_READ_FAILED")
    if len(proc.stdout) > MAX_RESPONSE_BYTES:
        raise ObservationError("DOCKER_OUTPUT_TOO_LARGE")
    try:
        return proc.stdout.decode("utf-8", "strict").strip()
    except UnicodeError:
        raise ObservationError("DOCKER_OUTPUT_INVALID") from None


def container_fields(raw: str, expected_cid: str) -> str:
    fields = raw.split("|")
    if (len(fields) != 3 or fields[0] != expected_cid
            or not DIGEST.fullmatch(fields[1]) or fields[2] != "true"):
        raise ObservationError("CONTAINER_ID_OR_STATE_UNVERIFIED")
    return fields[1]


def verify_image(raw: str, config_digest: str, registry_ref: str) -> None:
    parts = raw.split("|", 1)
    if len(parts) != 2 or parts[0] != config_digest:
        raise ObservationError("CONFIG_DIGEST_MISMATCH")
    try:
        repo_digests = json.loads(parts[1])
    except ValueError:
        raise ObservationError("IMAGE_REPODIGESTS_INVALID") from None
    if (not isinstance(repo_digests, list) or not repo_digests
            or not all(isinstance(s, str) for s in repo_digests)
            or len(repo_digests) != len(set(repo_digests))):
        raise ObservationError("IMAGE_REPODIGESTS_UNVERIFIED")
    if registry_ref not in repo_digests:
        raise ObservationError("EXPECTED_REGISTRY_DIGEST_ABSENT")


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def observe(cid: str, registry_ref: str) -> dict:
    if not CID.fullmatch(cid):
        raise ObservationError("EXACT_CONTAINER_ID_REQUIRED")
    if not PUBLIC_IMAGE.fullmatch(registry_ref):
        raise ObservationError("PUBLIC_IMMUTABLE_IMAGE_REF_REQUIRED")
    start = time.monotonic()
    before = dock(
        "inspect", "--type", "container", "--format",
        "{{.Id}}|{{.Image}}|{{.State.Running}}", cid,
    )
    t0 = utc()
    config_digest = container_fields(before, cid)
    image = dock(
        "image", "inspect", "--format", "{{.Id}}|{{json .RepoDigests}}",
        config_digest,
    )
    t1 = utc()
    verify_image(image, config_digest, registry_ref)
    after = dock(
        "inspect", "--type", "container", "--format",
        "{{.Id}}|{{.Image}}|{{.State.Running}}", cid,
    )
    t2 = utc()
    if before != after:
        raise ObservationError("CONTAINER_CHANGED_DURING_OBSERVATION")
    elapsed_ms = int((time.monotonic() - start) * 1000)
    if elapsed_ms > MAX_WINDOW_SECONDS * 1000:
        raise ObservationError("OBSERVATION_WINDOW_EXCEEDED")
    receipt = {
        "schema": SCHEMA,
        "verdict": VERDICT,
        "source": "PUBLIC_GHA_DOCKER_LOCAL_ONLY",
        "container_id_sha256": hashlib.sha256(cid.encode("ascii")).hexdigest(),
        "runtime_config_digest": config_digest,
        "registry_reference": registry_ref,
        "container_running": True,
        "container_identity_stable": True,
        "before_utc": t0,
        "image_utc": t1,
        "after_utc": t2,
        "elapsed_ms": elapsed_ms,
        "native_truenas_observed": False,
        "release_authority": False,
        "mutation_attempted_on_truenas": False,
    }
    if validate(receipt) != VERDICT:
        raise ObservationError("RECEIPT_SELF_CHECK_FAILED")
    return receipt


def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ObservationError("DUPLICATE_RECEIPT_KEY")
        result[key] = value
    return result


def validate(value: object) -> str:
    if not isinstance(value, dict) or set(value) != RECEIPT_FIELDS:
        return "UNKNOWN"
    if (value.get("schema") != SCHEMA or value.get("verdict") != VERDICT
            or value.get("source") != "PUBLIC_GHA_DOCKER_LOCAL_ONLY"):
        return "UNKNOWN"
    if any(value.get(k) is not False for k in (
        "native_truenas_observed", "release_authority", "mutation_attempted_on_truenas",
    )):
        return "UNKNOWN"
    if any(value.get(k) is not True for k in (
        "container_running", "container_identity_stable",
    )):
        return "UNKNOWN"
    if (not isinstance(value["container_id_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["container_id_sha256"])
            or not isinstance(value["runtime_config_digest"], str)
            or not DIGEST.fullmatch(value["runtime_config_digest"])
            or not isinstance(value["registry_reference"], str)
            or not PUBLIC_IMAGE.fullmatch(value["registry_reference"])):
        return "UNKNOWN"
    try:
        stamps = [datetime.fromisoformat(value[k]) for k in (
            "before_utc", "image_utc", "after_utc",
        )]
        if (any(s.utcoffset() != timezone.utc.utcoffset(s) for s in stamps)
                or not stamps[0] <= stamps[1] <= stamps[2]
                or stamps[2] - stamps[0] > __import__("datetime").timedelta(seconds=MAX_WINDOW_SECONDS)):
            return "UNKNOWN"
        ms = value["elapsed_ms"]
        if type(ms) is not int or ms < 0 or ms > MAX_WINDOW_SECONDS * 1000:
            return "UNKNOWN"
        if abs(int((stamps[2] - stamps[0]).total_seconds() * 1000) - ms) > 2500:
            return "UNKNOWN"
    except (ValueError, TypeError, OverflowError, AttributeError):
        return "UNKNOWN"
    return VERDICT


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--observe", action="store_true")
    mode.add_argument("--validate", type=Path)
    p.add_argument("--container-id", default="")
    p.add_argument("--expected-ref", default="")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    try:
        if args.observe:
            if args.out is None:
                raise ObservationError("OUTPUT_PATH_REQUIRED")
            result = observe(args.container_id, args.expected_ref)
            os.umask(0o077)
            with args.out.open("x", encoding="utf-8") as file:
                file.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
        else:
            if args.container_id or args.expected_ref or args.out:
                raise ObservationError("VALIDATION_REQUIRES_ONLY_RECEIPT_PATH")
            raw = args.validate.read_bytes()
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ObservationError("RECEIPT_TOO_LARGE")
            result = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
            if validate(result) != VERDICT:
                raise ObservationError("RECEIPT_UNVERIFIED")
        print(VERDICT)
        return 0
    except Exception as exc:
        # Docker/JSON/OSError failures can include native data; do not print them.
        reason = str(exc) if isinstance(exc, ObservationError) else "HOSTED_DOCKER_UNVERIFIED"
        print(json.dumps({"result": "UNKNOWN", "reason": reason, "release_authority": False},
                         sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

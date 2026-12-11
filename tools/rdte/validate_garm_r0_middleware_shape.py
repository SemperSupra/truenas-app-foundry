#!/usr/bin/env python3
"""Public-only GARM R0 TrueNAS App readback source-shape validator.

Consumes exact pinned PUBLIC middleware sources already checked out by Foundry.
Does not read or authenticate an actual host, API token, App, or runtime digest.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

SCHEMA = "public-garm-r0-pinned-app-contract/v1"
SOURCES = {
    # Release -> (public API directory, exact app.py blob, exact readback query blob)
    "25.04.1": ("v25_04_1", "952c43db525d5739731fa98bb359ca3c80f1b4e4",
                "bfbd96d2bd5bdd9853f753d485300911588636c1"),
    "25.04.2.6": ("v25_04_2", "952c43db525d5739731fa98bb359ca3c80f1b4e4",
                  "bfbd96d2bd5bdd9853f753d485300911588636c1"),
    "25.10.7": ("v25_10_5", "b11de63cdae3ba2b41f1e498f39507bf29f8f6ef",
                "13dab4bd9ed1eb6af152b4d1d5fab7b0866d4119"),
    "26.0.0-BETA.3": ("v26_0_0", "aaa5ff7e70830f08b018333e09b9460ffcedbb97",
                      "51d8f8bc791d7c0b08b39ac6db14f832ee04b265"),
}
API_ROOT = Path("src/middlewared/middlewared/api")
QUERY_PATH = Path("src/middlewared/middlewared/plugins/apps/ix_apps/query.py")
MAX_BYTES = 1_000_000


class ContractError(ValueError):
    """Fixed-code source-drift error, never a raw code payload."""


def git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def read_source(root: Path, relative: Path, want_sha: str) -> bytes:
    src = root / relative
    try:
        if src.stat().st_size > MAX_BYTES:
            raise ContractError("SOURCE_TOO_LARGE")
        content = src.read_bytes()
    except OSError:
        raise ContractError("SOURCE_NOT_AVAILABLE") from None
    if git_blob(content) != want_sha:
        raise ContractError("EXACT_SOURCE_BLOB_MISMATCH")
    return content


def annotations(cls: ast.ClassDef) -> dict[str, str]:
    result = {}
    for item in cls.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            result[item.target.id] = ast.unparse(item.annotation)
    return result


def verify_app_api(raw: bytes) -> None:
    try:
        tree = ast.parse(raw.decode("utf-8", "strict"))
    except (SyntaxError, UnicodeError):
        raise ContractError("INVALID_UPSTREAM_APP_API") from None
    classes = {n.name: annotations(n) for n in tree.body if isinstance(n, ast.ClassDef)}
    required = {
        "AppContainerDetails": {"id": "str", "image": "str", "state": "CONTAINER_STATES"},
        "AppActiveWorkloads": {"container_details": "list[AppContainerDetails]"},
        "AppEntry": {"id": "NonEmptyString", "name": "NonEmptyString",
                     "custom_app": "bool", "active_workloads": "AppActiveWorkloads"},
    }
    for cls, fields in required.items():
        found = classes.get(cls, {})
        for key, annotation in fields.items():
            if found.get(key) != annotation:
                raise ContractError("APP_FIELD_ABSENT_OR_CHANGED")
    if "RUNNING" not in classes.get("AppEntry", {}).get("state", ""):
        raise ContractError("APP_RUNNING_STATE_ABSENT")
    # Image is the reported name/tag reference. A registry digest is neither
    # asserted nor inferred from this field; runtime inspection is separate.
    if "image_digest" in classes["AppContainerDetails"]:
        raise ContractError("NEW_DIGEST_FIELD_REQUIRES_INDEPENDENT_REVIEW")


def verify_query(raw: bytes) -> None:
    try:
        txt = raw.decode("utf-8", "strict")
    except UnicodeError:
        raise ContractError("INVALID_UPSTREAM_QUERY") from None
    for marker in ("'id': app_name", "'active_workloads': active_workloads", "'state':"):
        if marker not in txt:
            raise ContractError("QUERY_READBACK_SHAPE_CHANGED")


def verify(profile: Path, root: Path) -> dict:
    try:
        p = json.loads(profile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ContractError("PROFILE_UNAVAILABLE") from None
    version = p.get("truenas_version")
    if version not in SOURCES:
        raise ContractError("UNSUPPORTED_RELEASE")
    api_dir, api_hash, query_hash = SOURCES[version]
    source_id = p.get("middleware", {}).get("commit")
    if not isinstance(source_id, str) or len(source_id) != 40:
        raise ContractError("UNPINNED_UPSTREAM_SOURCE")
    actual = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
        check=False, timeout=15, text=True,
    )
    if actual.returncode != 0 or actual.stdout.strip() != source_id:
        raise ContractError("UPSTREAM_SOURCE_COMMIT_MISMATCH")
    app_api = read_source(root, API_ROOT / api_dir / "app.py", api_hash)
    query = read_source(root, QUERY_PATH, query_hash)
    verify_app_api(app_api)
    verify_query(query)
    return {
        "schema": SCHEMA,
        "release": version,
        "source_commit": source_id,
        "app_api_blob": api_hash,
        "app_query_blob": query_hash,
        "container_image_field": "reported_name_or_tag_not_immutable_digest",
        "classification": "EXACT_PUBLIC_SOURCE_SHAPE_ONLY",
        "native_truenas_observed": False,
        "release_authority": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--source-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.profile, args.source_root), sort_keys=True))
        return 0
    except Exception as exc:
        # Never echo profile or upstream/host payloads in diagnostics.
        reason = str(exc) if isinstance(exc, ContractError) else "SOURCE_CONTRACT_UNVERIFIED"
        print(json.dumps({"classification": "UNKNOWN", "reason": reason,
                          "native_truenas_observed": False, "release_authority": False},
                         sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

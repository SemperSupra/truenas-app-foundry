#!/usr/bin/env python3
"""Public synthetic GARM R0 witness. Never contacts a TrueNAS host."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

SCHEMA = "public-synthetic-garm-r0-host/v1"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
KEYS = frozenset({
    "schema", "kind", "first_read", "image_read", "last_read",
    "app_id", "first_container", "last_container", "image_config",
    "image_manifest", "app_state", "source", "release_authority",
    "mutation_performed", "native_true_nas_observed",
})


def fixture() -> dict:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return {
        "schema": SCHEMA,
        "kind": "synthetic-only",
        "first_read": start.isoformat(),
        "image_read": (start + timedelta(seconds=1)).isoformat(),
        "last_read": (start + timedelta(seconds=2)).isoformat(),
        "app_id": "fictional-controller",
        "first_container": "a" * 64,
        "last_container": "a" * 64,
        "image_config": "b" * 64,
        "image_manifest": "c" * 64,
        "app_state": "RUNNING",
        "source": "PUBLIC_SYNTHETIC_GHA_ONLY",
        "release_authority": False,
        "mutation_performed": False,
        "native_true_nas_observed": False,
    }


def classify(d: dict) -> str:
    if not isinstance(d, dict) or set(d) != KEYS:
        return "UNKNOWN"
    if (d.get("schema"), d.get("kind"), d.get("source")) != (
        SCHEMA, "synthetic-only", "PUBLIC_SYNTHETIC_GHA_ONLY"
    ):
        return "UNKNOWN"
    if any(d.get(k) is not False for k in (
        "release_authority", "mutation_performed", "native_true_nas_observed"
    )):
        return "UNKNOWN"
    if not all(isinstance(d.get(k), str) and HEX64.fullmatch(d[k]) for k in (
        "first_container", "last_container", "image_config", "image_manifest"
    )):
        return "UNKNOWN"
    if d["first_container"] != d["last_container"] or d["app_id"] != "fictional-controller":
        return "IDENTITY_DRIFT"
    try:
        times = [datetime.fromisoformat(d[k]) for k in (
            "first_read", "image_read", "last_read"
        )]
        if any(t.utcoffset() != timedelta(0) for t in times):
            return "UNKNOWN"
        if not (times[0] <= times[1] <= times[2]):
            return "TEMPORAL_DRIFT"
        if times[2] - times[0] > timedelta(seconds=120):
            return "UNKNOWN"
    except (ValueError, TypeError, AttributeError):
        return "UNKNOWN"
    if d["app_state"] != "RUNNING":
        return "CONFIGURATION_DRIFT"
    return "SYNTHETIC_CONSISTENCY_NOT_RELEASE_APPROVAL"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--emit", type=Path, help="write a synthetic fixture only")
    mode.add_argument("--validate", type=Path, help="validate only a synthetic fixture")
    args = p.parse_args()
    if args.emit:
        # Never gather host information or environment variables.
        args.emit.write_text(json.dumps(fixture(), sort_keys=True) + "\n", encoding="utf-8")
        print("SYNTHETIC_FIXTURE_EMITTED_NOT_NATIVE")
        return 0
    try:
        data = args.validate.read_bytes()
        if len(data) > 16384:
            raise ValueError("too large")
        item = json.loads(data)
        result = classify(item)
    except (ValueError, OSError, UnicodeError):
        result = "UNKNOWN"
    print(result)
    return 0 if result == "SYNTHETIC_CONSISTENCY_NOT_RELEASE_APPROVAL" else 2


if __name__ == "__main__":
    sys.exit(main())

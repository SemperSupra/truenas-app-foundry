#!/usr/bin/env python3
"""Public-only GARM T6 source preflight; never runs a guest or contacts a NAS."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

SCHEMA = "public-garm-disposable-t6-source-gate/v1"
HARNESS = Path("tools/rdte/vendor/truenas-kvm/scripts/gha_kvm_truenas_rdte.sh")
PROBE = Path("tools/rdte/vendor/truenas-kvm/scripts/truenas_middleware_garm_f0_f5_probe.py")
PATTERN = re.compile(r"^ghcr[.]io/sempersupra/garm-appliance@sha256:[0-9a-f]{64}$")
HARNESS_IMAGE_PATTERN = re.compile(r'\{"name": "rdte-t6-garm", "image": "([^"]+)"\}')


def assess(root: Path, candidate: dict) -> dict:
    problems = []
    app = (candidate.get("appliance") or {}) if isinstance(candidate, dict) else {}
    image = app.get("reference")
    if not isinstance(image, str) or not PATTERN.fullmatch(image):
        problems.append("PINNED_GARM_IMAGE_MISSING_OR_INVALID")
    source = root / HARNESS
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
        problems.append("PINNED_T6_HARNESS_MISSING")
    found = HARNESS_IMAGE_PATTERN.findall(text)
    declared_image = found[0] if len(found) == 1 else None
    if declared_image is None or not PATTERN.fullmatch(declared_image):
        problems.append("GARM_T6_IMAGE_METADATA_MISSING_OR_AMBIGUOUS")
    elif isinstance(image, str) and PATTERN.fullmatch(image) and declared_image != image:
        problems.append("GARM_T6_IMAGE_SOURCE_DRIFT")
    # T6 advertises this selector but the actual product client must exist.
    if 'elif [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]' not in text:
        problems.append("GARM_T6_SELECTOR_NOT_BOUND")
    if not (root / PROBE).is_file():
        problems.append("NATIVE_GARM_F0F5_PROBE_NOT_PRESENT")
    if '--foundry-control-dir' not in text or '--foundry-commit' not in text:
        problems.append("T6_SOURCE_CONTROL_ARGUMENT_MISSING")
    return {
        "schema": SCHEMA,
        "classification": "SOURCE_BLOCKED" if problems else "SOURCE_PREREQUISITES_PRESENT_NOT_NATIVE",
        "blockers": sorted(set(problems)),
        "candidate_image": image if isinstance(image, str) and PATTERN.fullmatch(image) else None,
        "harness_declared_image": declared_image,
        "required_probe": str(PROBE),
        "probe_exists": (root / PROBE).is_file(),
        "native_guest_executed": False,
        "release_authority": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        data = args.candidate.read_bytes()
        if len(data) > 32768:
            raise ValueError("candidate too large")
        candidate = json.loads(data)
        result = assess(args.root, candidate)
    except (OSError, ValueError, UnicodeError):
        result = {
            "schema": SCHEMA, "classification": "SOURCE_BLOCKED",
            "blockers": ["SOURCE_INPUT_UNVERIFIED"], "native_guest_executed": False,
            "release_authority": False,
        }
    # Never include raw files, credentials, or execution endpoints.
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(result["classification"])
    return 0 if result["classification"] == "SOURCE_PREREQUISITES_PRESENT_NOT_NATIVE" else 2


if __name__ == "__main__":
    sys.exit(main())

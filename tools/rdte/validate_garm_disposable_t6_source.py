#!/usr/bin/env python3
"""Public-only GARM T6 source preflight; never runs a guest or contacts a NAS."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import sys

SCHEMA = "public-garm-disposable-t6-source-gate/v1"
HARNESS = Path("tools/rdte/vendor/truenas-kvm/scripts/gha_kvm_truenas_rdte.sh")
PROBE = Path("tools/rdte/vendor/truenas-kvm/scripts/truenas_middleware_garm_f0_f5_probe.py")
PATTERN = re.compile(r"^ghcr[.]io/sempersupra/garm-appliance@sha256:[0-9a-f]{64}$")
HARNESS_IMAGE_PATTERN = re.compile(r'\{"name": "rdte-t6-garm", "image": "([^"]+)"\}')
GARM_ROW = re.compile(
    r'\{"name": "rdte-t6-garm", "image": "([^"]+)"\}\n[ \t]+'
    r'if os\.environ\.get\("R_RUNG"\) == "t6" and '
    r'os\.environ\.get\("R_T6_PRODUCT"\) == "(garm|garm-controller-f0f5)"'
)
LEGACY_SHARED_ROW = re.compile(
    r'\{"name": "rdte-t6-garm", "image": "([^"]+)"\}\n[ \t]+'
    r'if os\.environ\.get\("R_RUNG"\) == "t6" and '
    r'os\.environ\.get\("R_T6_PRODUCT"\) in \{"garm", "garm-controller-f0f5"\}'
)
LEGACY_IMAGE = "ghcr.io/sempersupra/garm-appliance@sha256:1af67841ddd4589e3798dcda8be49230565c849d07ab57fd05899432dcdabca9"


SOURCE_SHA = re.compile(r"^[0-9a-f]{40}$")
PIN_FIELDS = {
    "EXPECTED_IMAGE": "reference",
    "EXPECTED_CONTROLLER_SOURCE": "controller_source",
    "EXPECTED_PROVIDER_SOURCE": "truenas_provider_source",
}
SELECTOR_BRANCH = re.compile(
    r'(?m)^[ \t]*elif \[\[ "\$T6_PRODUCT" == "garm-controller-f0f5" \]\]; then[ \t]*\n'
)


def exact_probe_pins(path: Path, appliance: dict) -> bool:
    """Static literal binding only; never import or execute the probe."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SyntaxError, ValueError):
        return False
    values = {name: [] for name in PIN_FIELDS}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in values:
                    values[target.id].append(
                        node.value.value if isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str) else None
                    )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in values:
                values[node.target.id].append(None)
    return all(values[name] == [appliance.get(field)] and values[name][0] is not None
               for name, field in PIN_FIELDS.items())


def dedicated_host_preflight(text: str) -> bool:
    """Recognize the explicit vendor selector's own host prerequisite branch."""
    for match in SELECTOR_BRANCH.finditer(text):
        rest = text[match.end():]
        boundary = re.search(r"(?m)^[ \t]*(?:elif\b|else\b|fi\b)", rest)
        body = rest[:boundary.start()] if boundary else rest
        if ('-f "$SCRIPT_DIR/truenas_middleware_garm_f0_f5_probe.py"' in body
                and "command -v openssl" in body
                and "fail_evidence" in body):
            return True
    return False


def assess(root: Path, candidate: dict) -> dict:
    problems = []
    raw_app = candidate.get("appliance") if isinstance(candidate, dict) else None
    app = raw_app if isinstance(raw_app, dict) else {}
    image = app.get("reference")
    if not isinstance(image, str) or not PATTERN.fullmatch(image):
        problems.append("PINNED_GARM_IMAGE_MISSING_OR_INVALID")
    if any(not isinstance(app.get(key), str) or not SOURCE_SHA.fullmatch(app[key])
           for key in ("controller_source", "truenas_provider_source")):
        problems.append("PINNED_GARM_SOURCE_TUPLE_MISSING_OR_INVALID")
    source = root / HARNESS
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
        problems.append("PINNED_T6_HARNESS_MISSING")
    found = HARNESS_IMAGE_PATTERN.findall(text)
    rows = GARM_ROW.findall(text)
    shared = LEGACY_SHARED_ROW.findall(text)
    declared_image = None
    legacy_image = None
    if len(found) == 2 and len(rows) == 2 and {selector for _, selector in rows} == {"garm", "garm-controller-f0f5"} and not shared:
        by_selector = {selector: ref for ref, selector in rows}
        declared_image = by_selector["garm-controller-f0f5"]
        legacy_image = by_selector["garm"]
        if legacy_image != LEGACY_IMAGE:
            problems.append("LEGACY_GARM_T6_IMAGE_DRIFT")
    elif len(found) == 1 and len(shared) == 1 and not rows:
        declared_image = legacy_image = shared[0]
        problems.append("GARM_T6_IMAGE_SELECTOR_NOT_ISOLATED")
    if declared_image is None or not PATTERN.fullmatch(declared_image):
        problems.append("GARM_T6_IMAGE_METADATA_MISSING_OR_AMBIGUOUS")
    elif isinstance(image, str) and PATTERN.fullmatch(image) and declared_image != image:
        problems.append("GARM_T6_IMAGE_SOURCE_DRIFT")
    # T6 advertises this selector but the actual product client must exist.
    if 'elif [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]' not in text:
        problems.append("GARM_T6_SELECTOR_NOT_BOUND")
    probe_exists = (root / PROBE).is_file()
    pins_match = probe_exists and exact_probe_pins(root / PROBE, app)
    host_preflight = dedicated_host_preflight(text)
    if not probe_exists:
        problems.append("NATIVE_GARM_F0F5_PROBE_NOT_PRESENT")
    elif not pins_match:
        problems.append("NATIVE_GARM_F0F5_PROBE_SOURCE_TUPLE_UNVERIFIED")
    if not host_preflight:
        problems.append("GARM_F0F5_DEDICATED_HOST_PREFLIGHT_MISSING")
    if '--foundry-control-dir' not in text or '--foundry-commit' not in text:
        problems.append("T6_SOURCE_CONTROL_ARGUMENT_MISSING")
    return {
        "schema": SCHEMA,
        "classification": "SOURCE_BLOCKED" if problems else "SOURCE_PREREQUISITES_PRESENT_NOT_NATIVE",
        "blockers": sorted(set(problems)),
        "candidate_image": image if isinstance(image, str) and PATTERN.fullmatch(image) else None,
        "harness_declared_image": declared_image,
        "legacy_garm_declared_image": legacy_image,
        "required_probe": str(PROBE),
        "probe_exists": probe_exists,
        "probe_literal_source_tuple_matches": pins_match,
        "dedicated_host_preflight_present": host_preflight,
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

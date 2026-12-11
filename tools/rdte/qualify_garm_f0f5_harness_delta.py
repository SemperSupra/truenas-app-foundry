#!/usr/bin/env python3
"""Source-only qualification of the proposed two-site GARM integration delta.

No execution of the harness or probe. The candidate exists only in temporary
test storage; no native request, registration, manifest or promotion is made.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from tools.rdte.validate_garm_disposable_t6_source import (
    HARNESS, PROBE, LEGACY_IMAGE, assess,
)

BASE_BLOB = "aee419c4a97829da4d2d7e833aa070d943b2f66e"
PROBE_BLOB = "0e0320d05fd0ec1799ddf69c09f9a454320e3026"
CANDIDATE_BLOB = "7c777ec47043f5b430bb5674537f4798ce9a7f16"
NEW_IMAGE = "ghcr.io/sempersupra/garm-appliance@sha256:422d1e14ca7477dc043d0e40d2bdf3bddde8041eadee88d8fa7526632d74ae95"
COND = 'if os.environ.get("R_RUNG") == "t6" and os.environ.get("R_T6_PRODUCT")'
OLD_ROW = (
    '      else {"name": "rdte-t6-garm", "image": "' + LEGACY_IMAGE + '"}\n'
    '      ' + COND + ' in {"garm", "garm-controller-f0f5"}\n'
)
NEW_ROWS = (
    '      else {"name": "rdte-t6-garm", "image": "' + NEW_IMAGE + '"}\n'
    '      ' + COND + ' == "garm-controller-f0f5"\n'
    '      else {"name": "rdte-t6-garm", "image": "' + LEGACY_IMAGE + '"}\n'
    '      ' + COND + ' == "garm"\n'
)
PREFLIGHT_ANCHOR = (
    '    elif [[ "$T6_PRODUCT" == "garm" ]]; then\n'
    '      [[ -f "$SCRIPT_DIR/truenas_middleware_garm_t6_probe.py" ]] ||\n'
    '        fail_evidence HARNESS_FAILURE preflight "missing TrueNAS T6 GARM control client"\n'
)
PREFLIGHT_DELTA = (
    '    elif [[ "$T6_PRODUCT" == "garm-controller-f0f5" ]]; then\n'
    '      [[ -f "$SCRIPT_DIR/truenas_middleware_garm_f0_f5_probe.py" ]] ||\n'
    '        fail_evidence HARNESS_FAILURE preflight "missing TrueNAS GARM F0-F5 control client"\n'
    '      command -v openssl >/dev/null 2>&1 || fail_evidence ENVIRONMENT_FAILURE preflight "missing prerequisite: openssl"\n'
)
SELECTORS = (
    "litellm", "wow-sidecar", "garm", "garm-controller-f0f5",
    "garm-provider-g2", "garm-provider-g3", "garm-provider-g4",
    "garm-provider-g5", "garm-provider-container-pre-b4", "official-catalog",
    "foliorelay", "minecraft-paper", "collage-native-paper",
    "minecraft-vanilla-263", "unknown",
)


def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("unverified or ambiguous integration anchor")
    return text.replace(old, new, 1)


def candidate_text(base):
    if git_blob(base.encode()) != BASE_BLOB:
        raise ValueError("source-vendor blob drift")
    out = replace_once(base, OLD_ROW, NEW_ROWS)
    return replace_once(out, PREFLIGHT_ANCHOR, PREFLIGHT_DELTA + PREFLIGHT_ANCHOR)


def get_dict_value(node, key):
    found = [v for k, v in zip(node.keys, node.values)
             if isinstance(k, ast.Constant) and k.value == key]
    if len(found) != 1:
        raise ValueError("missing or ambiguous receipt dictionary key")
    return found[0]


def app_expression(text):
    blocks = text.split("  python3 - <<'PY'\n")
    matching = [b.split("\nPY\n", 1)[0] for b in blocks[1:]
                if b.startswith("import json, os, pathlib\n") and '"requested_shape": {' in b]
    if len(matching) != 1:
        raise ValueError("receipt source anchor drift")
    tree = ast.parse(matching[0])
    payloads = [n.value for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "payload" for t in n.targets)]
    if len(payloads) != 1:
        raise ValueError("ambiguous receipt payload")
    return get_dict_value(get_dict_value(payloads[0], "requested_shape"), "app")


def evaluate_app(expr, rung, selector):
    """Interpret only the small AST vocabulary in the pinned app expression."""
    env = {"R_RUNG": rung, "R_T6_PRODUCT": selector}

    def value(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Dict):
            return {value(k): value(v) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.List):
            return [value(v) for v in node.elts]
        if isinstance(node, ast.Set):
            return {value(v) for v in node.elts}
        if isinstance(node, ast.Name) and node.id == "foliorelay_images":
            return ["fixture-a", "fixture-b"]
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "os.environ.get" and len(node.args) == 1 and not node.keywords:
            return env.get(value(node.args[0]))
        if isinstance(node, ast.IfExp):
            return value(node.body if value(node.test) else node.orelse)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
            return all(value(v) for v in node.values)
        if isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1:
            left, right = value(node.left), value(node.comparators[0])
            if isinstance(node.ops[0], ast.Eq):
                return left == right
            if isinstance(node.ops[0], ast.In):
                return left in right
        raise ValueError("unrecognized expression syntax")

    return value(expr)

def verify(root, probe, candidate):
    base_bytes = (root / HARNESS).read_bytes()
    probe_bytes = probe.read_bytes()
    candidate_bytes = candidate.read_bytes()
    if [git_blob(v) for v in (base_bytes, probe_bytes, candidate_bytes)] != [BASE_BLOB, PROBE_BLOB, CANDIDATE_BLOB]:
        raise ValueError("exact integration source mismatch")
    base = base_bytes.decode()
    new = candidate_text(base)
    reverse = replace_once(new, NEW_ROWS, OLD_ROW)
    reverse = replace_once(reverse, PREFLIGHT_DELTA + PREFLIGHT_ANCHOR, PREFLIGHT_ANCHOR)
    if reverse.encode() != base_bytes:
        raise ValueError("unexpected delta outside the two source sites")
    old_expr, new_expr = app_expression(base), app_expression(new)
    comparisons, changed = 0, []
    for rung in ("t0", "t1", "t2", "t3", "t4", "t5", "t6"):
        for selector in SELECTORS:
            before = evaluate_app(old_expr, rung, selector)
            after = evaluate_app(new_expr, rung, selector)
            comparisons += 1
            if (rung, selector) == ("t6", "garm-controller-f0f5"):
                assert before == {"name": "rdte-t6-garm", "image": LEGACY_IMAGE}
                assert after == {"name": "rdte-t6-garm", "image": NEW_IMAGE}
                changed.append([rung, selector])
            else:
                assert before == after, (rung, selector)
    with tempfile.TemporaryDirectory() as td:
        staged = Path(td)
        (staged / HARNESS).parent.mkdir(parents=True)
        (staged / HARNESS).write_text(new, encoding="utf-8")
        (staged / PROBE).write_bytes(probe_bytes)
        # Syntax inspection only, never execute the candidate or its probes.
        subprocess.run(["bash", "-n", str(staged / HARNESS)], check=True)
        verdict = assess(staged, json.loads(candidate_bytes))
        assert verdict["classification"] == "SOURCE_PREREQUISITES_PRESENT_NOT_NATIVE", verdict["blockers"]
        assert verdict["native_guest_executed"] is False
        assert verdict["release_authority"] is False
        assert verdict["legacy_garm_declared_image"] == LEGACY_IMAGE
        assert verdict["harness_declared_image"] == NEW_IMAGE
    assert (root / HARNESS).read_bytes() == base_bytes
    return {
        "classification": "SOURCE_DELTA_VERIFIED_NOT_ADMITTED",
        "base_git_blob": BASE_BLOB, "probe_git_blob": PROBE_BLOB,
        "candidate_git_blob": CANDIDATE_BLOB,
        "proposed_harness_git_blob": git_blob(new.encode()),
        "proposed_harness_sha256": hashlib.sha256(new.encode()).hexdigest(),
        "requested_app_comparisons": comparisons,
        "changed_subjects": changed,
        "unchanged_subjects": comparisons - len(changed),
        "exact_two_site_reversal": True,
        "bash_syntax_valid": True,
        "staged_source_gate": verdict,
        "original_vendor_unchanged": True,
        "native_guest_executed": False,
        "release_authority": False,
        "shared_provider_registered": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    receipt = verify(a.root, a.probe, a.candidate)
    a.out.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
    print(receipt["classification"], receipt["requested_app_comparisons"],
          "comparisons,", receipt["unchanged_subjects"], "unchanged")


if __name__ == "__main__":
    main()

"""Check producer and replay agreement for absent, mixed and mismatched UUIDs."""
import ast
from itertools import product
from pathlib import Path
from textwrap import dedent

from verify_clone_log import verify
from test_verify_clone_log import OBS


def producer():
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/disposable-mirror-clones.yml").read_text(encoding="utf-8")
    start = workflow.index("          def check_pair")
    end = workflow.index("          import sys,json,ssl,hashlib,socket", start)
    tree = ast.parse(dedent(workflow[start:end]))
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise ValueError("unexpected producer structure")
    scope = {}
    exec(compile(tree, "pair_producer", "exec"), scope)
    return scope["check_pair"]


def run():
    check_pair = producer()
    passed = refused = 0
    for x, y in product(("", "a", "b", "A", "B", "other"), repeat=2):
        a = dict(assigned="a", serial="a", reported=x, pool="1", cert="x")
        b = dict(assigned="b", serial="b", reported=y, pool="2", cert="y")
        valid = x.lower() in ("", "a") and y.lower() in ("", "b")
        try:
            result = check_pair(a, b)
        except ValueError as exc:
            if valid or str(exc) != "uuid_mismatch":
                raise
            refused += 1
            continue
        if not valid:
            raise AssertionError("accepted mismatch")
        rows = OBS.copy()
        for i, flag in ((5, bool(x)), (14, bool(y))):
            for j in (i, i + 2):
                rows[j] = rows[j].replace("False", str(flag))
        rows[19] = "reported distinct " + str(bool(x and y and x != y))
        rows[22] = "pair evidence " + str(result)
        replay = verify(rows)
        if replay["guest_uuid_verified"] != bool(x and y) or replay["export_authorized"]:
            raise AssertionError("unexpected classification")
        passed += 1
    if (passed, refused) != (9, 27):
        raise AssertionError("incomplete matrix")
    print("9 accepted and 27 refused")


if __name__ == "__main__":
    run()

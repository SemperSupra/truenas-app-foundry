#!/usr/bin/env python3
"""Public CI safety checks: expensive native guest must be explicit, not default."""
from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github/workflows/qualify-public-auth-effect-25107.yml"
OPT_IN = "if: ${{ contains(github.event.head_commit.message, '[native-t2]') }}"


def jobs():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "\n  public-stock-truenas-t2:\n" in source
    assert "\n  public-provider-witness:\n" in source
    native = source.split("\n  public-stock-truenas-t2:\n", 1)[1]
    native = native.split("\n  public-provider-witness:\n", 1)[0]
    return source, native


class PublicCISafetyTests(unittest.TestCase):
    def test_native_requires_explicit_commit_marker(self):
        source, native = jobs()
        self.assertIn(OPT_IN, native)
        self.assertNotIn("!contains(github.event.head_commit.message", native)
        self.assertNotIn("if: always()", native.split("name:", 1)[0])
        self.assertNotIn("push:", native.split("name:", 1)[0])

    def test_guest_runs_under_serial_heavyweight_concurrency(self):
        _, native = jobs()
        self.assertIn("group: foundry-native-truenas-heavyweight", native)
        self.assertIn("cancel-in-progress: false", native)
        self.assertIn("--target-version 25.10.7 --rung t2", native)
        self.assertIn("test -c /dev/kvm", native)

    def test_readonly_checkout_and_no_private_checkout(self):
        source, _ = jobs()
        checkouts = re.findall(r"^\s*- uses: actions/checkout@([0-9a-f]{40})", source, re.M)
        self.assertEqual(len(checkouts), 4, "every job has exactly one pinned checkout")
        self.assertEqual(source.count("persist-credentials: false"), len(checkouts))
        self.assertIn("permissions:\n  contents: read", source)
        self.assertNotIn("secrets.", source)
        self.assertNotRegex(source, r"repository:\s*\S+private\b")

    def test_push_is_restricted_to_source_and_workflow(self):
        source, _ = jobs()
        push = source.split("on:\n  push:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("paths:", push)
        self.assertIn("public-causal-witness/*.go", push)
        self.assertIn("public-auth-effect/*.py", push)
        self.assertNotIn("*.md", push)

    def test_receipt_paths_use_owned_runner_temp(self):
        source, _ = jobs()
        self.assertEqual(source.count("path: ${{ runner.temp }}/"), 4)
        self.assertNotRegex(source, r"(?m)^\s+path: /tmp/")
        self.assertEqual(source.count("if-no-files-found: warn"), 4)

    def test_no_default_native_authorization_in_test_commit(self):
        source, native = jobs()
        self.assertIn("[native-t2]", native)
        self.assertIn("public-stock-truenas-t2:", source)
        self.assertNotIn("cancel-in-progress: true", native)


if __name__ == "__main__":
    unittest.main()

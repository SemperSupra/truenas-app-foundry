"""Non-actuating tests of the exact one-shot guest preflight function."""
import pathlib
import subprocess
import unittest

SOURCE = pathlib.Path(__file__).with_name("observe.sh").read_text(encoding="utf-8")
START = SOURCE.index("check_nonserving() {\n")
END = SOURCE.index("\n}\n", START) + 3
GUARD = SOURCE[START:END]
MOCKS = r"""
set -Eeuo pipefail
swapon() { printf '%s' "$SWAP_VALUE"; return "$SWAP_RC"; }
systemctl() { printf '%s' "$SMB_VALUE"; return "$SMB_RC"; }
command() {
    if [[ "$1" == -v && "$2" == veracrypt ]]; then return "$VC_RC"; fi
    builtin command "$@"
}
"""


class PreflightTests(unittest.TestCase):
    def run_guard(self, **changes):
        env = dict(SWAP_VALUE="", SWAP_RC="0", SMB_VALUE="inactive", SMB_RC="0", VC_RC="1")
        env.update(changes)
        result = subprocess.run(["/bin/bash", "-c", MOCKS + GUARD + "\ncheck_nonserving\nprintf 'REACHED'"],
                                env=env, capture_output=True, text=True, timeout=5)
        return result

    def test_exact_inactive_and_empty_swap_pass(self):
        r = self.run_guard()
        self.assertEqual((r.returncode, r.stdout), (0, "REACHED"))

    def test_swap_active_refused(self):
        r = self.run_guard(SWAP_VALUE="synthetic-swap")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("REACHED", r.stdout)

    def test_swap_query_failure_refused_even_empty(self):
        r = self.run_guard(SWAP_RC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("REACHED", r.stdout)

    def test_noninactive_or_missing_service_state_refused(self):
        for state in ("active", "activating", "deactivating", "failed", "", "unknown"):
            with self.subTest(state=state):
                r = self.run_guard(SMB_VALUE=state)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("REACHED", r.stdout)

    def test_service_query_failure_refused_even_inactive(self):
        r = self.run_guard(SMB_RC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("REACHED", r.stdout)

    def test_prohibited_package_present_refused(self):
        r = self.run_guard(VC_RC="0")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("REACHED", r.stdout)


if __name__ == "__main__":
    unittest.main()

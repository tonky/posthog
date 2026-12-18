"""Unit tests for per-target verdict emission in showcase/scripts/run_parallel_unittest.py."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUNNER = SCRIPTS / "run_parallel_unittest.py"


class RunParallelUnittestVerdictsTest(unittest.TestCase):
    def _run(self, cwd: Path, *targets: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(RUNNER), *targets],
            cwd=cwd,
            capture_output=True,
            text=True,
        )

    def test_emits_passed_skipped_unobserved_and_failed_verdicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "test_pass.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            (root / "test_skip.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    @unittest.skip('nope')\n    def test_s(self): pass\n",
                encoding="utf-8",
            )
            (root / "test_empty.py").write_text("import unittest\n", encoding="utf-8")
            (root / "test_fail.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    def test_bad(self): self.fail('boom')\n",
                encoding="utf-8",
            )

            # Multi-target passing + skipped (rc=0)
            res = self._run(root, "test_pass.py", "test_skip.py")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("PASSED test_pass.py::unittest", res.stdout)
            self.assertIn("SKIPPED test_skip.py::unittest", res.stdout)
            self.assertNotIn("PASSED test_skip.py", res.stdout)

            # Zero-test file must never emit PASSED (Python 3.12+ exits 5; older Python exits 0)
            res_empty = self._run(root, "test_pass.py", "test_empty.py")
            self.assertIn("PASSED test_pass.py::unittest", res_empty.stdout)
            self.assertNotIn("PASSED test_empty.py", res_empty.stdout)

            # Single-target in-process pass
            res1 = self._run(root, "test_pass.py")
            self.assertEqual(res1.returncode, 0, res1.stderr)
            self.assertIn("PASSED test_pass.py::unittest", res1.stdout)

            # Multi-target with failure (rc=1)
            res_fail = self._run(root, "test_pass.py", "test_fail.py")
            self.assertEqual(res_fail.returncode, 1)
            self.assertIn("PASSED test_pass.py::unittest", res_fail.stdout)
            self.assertIn("FAILED test_fail.py::unittest", res_fail.stdout)


if __name__ == "__main__":
    unittest.main()

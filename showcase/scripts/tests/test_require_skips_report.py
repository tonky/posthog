"""Regression guard for FP13: single-target Jest trace invocations require ENACT_SKIPS_FILE."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


def _extract_single_target_jest_trace_blocks(text: str) -> list[str]:
    """Return every single-target `enact trace run ... -t ... -- ... --reporters=$reporter` block."""
    blocks: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if "trace run" in lines[i] and "--attribution" not in lines[i]:
            chunk = [lines[i]]
            while lines[i].rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
                chunk.append(lines[i])
            joined = "\n".join(chunk)
            if re.search(r"(?:^|\s)-t\s", joined) and "--reporters=$reporter" in joined:
                blocks.append(joined)
        i += 1
    return blocks


class RequireSkipsReportGuardTest(unittest.TestCase):
    def test_posthog_onboard_single_target_jest_traces_pass_require_skips_report(self) -> None:
        for script_name, expected_count in (
            ("run_nodejs_tests.sh", 2),
            ("run_frontend_tests.sh", 1),
        ):
            text = (SCRIPTS_DIR / script_name).read_text(encoding="utf-8")
            blocks = _extract_single_target_jest_trace_blocks(text)
            self.assertEqual(
                len(blocks),
                expected_count,
                f"{script_name}: expected {expected_count} single-target Jest trace block(s), got {len(blocks)}",
            )
            for idx, block in enumerate(blocks, 1):
                self.assertIn(
                    "--require-skips-report",
                    block,
                    f"{script_name} trace block #{idx} attaches skips reporter without --require-skips-report",
                )


if __name__ == "__main__":
    unittest.main()

"""Unit tests for time-bounded frontend Jest auto-trace admission (`run_frontend_tests.sh`).

Proves:
1. Under `ENACT_RECORD=auto`, `ENACT_AUTO_TRACE_BUDGET_SEC` stops serial tracing
   once elapsed wall time exceeds the deadline, and immediately runs all remaining
   targets in the fast batched Jest pass (full suite coverage, zero dropped files).
2. Deterministic rotation (`ENACT_AUTO_TRACE_ROTATION_SEED` / `GITHUB_RUN_NUMBER`)
   fairly rotates which unrecorded targets are traced first across runs without
   dropping any target from execution.
3. Explicit `ENACT_RECORD=every` ignores the auto-trace wall-time budget and
   traces every requested target.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUNNER_SH = SCRIPTS / "run_frontend_tests.sh"


class FrontendTraceBudgetTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        (self.repo / "showcase/scripts").mkdir(parents=True)
        self.runner = self.repo / "showcase/scripts/run_frontend_tests.sh"
        self.runner.write_text(RUNNER_SH.read_text(encoding="utf-8"), encoding="utf-8")
        self.runner.chmod(0o755)

        self.bin_dir = self.repo / "fake-bin"
        self.bin_dir.mkdir()
        self.calls_log = self.repo / "fe-calls.log"

        realpath_bin = self.bin_dir / "realpath"
        realpath_bin.write_text('#!/usr/bin/env bash\necho "${!#}"\n', encoding="utf-8")
        realpath_bin.chmod(0o755)

        jest_bin = self.bin_dir / "jest"
        jest_bin.write_text(
            "#!/usr/bin/env bash\n"
            'targets_dump=""\n'
            'if [ -n "${ENACT_JEST_TARGETS_FILE:-}" ] && [ -f "$ENACT_JEST_TARGETS_FILE" ]; then\n'
            '  targets_dump=$(tr "\\n" "," < "$ENACT_JEST_TARGETS_FILE")\n'
            "fi\n"
            f'echo "JEST:$* | FILTER_TARGETS=$targets_dump" >> "{self.calls_log}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        jest_bin.chmod(0o755)

        self.fake_enact = self.repo / "fake-enact"
        self.fake_enact.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "TRACE:$*" >> "{self.calls_log}"\n'
            'if [ -n "${FAKE_TRACE_SLEEP_SEC:-}" ]; then sleep "$FAKE_TRACE_SLEEP_SEC"; fi\n'
            'while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
            '[ "$#" -gt 0 ] && shift\n'
            'exec "$@"\n',
            encoding="utf-8",
        )
        self.fake_enact.chmod(0o755)

        recorders_dir = self.repo / "recorders/js"
        recorders_dir.mkdir(parents=True)
        (recorders_dir / "jest-attribution.cjs").write_text("", encoding="utf-8")

        self.targets = [f"frontend/src/t_{i}.test.tsx" for i in range(6)]
        for rel in self.targets:
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text("test()\n", encoding="utf-8")
        self.wanted = self.repo / "wanted.txt"
        self.wanted.write_text("\n".join(self.targets) + "\n", encoding="utf-8")
        self.fp_dir = self.repo / "fp"
        self.fp_dir.mkdir()

    def _base_env(self) -> dict[str, str]:
        env = {
            **os.environ,
            "PATH": f"{self.bin_dir}:{os.environ['PATH']}",
            "ENACT_EXE": str(self.fake_enact),
            "ENACT_RECORDERS_DIR": str(self.repo / "recorders"),
            "ENACT_FOOTPRINT_DIR": str(self.fp_dir),
            "ENACT_FOOTPRINT_TARGETS": str(self.wanted),
            "ENACT_FRONTEND_FORCE_TRACE": "Linux",
            "ENACT_MAX_AUTO_TRACE_FILES": "40",
        }
        env.pop("GITHUB_RUN_NUMBER", None)
        env.pop("ENACT_AUTO_TRACE_ROTATION_SEED", None)
        env.pop("ENACT_AUTO_TRACE_BUDGET_SEC", None)
        env.pop("FAKE_TRACE_SLEEP_SEC", None)
        return env

    def _parse_calls(self) -> tuple[list[str], list[str]]:
        lines = self.calls_log.read_text(encoding="utf-8").splitlines()
        traced: list[str] = []
        batched: list[str] = []
        for line in lines:
            if line.startswith("TRACE:"):
                # Extract -t <test>
                parts = line.split()
                idx = parts.index("-t")
                traced.append(parts[idx + 1])
            elif line.startswith("JEST:") and "--maxWorkers=3" in line:
                raw = line.split("FILTER_TARGETS=", 1)[1]
                batched.extend(t for t in raw.split(",") if t)
        return traced, batched

    def test_wall_time_budget_stops_serial_tracing_and_batches_rest(self) -> None:
        env = {
            **self._base_env(),
            "ENACT_RECORD": "auto",
            "ENACT_AUTO_TRACE_BUDGET_SEC": "1",
            "FAKE_TRACE_SLEEP_SEC": "1.1",
        }
        proc = subprocess.run(
            ["bash", str(self.runner), f"@{self.wanted}"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        traced, batched = self._parse_calls()
        self.assertEqual(traced, ["frontend/src/t_0.test.tsx"], f"expected only 1 traced file, got {traced}")
        self.assertEqual(batched, self.targets[1:], f"expected remaining 5 files in batched pass, got {batched}")
        self.assertEqual(sorted(traced + batched), sorted(self.targets))
        self.assertIn("auto-trace wall-time budget (1s) reached after 1 file(s)", proc.stdout)

    def test_deterministic_rotation_varies_traced_prefix_fairly(self) -> None:
        env = {
            **self._base_env(),
            "ENACT_RECORD": "auto",
            "ENACT_MAX_AUTO_TRACE_FILES": "2",
            "ENACT_AUTO_TRACE_BUDGET_SEC": "25",
            "GITHUB_RUN_NUMBER": "2",
        }
        subprocess.run(
            ["bash", str(self.runner), f"@{self.wanted}"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        traced, batched = self._parse_calls()
        # Offset 2 % 6 == 2 -> traces t_2 and t_3, batches t_4, t_5, t_0, t_1.
        self.assertEqual(traced, ["frontend/src/t_2.test.tsx", "frontend/src/t_3.test.tsx"])
        self.assertEqual(
            batched,
            [
                "frontend/src/t_4.test.tsx",
                "frontend/src/t_5.test.tsx",
                "frontend/src/t_0.test.tsx",
                "frontend/src/t_1.test.tsx",
            ],
        )
        self.assertEqual(sorted(traced + batched), sorted(self.targets))

    def test_explicit_record_every_ignores_auto_trace_budget(self) -> None:
        # Use 3 targets with 0.4s sleep and 1s budget: total > 1s, yet ENACT_RECORD=every traces all 3.
        subset = self.targets[:3]
        subset_file = self.repo / "subset.txt"
        subset_file.write_text("\n".join(subset) + "\n", encoding="utf-8")
        env = {
            **self._base_env(),
            "ENACT_FOOTPRINT_TARGETS": str(subset_file),
            "ENACT_RECORD": "every",
            "ENACT_AUTO_TRACE_BUDGET_SEC": "1",
            "FAKE_TRACE_SLEEP_SEC": "0.6",
        }
        subprocess.run(
            ["bash", str(self.runner), f"@{subset_file}"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        traced, batched = self._parse_calls()
        self.assertEqual(traced, subset)
        self.assertEqual(batched, [])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest


def _load_module():
    script = Path(__file__).resolve().parent.parent / "run_sharded_pytest.py"
    spec = importlib.util.spec_from_file_location("run_sharded_pytest", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_sharded_pytest"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _load_module()


def _passed_node(sec: float = 0.5, **extra) -> dict:
    call = {"outcome": "passed", "seconds": sec, "attempts": 1}
    call.update(extra)
    return {
        "setup": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
        "call": call,
        "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
    }


class TestExtractCleanTargetMs(unittest.TestCase):
    def test_usage_report_with_ordinary_skips_emits_target_ms(self) -> None:
        tests: dict[str, dict] = {}
        for i in range(191):
            tests[f"posthog/tasks/test/test_usage_report.py::test_pass_{i}"] = _passed_node(0.5)
        # Setup-skipped (@pytest.mark.skip)
        tests["posthog/tasks/test/test_usage_report.py::test_skip_setup"] = {
            "setup": {"outcome": "skipped", "seconds": 0.01, "attempts": 1, "had_non_passing": True},
            "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
        }
        # Call-skipped (pytest.skip())
        tests["posthog/tasks/test/test_usage_report.py::test_skip_call"] = {
            "setup": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
            "call": {"outcome": "skipped", "seconds": 0.02, "attempts": 1, "had_non_passing": True},
            "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
        }
        report = {"schema": 1, "exit_code": 0, "run_id": "run-1", "tests": tests}
        res = MOD.extract_clean_target_ms(report, ".", expected_run_id="run-1")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0][0], "posthog/tasks/test/test_usage_report.py")
        self.assertGreater(res[0][1], 95000)

    def test_all_skipped_file_excluded(self) -> None:
        report = {
            "schema": 1,
            "exit_code": 0,
            "run_id": "run-1",
            "tests": {
                "posthog/test/test_all_skipped.py::test_a": {
                    "setup": {"outcome": "skipped", "seconds": 0.01, "attempts": 1},
                    "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
                },
            },
        }
        self.assertEqual(MOD.extract_clean_target_ms(report, ".", expected_run_id="run-1"), [])

    def test_wasxfail_attempts_and_failure_excluded(self) -> None:
        report = {
            "schema": 1,
            "exit_code": 0,
            "run_id": "run-1",
            "tests": {
                "posthog/test/test_xfail.py::test_ok": _passed_node(0.5),
                "posthog/test/test_xfail.py::test_x": _passed_node(0.2, wasxfail="reason"),
                "posthog/test/test_retry.py::test_ok": _passed_node(0.5),
                "posthog/test/test_retry.py::test_r": _passed_node(0.2, attempts=2),
                "posthog/test/test_fail.py::test_ok": _passed_node(0.5),
                "posthog/test/test_fail.py::test_f": {
                    "setup": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
                    "call": {"outcome": "failed", "seconds": 0.2, "attempts": 1},
                    "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
                },
            },
        }
        self.assertEqual(MOD.extract_clean_target_ms(report, ".", expected_run_id="run-1"), [])


if __name__ == "__main__":
    unittest.main()

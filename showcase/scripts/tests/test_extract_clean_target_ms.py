from __future__ import annotations

import concurrent.futures
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock


def _load_module():
    script = Path(__file__).resolve().parent.parent / "run_sharded_pytest.py"
    spec = importlib.util.spec_from_file_location("run_sharded_pytest", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_sharded_pytest"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_timings_plugin():
    plugin = Path(__file__).resolve().parents[2] / "pytest_plugins" / "pytest_timings.py"
    spec = importlib.util.spec_from_file_location("pytest_timings_test_ref", plugin)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pytest_timings_test_ref"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _load_module()
PLUGIN = _load_timings_plugin()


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


class TestTimingsPathIsolation(unittest.TestCase):
    def test_runner_and_plugin_agree_on_timings_filename(self) -> None:
        cases = [
            (1, "products", "", "timings-shard-1-products.json"),
            (1, "", "", "timings-shard-1.json"),
            (2, "products", "abc123def456", "timings-shard-2-products-abc123def456.json"),
            (1, "", "run-1", "timings-shard-1-run-1.json"),
            (1, "products", " ../bad/id:1 ", "timings-shard-1-products-bad_id_1.json"),
            (1, "products", "../..", "timings-shard-1-products.json"),
        ]
        for shard, group, run_id, expected in cases:
            with self.subTest(shard=shard, group=group, run_id=run_id):
                self.assertEqual(MOD._timings_filename(shard, group, run_id), expected)
                self.assertEqual(PLUGIN._timings_filename(shard, group, run_id), expected)

    def test_concurrent_same_group_shard_emit_only_own_markers_and_clean_up(self) -> None:
        suites = [
            ("py_cdp", "products/cdp/backend/tests/test_cdp.py", 1.25),
            ("py_posthog_ai", "products/posthog_ai/backend/tests/test_ai.py", 2.50),
        ]
        start_barrier = threading.Barrier(len(suites))
        finish_barrier = threading.Barrier(len(suites))
        seen_paths: dict[str, Path] = {}
        seen_run_ids: dict[str, str] = {}
        lock = threading.Lock()
        tls = threading.local()
        orig_stdout = sys.stdout

        class _ThreadLocalStdout:
            def write(self, s: str) -> int:
                return getattr(tls, "buf", orig_stdout).write(s)

            def flush(self) -> None:
                getattr(tls, "buf", orig_stdout).flush()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            results_dir.mkdir()

            def run_suite(component: str, test_file: str, call_sec: float) -> str:
                buf = io.StringIO()
                tls.buf = buf

                def fake_run(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                    start_barrier.wait(timeout=5)
                    run_id = env["ENACT_TIMINGS_RUN_ID"]
                    tname = PLUGIN._timings_filename(
                        int(env["ENACT_SHARD_INDEX"]),
                        env["ENACT_PYTEST_GROUP"],
                        run_id,
                    )
                    tpath = Path(env["ENACT_REPLAY_RESULTS"]) / tname
                    report = {
                        "schema": 1,
                        "shard": 1,
                        "run_id": run_id,
                        "exit_code": 0,
                        "tests": {f"{test_file}::test_ok": _passed_node(call_sec)},
                    }
                    PLUGIN._atomic_write_json(tpath, report)
                    with lock:
                        seen_paths[component] = tpath
                        seen_run_ids[component] = run_id
                    finish_barrier.wait(timeout=5)
                    return 0

                try:
                    rc = MOD.execute_planned_runs(
                        [MOD.PlannedRun(group="products", directory=".", args=(test_file,))],
                        root=root,
                        base_env={
                            "ENACT_COMPONENT": component,
                            "ENACT_JOB": "test",
                            "ENACT_SHARD_INDEX": "1",
                            "ENACT_REPLAY_RESULTS": str(results_dir),
                        },
                        plugins=[],
                        left_out=[],
                        reuse_db_arg=[],
                        services_active=False,
                        tz_ld_preload="",
                        product_endpoint="",
                        xdist_workers=0,
                        run_cmd_fn=fake_run,
                    )
                finally:
                    tls.buf = orig_stdout
                self.assertEqual(rc, 0)
                return buf.getvalue()

            with mock.patch.object(sys, "stdout", _ThreadLocalStdout()):
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(suites)) as pool:
                    futs = {
                        component: pool.submit(run_suite, component, test_file, call_sec)
                        for component, test_file, call_sec in suites
                    }
                    outputs = {comp: fut.result() for comp, fut in futs.items()}

            self.assertEqual(len(set(seen_paths.values())), 2)
            self.assertEqual(len(set(seen_run_ids.values())), 2)
            cdp_lines = [ln for ln in outputs["py_cdp"].splitlines() if ln.startswith(MOD.TARGET_TIMING_PREFIX)]
            ai_lines = [ln for ln in outputs["py_posthog_ai"].splitlines() if ln.startswith(MOD.TARGET_TIMING_PREFIX)]
            self.assertEqual(cdp_lines, [f"{MOD.TARGET_TIMING_PREFIX}products/cdp/backend/tests/test_cdp.py\t1270"])
            self.assertEqual(ai_lines, [f"{MOD.TARGET_TIMING_PREFIX}products/posthog_ai/backend/tests/test_ai.py\t2520"])
            self.assertEqual(list(results_dir.glob("timings-*.json")), [])

    def test_parallel_worker_paths_isolated_and_expected_run_id_defends(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            results_dir.mkdir()
            worker_paths: list[Path] = []
            lock = threading.Lock()
            barrier = threading.Barrier(2)

            def fake_run(cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                run_id = env["ENACT_TIMINGS_RUN_ID"]
                tpath = Path(env["ENACT_REPLAY_RESULTS"]) / PLUGIN._timings_filename(
                    int(env["ENACT_SHARD_INDEX"]),
                    env["ENACT_PYTEST_GROUP"],
                    run_id,
                )
                with lock:
                    worker_paths.append(tpath)
                test_file = next(tok for tok in cmd if tok.endswith(".py"))
                rid = run_id if test_file == "test_a.py" else "wrong-run-id"
                PLUGIN._atomic_write_json(
                    tpath,
                    {"schema": 1, "shard": 1, "run_id": rid, "exit_code": 0, "tests": {f"{test_file}::test_1": _passed_node(1.0)}},
                )
                barrier.wait(timeout=5)
                return 0

            cache_path = root / "cache.json"
            cache_path.write_text(json.dumps({"test_a.py": 5000, "test_b.py": 5000}), encoding="utf-8")
            buf = io.StringIO()
            with mock.patch.object(sys, "stdout", buf):
                rc = MOD.execute_planned_runs(
                    [MOD.PlannedRun(group="products", directory=".", args=("test_a.py", "test_b.py"))],
                    root=root,
                    base_env={
                        "ENACT_SHARD_INDEX": "1",
                        "ENACT_REPLAY_RESULTS": str(results_dir),
                        "ENACT_PYTEST_TIMINGS_CACHE": str(cache_path),
                    },
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    xdist_workers=2,
                    run_cmd_fn=fake_run,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(set(worker_paths)), 2)
            marker_lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith(MOD.TARGET_TIMING_PREFIX)]
            self.assertEqual(marker_lines, [f"{MOD.TARGET_TIMING_PREFIX}test_a.py\t1020"])
            self.assertEqual(list(results_dir.glob("timings-*.json")), [])

    def test_failed_suite_reads_own_timings_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            results_dir.mkdir()

            def fake_run(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                run_id = env["ENACT_TIMINGS_RUN_ID"]
                tpath = Path(env["ENACT_REPLAY_RESULTS"]) / PLUGIN._timings_filename(
                    int(env["ENACT_SHARD_INDEX"]),
                    env["ENACT_PYTEST_GROUP"],
                    run_id,
                )
                PLUGIN._atomic_write_json(
                    tpath,
                    {
                        "schema": 1,
                        "shard": 1,
                        "run_id": run_id,
                        "exit_code": 1,
                        "tests": {
                            "products/cdp/backend/tests/test_cdp.py::test_fail": {
                                "setup": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
                                "call": {
                                    "outcome": "failed",
                                    "seconds": 0.2,
                                    "attempts": 1,
                                    "had_non_passing": True,
                                    "error": "E boom",
                                },
                                "teardown": {"outcome": "passed", "seconds": 0.01, "attempts": 1},
                            }
                        },
                    },
                )
                return 1

            err_buf = io.StringIO()
            with mock.patch.object(sys, "stderr", err_buf):
                rc = MOD.execute_planned_runs(
                    [MOD.PlannedRun(group="products", directory=".", args=("products/cdp/backend/tests/test_cdp.py",))],
                    root=root,
                    base_env={
                        "ENACT_COMPONENT": "py_cdp",
                        "ENACT_JOB": "test",
                        "ENACT_SHARD_INDEX": "1",
                        "ENACT_REPLAY_RESULTS": str(results_dir),
                    },
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    xdist_workers=0,
                    run_cmd_fn=fake_run,
                )
            self.assertEqual(rc, 1)
            self.assertIn("test_cdp.py::test_fail", err_buf.getvalue())
            self.assertEqual(list(results_dir.glob("timings-*.json")), [])

    def test_plugin_sessionfinish_scopes_timings_and_keeps_durations_shared(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            results_dir = Path(td)
            run_id = "0123456789abcdef0123456789abcdef"
            fake_session = type("Session", (), {"config": object()})()
            with mock.patch.dict(
                os.environ,
                {
                    "ENACT_REPLAY_RESULTS": str(results_dir),
                    "ENACT_SHARD_INDEX": "1",
                    "ENACT_PYTEST_GROUP": "products",
                    "ENACT_TIMINGS_RUN_ID": run_id,
                },
                clear=False,
            ):
                PLUGIN._group = "products"
                PLUGIN._report.clear()
                PLUGIN._report.update({"schema": 1, "shard": 1, "tests": {"test_p.py::test_one": _passed_node(0.5)}})
                PLUGIN.pytest_sessionfinish(fake_session, 0)

            expected_timings = results_dir / f"timings-shard-1-products-{run_id}.json"
            self.assertTrue(expected_timings.is_file())
            self.assertFalse((results_dir / "timings-shard-1-products.json").exists())
            saved = json.loads(expected_timings.read_text(encoding="utf-8"))
            self.assertEqual(saved["run_id"], run_id)
            self.assertTrue((results_dir / "durations-shard-1-products.json").is_file())


if __name__ == "__main__":
    unittest.main()

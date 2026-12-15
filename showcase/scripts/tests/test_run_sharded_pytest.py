"""Unit tests for run_sharded_pytest.py orchestration."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
PLUGINS = Path(__file__).resolve().parents[2] / "pytest_plugins"
sys.path.insert(0, str(SCRIPTS))

import run_sharded_pytest as rsp  # noqa: E402


class TargetResolutionTest(unittest.TestCase):
    def test_positional_args(self) -> None:
        self.assertEqual(
            rsp.resolve_targets(["posthog/test_a.py", "posthog/test_b.py"], {}, "1"),
            ["posthog/test_a.py", "posthog/test_b.py"],
        )

    def test_at_argfile_and_txt_file_and_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "targets.txt"
            f.write_text("\nposthog/test_a.py\n   \nproducts/alpha/test_b.py\n", encoding="utf-8")

            self.assertEqual(
                rsp.resolve_targets([f"@{f}"], {}, "1"),
                ["posthog/test_a.py", "products/alpha/test_b.py"],
            )
            self.assertEqual(
                rsp.resolve_targets([str(f)], {}, "1"),
                ["posthog/test_a.py", "products/alpha/test_b.py"],
            )
            self.assertEqual(
                rsp.resolve_targets([], {"ENACT_TARGETS_FILE": str(f)}, "1"),
                ["posthog/test_a.py", "products/alpha/test_b.py"],
            )
            # Empty `@` arg falls back to ENACT_TARGETS_FILE
            self.assertEqual(
                rsp.resolve_targets(["@"], {"ENACT_TARGETS_FILE": str(f)}, "1"),
                ["posthog/test_a.py", "products/alpha/test_b.py"],
            )

    def test_rejects_missing_or_empty_targets(self) -> None:
        with self.assertRaises(rsp.TargetResolutionError):
            rsp.resolve_targets([], {}, "1")
        with self.assertRaises(rsp.TargetResolutionError):
            rsp.resolve_targets(["@"], {}, "1")
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty.txt"
            empty.write_text("   \n\n", encoding="utf-8")
            with self.assertRaises(rsp.TargetResolutionError):
                rsp.resolve_targets([f"@{empty}"], {}, "1")
            with self.assertRaises(rsp.TargetResolutionError):
                rsp.resolve_targets([str(empty)], {}, "1")
            with self.assertRaises(rsp.TargetResolutionError):
                rsp.resolve_targets([], {"ENACT_TARGETS_FILE": str(empty)}, "1")


class MacosTargetFilteringTest(unittest.TestCase):
    def test_linux_keeps_all_targets(self) -> None:
        targets = [rsp.MACOS_CHDB_EXCLUDED[0], "posthog/test_a.py"]
        kept, left_out, dropped = rsp.filter_macos_targets(targets, Path("/repo"), "Linux")
        self.assertEqual(kept, targets)
        self.assertEqual(left_out, [])
        self.assertEqual(dropped, [])

    def test_darwin_drops_direct_files_and_adds_ignore_for_parent_dirs(self) -> None:
        ex0, ex1 = rsp.MACOS_CHDB_EXCLUDED
        kept, left_out, dropped = rsp.filter_macos_targets(
            [f"{ex0}::TestSummary", "products/web_analytics/dags", "-k", "fast"],
            Path("/repo"),
            "Darwin",
        )
        self.assertEqual(kept, ["products/web_analytics/dags", "-k", "fast"])
        self.assertEqual(dropped, [f"{ex0}::TestSummary"])
        self.assertEqual(left_out, [f"--ignore=/repo/{ex1}"])

    def test_darwin_dot_target_ignores_all_excluded(self) -> None:
        kept, left_out, dropped = rsp.filter_macos_targets(["."], Path("/repo"), "Darwin")
        self.assertEqual(kept, ["."])
        self.assertEqual(dropped, [])
        self.assertEqual(left_out, [f"--ignore=/repo/{p}" for p in rsp.MACOS_CHDB_EXCLUDED])


class ShardExecutionAndExitCodesTest(unittest.TestCase):
    def test_parse_planned_runs_and_endpoint_rewrite(self) -> None:
        plan_text = (
            "core\t.\tposthog/test_a.py\n"
            "alpha\tproducts/alpha\t-m 'not slow' backend/tests/test_x.py\n"
        )
        runs = rsp.parse_planned_runs(plan_text)
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0], rsp.PlannedRun("core", ".", ("posthog/test_a.py",)))
        self.assertEqual(
            runs[1],
            rsp.PlannedRun("alpha", "products/alpha", ("-m", "not slow", "backend/tests/test_x.py")),
        )
        self.assertEqual(rsp.product_object_storage_endpoint("http://localhost:19000"), "http://localhost.:19000")
        self.assertEqual(rsp.product_object_storage_endpoint("http://127.0.0.1:19000"), "")

    def test_build_pytest_command_variants(self) -> None:
        plugins = ["-p", "pytest_timings"]
        core_cmd = rsp.build_pytest_command(
            rsp.PlannedRun("core", ".", ("posthog/test_a.py",)),
            plugins=plugins,
            left_out=[],
            reuse_db_arg=["--reuse-db"],
        )
        self.assertIn("python", core_cmd)
        self.assertIn("-m", core_cmd)
        self.assertIn("pytest", core_cmd)
        self.assertIn("--reuse-db", core_cmd)

        prod_cmd = rsp.build_pytest_command(
            rsp.PlannedRun("alpha", "products/alpha", ("backend/test_x.py",)),
            plugins=plugins,
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertIn("--directory", prod_cmd)
        self.assertIn("products/alpha", prod_cmd)

        sig_cmd = rsp.build_pytest_command(
            rsp.PlannedRun("signals", "products/signals", ("backend/test_s.py",)),
            plugins=plugins,
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertIn(rsp.SIGNALS_PRELOAD_SNIPPET, sig_cmd)

    def test_execute_planned_runs_exit_codes_and_ch_cleanup(self) -> None:
        runs = [
            rsp.PlannedRun("alpha", "products/alpha", ("backend/test_a.py",)),
            rsp.PlannedRun("beta", "products/beta", ("backend/test_b.py",)),
            rsp.PlannedRun("gamma", "products/gamma", ("backend/test_c.py",)),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = root / "baseline.json"
            baseline.write_text('{"events": []}', encoding="utf-8")

            # Case 1: first fails (1), second collects none (5), third passes (0) -> overall 5 + CH cleanup called
            invoked: list[tuple[list[str], str, str | None]] = []
            codes = iter([1, 5, 0])

            def fake_run(cmd, _cwd, env):
                if "cleanup-clickhouse" in cmd:
                    invoked.append((cmd, "cleanup", None))
                    return 0
                invoked.append((cmd, env["ENACT_PYTEST_GROUP"], env.get("OBJECT_STORAGE_ENDPOINT")))
                return next(codes)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={
                        "CLICKHOUSE_DATABASE": "posthog_test_w1",
                        "ENVE_SERVICE_CLICKHOUSE_PORT": "8123",
                        "ENACT_CH_MAT_BASELINE_FILE": str(baseline),
                    },
                    plugins=["-p", "pytest_timings"],
                    left_out=[],
                    reuse_db_arg=["--reuse-db"],
                    services_active=True,
                    tz_ld_preload="",
                    product_endpoint="http://localhost.:19000",
                    run_cmd_fn=fake_run,
                )
            self.assertEqual(rc, 5)
            self.assertIn("collected no tests", stderr.getvalue())
            groups = [g for _, g, _ in invoked]
            self.assertEqual(groups, ["alpha", "cleanup", "beta", "cleanup", "gamma", "cleanup"])
            self.assertEqual(invoked[0][2], "http://localhost.:19000")

            # Case 2: fatal exit code (2) aborts immediately without running beta/gamma
            ran_groups: list[str] = []

            def fatal_run(cmd, _cwd, env):
                if "cleanup-clickhouse" in cmd:
                    return 0
                ran_groups.append(env["ENACT_PYTEST_GROUP"])
                return 2

            rc_fatal = rsp.execute_planned_runs(
                runs,
                root=root,
                base_env={},
                plugins=[],
                left_out=[],
                reuse_db_arg=[],
                services_active=False,
                tz_ld_preload="",
                product_endpoint="",
                run_cmd_fn=fatal_run,
            )
            self.assertEqual(rc_fatal, 2)
            self.assertEqual(ran_groups, ["alpha"])

    def test_provision_worker_databases_invokes_entrypoint_and_merges_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env: dict[str, str] = {"ENACT_COMPONENT": "base", "ENACT_JOB": "test"}
            captured_cmd: list[str] = []

            def fake_provision(cmd: list[str], _cwd: Path, _env) -> subprocess.CompletedProcess[str]:
                captured_cmd.extend(cmd)
                out_json = Path(cmd[3])
                out_json.write_text(
                    json.dumps(
                        {
                            "ENACT_WORKER_ID": "base_test_3",
                            "PYTEST_XDIST_WORKER": "base_test_3",
                            "CLICKHOUSE_DATABASE": "posthog_test_base_test_3",
                            "DATABASE_URL": "postgres://posthog:posthog@127.0.0.1:5432/test_posthog_base_test_3",
                        }
                    ),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(cmd, 0)

            worker_id = rsp.provision_worker_databases(root, env, "3", provision_runner=fake_provision)
            self.assertEqual(worker_id, "base_test_3")
            self.assertEqual(captured_cmd[2], "--provision-db")
            self.assertEqual(captured_cmd[4], "3")
            self.assertEqual(env["CLICKHOUSE_DATABASE"], "posthog_test_base_test_3")
            self.assertEqual(env["PYTEST_XDIST_WORKER"], "base_test_3")

    def test_core_case_deselect_only_when_markdown_safety_targeted(self) -> None:
        node_id = (
            "--deselect=posthog/helpers/test_markdown_safety.py::"
            "TestStripExternalLinks::test_non_posthog_urls_defanged_9_leading_bracket_run"
        )
        targeted = rsp.build_pytest_command(
            rsp.PlannedRun("core", ".", ["posthog/helpers/test_markdown_safety.py"]),
            plugins=[],
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertIn(node_id, targeted)
        other = rsp.build_pytest_command(
            rsp.PlannedRun("core", ".", ["posthog/api/test/test_user.py"]),
            plugins=[],
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertNotIn(node_id, other)
        mixed_dir_and_file = rsp.build_pytest_command(
            rsp.PlannedRun("core", ".", ["posthog/helpers", "ee/clickhouse/test/test_error.py"]),
            plugins=[],
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertIn(node_id, mixed_dir_and_file)
        whole_suite = rsp.build_pytest_command(
            rsp.PlannedRun("core", ".", []),
            plugins=[],
            left_out=[],
            reuse_db_arg=[],
        )
        self.assertIn(node_id, whole_suite)

    def test_clamp_stack_rlimit_lowers_unlimited_and_oversized_only(self) -> None:
        import resource

        calls: list[tuple[int, tuple[int, int]]] = []
        eight_mib = 8 * 1024 * 1024

        # Unlimited soft & hard -> clamp soft to 8 MiB, keep hard unlimited.
        res = rsp.clamp_stack_rlimit(
            eight_mib,
            getrlimit_fn=lambda _: (resource.RLIM_INFINITY, resource.RLIM_INFINITY),
            setrlimit_fn=lambda r, v: calls.append((r, v)),
        )
        self.assertEqual(res, (resource.RLIM_INFINITY, eight_mib))
        self.assertEqual(calls, [(resource.RLIMIT_STACK, (eight_mib, resource.RLIM_INFINITY))])

        # Oversized soft (16 MiB) -> clamp soft to 8 MiB, keep hard.
        calls.clear()
        res = rsp.clamp_stack_rlimit(
            eight_mib,
            getrlimit_fn=lambda _: (16 * 1024 * 1024, 64 * 1024 * 1024),
            setrlimit_fn=lambda r, v: calls.append((r, v)),
        )
        self.assertEqual(res, (16 * 1024 * 1024, eight_mib))
        self.assertEqual(calls, [(resource.RLIMIT_STACK, (eight_mib, 64 * 1024 * 1024))])

        # Standard 8 MiB soft -> no-op.
        calls.clear()
        res = rsp.clamp_stack_rlimit(
            eight_mib,
            getrlimit_fn=lambda _: (eight_mib, resource.RLIM_INFINITY),
            setrlimit_fn=lambda r, v: calls.append((r, v)),
        )
        self.assertIsNone(res)
        self.assertEqual(calls, [])

    def test_execute_planned_runs_exit5_disposition_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def _run_with_disposition(
                runs: list[rsp.PlannedRun],
                outcomes: dict[str, tuple[int, dict[str, object] | None]],
            ) -> tuple[int, str, str]:
                def fake_run(_cmd, _cwd, env):
                    group = env["ENACT_PYTEST_GROUP"]
                    rc, payload = outcomes[group]
                    if payload is not None:
                        Path(env["ENACT_PYTEST_DISPOSITION_FILE"]).write_text(
                            json.dumps(payload), encoding="utf-8"
                        )
                    return rc

                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    rc = rsp.execute_planned_runs(
                        runs,
                        root=root,
                        base_env={},
                        plugins=["-p", "pytest_empty_operand_guard"],
                        left_out=[],
                        reuse_db_arg=[],
                        services_active=False,
                        tz_ld_preload="",
                        product_endpoint="",
                        run_cmd_fn=fake_run,
                    )
                return rc, stdout.getvalue(), stderr.getvalue()

            # 1. All-excluded vendor-credential groups (#91 batch_exports 31/31 + batch_exports_temporal 33/33)
            #    return 0 with explicit expected-exclusion log lines.
            rc, out, err = _run_with_disposition(
                [
                    rsp.PlannedRun("batch_exports", "products/batch_exports", ("backend/tests/api/test_sf.py",)),
                    rsp.PlannedRun("batch_exports_temporal", "products/batch_exports", ("backend/tests/temporal/test_sf.py",)),
                ],
                {
                    "batch_exports": (
                        5,
                        {
                            "schema": 1,
                            "group": "batch_exports",
                            "disposition": "expected_all_deselected",
                            "collected": 31,
                            "selected": 0,
                            "deselected": 31,
                            "expected_deselected": 31,
                            "unexplained_deselected": 0,
                            "reasons": {"marker:requires_vendor_credentials": 31},
                            "testsfailed": 0,
                        },
                    ),
                    "batch_exports_temporal": (
                        5,
                        {
                            "schema": 1,
                            "group": "batch_exports_temporal",
                            "disposition": "expected_all_deselected",
                            "collected": 33,
                            "selected": 0,
                            "deselected": 33,
                            "expected_deselected": 33,
                            "unexplained_deselected": 0,
                            "reasons": {"marker:requires_vendor_credentials": 33},
                            "testsfailed": 0,
                        },
                    ),
                },
            )
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn(
                "expected CI exclusion (collected=31, selected=0, deselected=31, reasons=marker:requires_vendor_credentials=31)",
                out,
            )
            self.assertIn(
                "expected CI exclusion (collected=33, selected=0, deselected=33, reasons=marker:requires_vendor_credentials=33)",
                out,
            )

            # 2. Mixed group (#90 shard 5/16: 9 eligible + 101 deselected) preserves normal pass/fail.
            mixed_payload = {
                "schema": 1,
                "group": "batch_exports_temporal",
                "disposition": "execute",
                "collected": 110,
                "selected": 9,
                "deselected": 101,
                "expected_deselected": 101,
                "unexplained_deselected": 0,
                "reasons": {"marker:requires_vendor_credentials": 101},
                "testsfailed": 0,
            }
            rc_pass, _, _ = _run_with_disposition(
                [rsp.PlannedRun("batch_exports_temporal", "products/batch_exports", ("backend/tests/temporal/test_m.py",))],
                {"batch_exports_temporal": (0, mixed_payload)},
            )
            self.assertEqual(rc_pass, 0)
            rc_fail, _, _ = _run_with_disposition(
                [rsp.PlannedRun("batch_exports_temporal", "products/batch_exports", ("backend/tests/temporal/test_m.py",))],
                {"batch_exports_temporal": (1, mixed_payload)},
            )
            self.assertEqual(rc_fail, 1)

            # 3. Truly empty selector (collected=0, deselected=0) fails closed with exit 5.
            rc_empty, _, err_empty = _run_with_disposition(
                [rsp.PlannedRun("batch_exports", "products/batch_exports", ("backend/tests/test_empty.py",))],
                {
                    "batch_exports": (
                        5,
                        {
                            "schema": 1,
                            "group": "batch_exports",
                            "disposition": "empty_collection",
                            "collected": 0,
                            "selected": 0,
                            "deselected": 0,
                            "expected_deselected": 0,
                            "unexplained_deselected": 0,
                            "reasons": {},
                            "testsfailed": 0,
                        },
                    )
                },
            )
            self.assertEqual(rc_empty, 5)
            self.assertIn("collected no tests", err_empty)
            self.assertIn("disposition=empty_collection", err_empty)

            # 4. Unexplained deselection (e.g. non-marker filter) fails closed with exit 5.
            rc_unexp, _, err_unexp = _run_with_disposition(
                [rsp.PlannedRun("batch_exports", "products/batch_exports", ("backend/tests/test_k.py",))],
                {
                    "batch_exports": (
                        5,
                        {
                            "schema": 1,
                            "group": "batch_exports",
                            "disposition": "unexplained_deselection",
                            "collected": 10,
                            "selected": 0,
                            "deselected": 10,
                            "expected_deselected": 0,
                            "unexplained_deselected": 10,
                            "reasons": {},
                            "testsfailed": 0,
                        },
                    )
                },
            )
            self.assertEqual(rc_unexp, 5)
            self.assertIn("unexplained=10", err_unexp)

            # 5. Missing disposition file or group mismatch fails closed with exit 5.
            rc_missing, _, _ = _run_with_disposition(
                [rsp.PlannedRun("batch_exports", "products/batch_exports", ("backend/tests/test_x.py",))],
                {"batch_exports": (5, None)},
            )
            self.assertEqual(rc_missing, 5)
            rc_mismatch, _, _ = _run_with_disposition(
                [rsp.PlannedRun("batch_exports", "products/batch_exports", ("backend/tests/test_x.py",))],
                {
                    "batch_exports": (
                        5,
                        {
                            "schema": 1,
                            "group": "other_group",
                            "disposition": "expected_all_deselected",
                            "collected": 5,
                            "selected": 0,
                            "deselected": 5,
                            "expected_deselected": 5,
                            "unexplained_deselected": 0,
                            "reasons": {"marker:requires_vendor_credentials": 5},
                            "testsfailed": 0,
                        },
                    )
                },
            )
            self.assertEqual(rc_mismatch, 5)


class PythonpathRecorderResolutionTest(unittest.TestCase):
    def test_overlay_plugins_precede_engine_recorders_dir_for_single_source_footprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            overlay_plugins = root / "showcase" / "pytest_plugins"
            overlay_plugins.mkdir(parents=True)
            (overlay_plugins / "pytest_empty_operand_guard.py").write_text("# overlay guard\n", encoding="utf-8")

            recorders_py = Path(tmp) / "recorders" / "py"
            recorders_py.mkdir(parents=True)
            (recorders_py / "pytest_footprint.py").write_text("# engine recorder\n", encoding="utf-8")
            (recorders_py / "pytest_empty_operand_guard.py").write_text("# generic engine guard\n", encoding="utf-8")

            pp = rsp.build_pythonpath(
                root,
                {
                    "ENACT_RECORDERS_DIR": str(Path(tmp) / "recorders"),
                    "PYTHONPATH": "/existing/path",
                },
            )
            self.assertEqual(pp.split(":"), [str(overlay_plugins), str(recorders_py), "/existing/path"])

            # Fallback to ENACT_FOOTPRINT_CORE parent when ENACT_RECORDERS_DIR is unset.
            core_dir = Path(tmp) / "core_cache" / "python"
            core_dir.mkdir(parents=True)
            (core_dir / "enact_footprint.py").write_text("# core\n", encoding="utf-8")
            (core_dir / "pytest_footprint.py").write_text("# engine recorder\n", encoding="utf-8")
            pp_core = rsp.build_pythonpath(
                root,
                {"ENACT_FOOTPRINT_CORE": str(core_dir / "enact_footprint.py")},
            )
            self.assertEqual(pp_core.split(":"), [str(overlay_plugins), str(core_dir)])


class TargetMsBridgeTest(unittest.TestCase):
    def test_clean_passing_files_emit_exact_enact_target_ms_lines(self) -> None:
        report = {
            "schema": 1,
            "shard": 4,
            "exit_code": 0,
            "tests": {
                "backend/tests/test_accept.py::TestAccept::test_one": {
                    "setup": {"seconds": 0.25, "outcome": "passed"},
                    "call": {"seconds": 1.20, "outcome": "passed"},
                    "teardown": {"seconds": 0.05, "outcome": "passed"},
                },
                "backend/tests/test_accept.py::TestAccept::test_two": {
                    "setup": {"seconds": 0.10, "outcome": "passed"},
                    "call": {"seconds": 0.40, "outcome": "passed"},
                    "teardown": {"seconds": 0.00, "outcome": "passed"},
                },
                "backend/tests/test_fast.py::test_quick": {
                    "setup": {"seconds": 0.0001, "outcome": "passed"},
                    "call": {"seconds": 0.0002, "outcome": "passed"},
                    "teardown": {"seconds": 0.0, "outcome": "passed"},
                },
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "timings-shard-4-warehouse_suggestions.json"
            original = json.dumps(report, sort_keys=True) + "\n"
            path.write_text(original, encoding="utf-8")

            emitted: list[str] = []
            count = rsp.emit_clean_target_ms(path, "products/warehouse_suggestions", write_fn=emitted.append)
            self.assertEqual(count, 2)
            self.assertEqual(
                emitted,
                [
                    "__ENACT_TARGET_MS__\tproducts/warehouse_suggestions/backend/tests/test_accept.py\t2000",
                    "__ENACT_TARGET_MS__\tproducts/warehouse_suggestions/backend/tests/test_fast.py\t1",
                ],
            )
            # Every emitted line conforms strictly to enact-runner's parse_prefixed_timing_line contract.
            for line in emitted:
                self.assertTrue(line.startswith("__ENACT_TARGET_MS__\t"))
                target, ms_str = line[len("__ENACT_TARGET_MS__\t") :].rsplit("\t", 1)
                self.assertFalse(target.startswith("./"))
                self.assertGreater(int(ms_str), 0)
            # Timings artifact is strictly read-only.
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_dirty_skipped_xfailed_errored_and_partial_fail_files_emit_nothing(self) -> None:
        report = {
            "schema": 1,
            "shard": 1,
            "exit_code": 0,
            "tests": {
                # Clean passing file (must be emitted)
                "posthog/api/test_clean.py::test_ok": {
                    "setup": {"seconds": 0.1, "outcome": "passed"},
                    "call": {"seconds": 0.9, "outcome": "passed"},
                    "teardown": {"seconds": 0.0, "outcome": "passed"},
                },
                # Skipped after timed fixture setup (050-sol control)
                "posthog/api/test_skipped.py::test_skips_after_timed_setup": {
                    "setup": {"seconds": 0.02, "outcome": "skipped"},
                    "teardown": {"seconds": 0.001, "outcome": "passed"},
                },
                # Xfailed (pytest reports outcome="skipped" on call)
                "posthog/api/test_xfailed.py::test_expected_fail": {
                    "setup": {"seconds": 0.01, "outcome": "passed"},
                    "call": {"seconds": 0.50, "outcome": "skipped"},
                    "teardown": {"seconds": 0.01, "outcome": "passed"},
                },
                # Failed test
                "posthog/api/test_failed.py::test_boom": {
                    "setup": {"seconds": 0.05, "outcome": "passed"},
                    "call": {"seconds": 1.25, "outcome": "failed"},
                    "teardown": {"seconds": 0.01, "outcome": "passed"},
                },
                # Setup error
                "posthog/api/test_errored.py::test_err": {
                    "setup": {"seconds": 0.30, "outcome": "failed"},
                    "teardown": {"seconds": 0.01, "outcome": "passed"},
                },
                # Partial-fail file (one passing node, one failing node)
                "posthog/api/test_partial.py::test_pass": {
                    "setup": {"seconds": 0.05, "outcome": "passed"},
                    "call": {"seconds": 0.45, "outcome": "passed"},
                    "teardown": {"seconds": 0.01, "outcome": "passed"},
                },
                "posthog/api/test_partial.py::test_fail": {
                    "setup": {"seconds": 0.05, "outcome": "passed"},
                    "call": {"seconds": 0.45, "outcome": "failed"},
                    "teardown": {"seconds": 0.01, "outcome": "passed"},
                },
                # Rerun node
                "posthog/api/test_rerun.py::test_flaky": {
                    "setup": {"seconds": 0.05, "outcome": "passed"},
                    "call": {"seconds": 0.80, "outcome": "rerun"},
                },
            },
        }
        self.assertEqual(
            rsp.extract_clean_target_ms(report, "."),
            [("posthog/api/test_clean.py", 1000)],
        )
        # Non-zero exit_code in report emits nothing.
        self.assertEqual(rsp.extract_clean_target_ms({**report, "exit_code": 1}, "."), [])

    def test_execute_planned_runs_bridges_timings_without_altering_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "pytest"
            results.mkdir(parents=True)

            runs = [
                rsp.PlannedRun(group="exports", directory="products/exports", args=("backend/tests/test_a.py",)),
                rsp.PlannedRun(group="signals", directory="products/signals", args=("backend/tests/test_b.py",)),
                rsp.PlannedRun(group="missing", directory="products/missing", args=("backend/tests/test_c.py",)),
            ]

            def fake_runner(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                grp = env["ENACT_PYTEST_GROUP"]
                if grp == "exports":
                    (results / "timings-shard-2-exports.json").write_text(
                        json.dumps(
                            {
                                "schema": 1,
                                "shard": 2,
                                "run_id": env["ENACT_TIMINGS_RUN_ID"],
                                "exit_code": 0,
                                "tests": {
                                    "backend/tests/test_a.py::test_ok": {
                                        "setup": {"seconds": 0.2, "outcome": "passed"},
                                        "call": {"seconds": 1.3, "outcome": "passed"},
                                        "teardown": {"seconds": 0.0, "outcome": "passed"},
                                    }
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    return 0
                if grp == "signals":
                    # Non-zero exit must NOT emit timing markers even if timings file exists.
                    (results / "timings-shard-2-signals.json").write_text(
                        json.dumps(
                            {
                                "schema": 1,
                                "shard": 2,
                                "run_id": env["ENACT_TIMINGS_RUN_ID"],
                                "exit_code": 0,
                                "tests": {
                                    "backend/tests/test_b.py::test_ok": {
                                        "call": {"seconds": 2.0, "outcome": "passed"},
                                    }
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    return 1
                # Missing timings file on exit 0 must not crash or alter exit code.
                return 0

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={"ENACT_SHARD_INDEX": "2", "ENACT_REPLAY_RESULTS": str(results)},
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=fake_runner,
                )
            self.assertEqual(rc, 1)
            marker_lines = [line for line in buf.getvalue().splitlines() if line.startswith("__ENACT_TARGET_MS__\t")]
            self.assertEqual(
                marker_lines,
                ["__ENACT_TARGET_MS__\tproducts/exports/backend/tests/test_a.py\t1500"],
            )

    def test_recorder_to_bridge_e2e_excludes_retried_and_wasxfail_preserves_clean(self) -> None:
        """End-to-end recorder -> bridge test using the real pytest_timings.py hooks (217-sol)."""
        plugin_path = PLUGINS / "pytest_timings.py"
        spec = importlib.util.spec_from_file_location("pytest_timings_e2e_test", plugin_path)
        assert spec is not None and spec.loader is not None
        recorder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recorder)

        def make_report(
            nodeid: str,
            when: str,
            outcome: str,
            duration: float,
            *,
            wasxfail: str | None = None,
        ) -> types.SimpleNamespace:
            ns = types.SimpleNamespace(nodeid=nodeid, when=when, outcome=outcome, duration=duration)
            if wasxfail is not None:
                ns.wasxfail = wasxfail
            return ns

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "pytest"
            results.mkdir(parents=True)

            runs = [
                rsp.PlannedRun(
                    group="user_access",
                    directory="products/user_access",
                    args=(
                        "backend/tests/test_clean_pbt.py",
                        "backend/tests/test_user_access_control_pbt.py",
                        "backend/tests/test_xpass.py",
                        "backend/tests/test_xpass_empty.py",
                    ),
                ),
            ]

            def real_hook_runner(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                with mock.patch.dict(os.environ, env, clear=False):
                    session = types.SimpleNamespace(items=[1, 2, 3, 4])
                    recorder.pytest_sessionstart(session)
                    recorder.pytest_collection_finish(session)

                    # 1. Clean file: passes on first attempt -> must emit exact 1050ms marker.
                    clean_node = "backend/tests/test_clean_pbt.py::TestClean::test_ok"
                    recorder.pytest_runtest_logreport(make_report(clean_node, "setup", "passed", 0.15))
                    recorder.pytest_runtest_logreport(make_report(clean_node, "call", "passed", 0.85))
                    recorder.pytest_runtest_logreport(make_report(clean_node, "teardown", "passed", 0.05))

                    # 2. Retried file (exact 217-sol repro): call: rerun 31s followed by clean 0.1/0.2/0.1s retry.
                    retried_node = (
                        "backend/tests/test_user_access_control_pbt.py"
                        "::TestUserAccessControlProperties::test_access_level_for_resource_matches_oracle"
                    )
                    recorder.pytest_runtest_logreport(make_report(retried_node, "setup", "passed", 0.10))
                    recorder.pytest_runtest_logreport(make_report(retried_node, "call", "rerun", 31.0))
                    recorder.pytest_runtest_logreport(make_report(retried_node, "teardown", "passed", 0.05))
                    recorder.pytest_runtest_logreport(make_report(retried_node, "setup", "passed", 0.10))
                    recorder.pytest_runtest_logreport(make_report(retried_node, "call", "passed", 0.20))
                    recorder.pytest_runtest_logreport(make_report(retried_node, "teardown", "passed", 0.10))

                    # 3. Non-strict XPASS (outcome="passed" with wasxfail set) -> must be excluded.
                    xpass_node = "backend/tests/test_xpass.py::test_unexpected_pass"
                    recorder.pytest_runtest_logreport(make_report(xpass_node, "setup", "passed", 0.05))
                    recorder.pytest_runtest_logreport(
                        make_report(xpass_node, "call", "passed", 0.35, wasxfail="flaky upstream")
                    )
                    recorder.pytest_runtest_logreport(make_report(xpass_node, "teardown", "passed", 0.01))

                    # 4. Non-strict XPASS with empty-string wasxfail="" -> must also be excluded.
                    xpass_empty = "backend/tests/test_xpass_empty.py::test_xpass_no_reason"
                    recorder.pytest_runtest_logreport(make_report(xpass_empty, "setup", "passed", 0.05))
                    recorder.pytest_runtest_logreport(
                        make_report(xpass_empty, "call", "passed", 0.25, wasxfail="")
                    )
                    recorder.pytest_runtest_logreport(make_report(xpass_empty, "teardown", "passed", 0.01))

                    recorder.pytest_sessionfinish(session, 0)
                return 0

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={"ENACT_SHARD_INDEX": "16", "ENACT_REPLAY_RESULTS": str(results)},
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=real_hook_runner,
                )

            # Exit code and verdict semantics are unchanged.
            self.assertEqual(rc, 0)

            # Only the clean file emits its exact target-ms marker; retried and wasxfail files emit nothing.
            marker_lines = [line for line in buf.getvalue().splitlines() if line.startswith("__ENACT_TARGET_MS__\t")]
            self.assertEqual(
                marker_lines,
                ["__ENACT_TARGET_MS__\tproducts/user_access/backend/tests/test_clean_pbt.py\t1050"],
            )

            # Verify sticky rerun/wasxfail metadata and run_id were persisted in timings JSON.
            timings_file = results / "timings-shard-16-user_access.json"
            persisted = json.loads(timings_file.read_text(encoding="utf-8"))
            self.assertTrue(persisted.get("run_id"))
            retried_call = persisted["tests"][
                "backend/tests/test_user_access_control_pbt.py"
                "::TestUserAccessControlProperties::test_access_level_for_resource_matches_oracle"
            ]["call"]
            self.assertEqual(retried_call["outcome"], "rerun")
            self.assertTrue(retried_call["had_rerun"])
            self.assertTrue(retried_call["had_non_passing"])
            self.assertEqual(retried_call["attempts"], 2)
            self.assertEqual(retried_call["final_outcome"], "passed")

            xpass_call = persisted["tests"]["backend/tests/test_xpass.py::test_unexpected_pass"]["call"]
            self.assertTrue(xpass_call["had_wasxfail"])
            xpass_empty_call = persisted["tests"]["backend/tests/test_xpass_empty.py::test_xpass_no_reason"]["call"]
            self.assertTrue(xpass_empty_call["had_wasxfail"])

    def test_execute_planned_runs_rejects_stale_and_mismatched_run_id_timings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "pytest"
            results.mkdir(parents=True)

            # Pre-seed a stale timings file from an earlier process.
            stale_path = results / "timings-shard-3-stale_grp.json"
            stale_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "shard": 3,
                        "run_id": "old-run-id",
                        "exit_code": 0,
                        "tests": {
                            "backend/tests/test_stale.py::test_old": {
                                "setup": {"seconds": 0.1, "outcome": "passed"},
                                "call": {"seconds": 0.4, "outcome": "passed"},
                                "teardown": {"seconds": 0.0, "outcome": "passed"},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )

            runs = [
                rsp.PlannedRun(group="stale_grp", directory="products/stale", args=("backend/tests/test_stale.py",)),
                rsp.PlannedRun(group="wrong_id", directory="products/wrong", args=("backend/tests/test_wrong.py",)),
            ]

            def fake_runner(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                grp = env["ENACT_PYTEST_GROUP"]
                if grp == "stale_grp":
                    # Pre-run cleanup must have already unlinked the stale file.
                    self.assertFalse(stale_path.exists())
                    return 0
                if grp == "wrong_id":
                    # Write a report with a different run_id -> bridge must refuse it.
                    (results / "timings-shard-3-wrong_id.json").write_text(
                        json.dumps(
                            {
                                "schema": 1,
                                "shard": 3,
                                "run_id": "mismatched-run-id",
                                "exit_code": 0,
                                "tests": {
                                    "backend/tests/test_wrong.py::test_ok": {
                                        "setup": {"seconds": 0.1, "outcome": "passed"},
                                        "call": {"seconds": 0.9, "outcome": "passed"},
                                        "teardown": {"seconds": 0.0, "outcome": "passed"},
                                    }
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    return 0
                return 0

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={"ENACT_SHARD_INDEX": "3", "ENACT_REPLAY_RESULTS": str(results)},
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=fake_runner,
                )
            self.assertEqual(rc, 0)
            marker_lines = [line for line in buf.getvalue().splitlines() if line.startswith("__ENACT_TARGET_MS__\t")]
            self.assertEqual(marker_lines, [])


class EarlyGroupFailureAnnotationTest(unittest.TestCase):
    def _load_timings_plugin(self):
        plugin_path = PLUGINS / "pytest_timings.py"
        spec = importlib.util.spec_from_file_location("pytest_timings_early_ann_test", plugin_path)
        assert spec is not None and spec.loader is not None
        recorder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recorder)
        return recorder

    def test_transient_failure_followed_by_passing_retry_emits_zero_annotations(self) -> None:
        recorder = self._load_timings_plugin()

        def make_report(nodeid: str, when: str, outcome: str, duration: float, longreprtext: str = ""):
            return types.SimpleNamespace(
                nodeid=nodeid,
                when=when,
                outcome=outcome,
                duration=duration,
                longreprtext=longreprtext,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "pytest"
            results.mkdir(parents=True)
            runs = [
                rsp.PlannedRun(
                    group="user_access",
                    directory="products/user_access",
                    args=("backend/tests/test_flaky.py",),
                )
            ]

            def retry_pass_runner(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                with mock.patch.dict(os.environ, env, clear=False):
                    session = types.SimpleNamespace(items=[1])
                    recorder.pytest_sessionstart(session)
                    recorder.pytest_collection_finish(session)
                    node = "backend/tests/test_flaky.py::test_intermittent"
                    # Attempt 1 fails as rerun, Attempt 2 passes -> final group exit 0.
                    recorder.pytest_runtest_logreport(make_report(node, "setup", "passed", 0.05))
                    recorder.pytest_runtest_logreport(
                        make_report(node, "call", "rerun", 1.2, "E   AssertionError: transient flake")
                    )
                    recorder.pytest_runtest_logreport(make_report(node, "teardown", "passed", 0.01))
                    recorder.pytest_runtest_logreport(make_report(node, "setup", "passed", 0.05))
                    recorder.pytest_runtest_logreport(make_report(node, "call", "passed", 0.3))
                    recorder.pytest_runtest_logreport(make_report(node, "teardown", "passed", 0.01))
                    recorder.pytest_sessionfinish(session, 0)
                return 0

            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={
                        "GITHUB_ACTIONS": "true",
                        "ENACT_COMPONENT": "products",
                        "ENACT_JOB": "test",
                        "ENACT_SHARD_INDEX": "4",
                        "ENACT_SHARD_TOTAL": "16",
                        "ENACT_REPLAY_RESULTS": str(results),
                    },
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=retry_pass_runner,
                )
            self.assertEqual(rc, 0)
            self.assertNotIn("::error", stdout.getvalue())
            self.assertNotIn("::error", stderr.getvalue())
            self.assertEqual(stderr.getvalue(), "")

    def test_final_group_failure_emits_bounded_escaped_gha_annotation_immediately(self) -> None:
        recorder = self._load_timings_plugin()

        def make_report(nodeid: str, when: str, outcome: str, duration: float, longreprtext: str = ""):
            return types.SimpleNamespace(
                nodeid=nodeid,
                when=when,
                outcome=outcome,
                duration=duration,
                longreprtext=longreprtext,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "pytest"
            results.mkdir(parents=True)
            runs = [
                rsp.PlannedRun(
                    group="batch_exports",
                    directory="products/batch_exports",
                    args=("backend/tests/test_fail.py",),
                ),
                rsp.PlannedRun(
                    group="signals",
                    directory="products/signals",
                    args=("backend/tests/test_ok.py",),
                ),
            ]

            stdout, stderr = io.StringIO(), io.StringIO()
            observed_before_second_group: list[str] = []

            def fake_runner(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                grp = env["ENACT_PYTEST_GROUP"]
                if grp == "batch_exports":
                    with mock.patch.dict(os.environ, env, clear=False):
                        session = types.SimpleNamespace(items=[1, 2])
                        recorder.pytest_sessionstart(session)
                        recorder.pytest_collection_finish(session)
                        # Transient flake that passed on retry must NOT be listed as failed.
                        flaky = "backend/tests/test_fail.py::test_recovered"
                        recorder.pytest_runtest_logreport(make_report(flaky, "call", "rerun", 0.5, "E   flake"))
                        recorder.pytest_runtest_logreport(make_report(flaky, "call", "passed", 0.2))
                        # Final failure after exhausting retries with %, \r, \n, ANSI, and > 1 KB payload.
                        failed = "backend/tests/test_fail.py::TestExport::test_exhausted"
                        recorder.pytest_runtest_logreport(make_report(failed, "call", "rerun", 0.5, "E   attempt 1"))
                        long_msg = (
                            "\x1b[31mE   AssertionError: 100% mismatch\r\n"
                            "E   detail=" + ("x" * 1500) + "\x1b[0m"
                        )
                        recorder.pytest_runtest_logreport(make_report(failed, "call", "failed", 0.8, long_msg))
                        recorder.pytest_sessionfinish(session, 1)
                    return 1
                # When the second group begins, the first group's annotation must ALREADY be emitted.
                observed_before_second_group.extend(
                    line for line in stdout.getvalue().splitlines() if line.startswith("::error ")
                )
                return 0

            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={
                        "GITHUB_ACTIONS": "true",
                        "ENACT_COMPONENT": "products",
                        "ENACT_JOB": "test",
                        "ENACT_SHARD_INDEX": "7",
                        "ENACT_SHARD_TOTAL": "16",
                        "ENACT_REPLAY_RESULTS": str(results),
                    },
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=fake_runner,
                )

            self.assertEqual(rc, 1)
            self.assertEqual(len(observed_before_second_group), 1)
            ann_lines = [line for line in stdout.getvalue().splitlines() if line.startswith("::error ")]
            self.assertEqual(len(ann_lines), 1)
            ann = ann_lines[0]
            self.assertEqual(ann, observed_before_second_group[0])

            # Check GHA command structure, property escaping, data escaping, and <= 1 KB bound.
            header, message = ann.split("::", 2)[1:]
            self.assertEqual(header, "error title=products%3Atest shard 7/16 [batch_exports] failed")
            self.assertLessEqual(len(message.encode("utf-8")), rsp.EARLY_FAILURE_MESSAGE_MAX_BYTES)
            self.assertNotIn("\n", message)
            self.assertNotIn("\r", message)
            self.assertNotIn("\x1b", message)
            self.assertIn("suite=products:test shard=7/16 group=batch_exports exit=1", message)
            self.assertIn(
                "products/batch_exports/backend/tests/test_fail.py::TestExport::test_exhausted (call, attempts=2)",
                message,
            )
            self.assertNotIn("test_recovered", message)
            self.assertIn("100%25 mismatch", message)
            self.assertIn("%0A", message)
            self.assertTrue(message.endswith("..."))

            # When GITHUB_ACTIONS is unset or "false", emit clear stderr line and NO `::error`.
            for gha_env in ({}, {"GITHUB_ACTIONS": "false"}):
                out_local, err_local = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out_local), contextlib.redirect_stderr(err_local):
                    rc_local = rsp.execute_planned_runs(
                        [runs[0]],
                        root=root,
                        base_env={
                            **gha_env,
                            "ENACT_COMPONENT": "products",
                            "ENACT_JOB": "test",
                            "ENACT_SHARD_INDEX": "7",
                            "ENACT_REPLAY_RESULTS": str(results),
                        },
                        plugins=[],
                        left_out=[],
                        reuse_db_arg=[],
                        services_active=False,
                        tz_ld_preload="",
                        product_endpoint="",
                        run_cmd_fn=lambda _cmd, _cwd, _env: 1,
                    )
                self.assertEqual(rc_local, 1)
                self.assertNotIn("::error", out_local.getvalue())
                self.assertNotIn("::error", err_local.getvalue())
                self.assertIn("early failure [products:test shard 7 [batch_exports] failed]", err_local.getvalue())

    def test_mass_failures_capped_at_annotation_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs = [
                rsp.PlannedRun(group=f"grp_{i}", directory=f"products/grp_{i}", args=(f"backend/test_{i}.py",))
                for i in range(6)
            ]
            ran: list[str] = []

            def all_fail(_cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
                ran.append(env["ENACT_PYTEST_GROUP"])
                return 1

            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = rsp.execute_planned_runs(
                    runs,
                    root=root,
                    base_env={
                        "GITHUB_ACTIONS": "true",
                        "ENACT_COMPONENT": "products",
                        "ENACT_JOB": "test",
                        "ENACT_SHARD_INDEX": "2",
                    },
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=all_fail,
                )

            # Scheduling and exit code are unchanged: all 6 groups ran and overall exit code is 1.
            self.assertEqual(rc, 1)
            self.assertEqual(ran, [f"grp_{i}" for i in range(6)])
            ann_lines = [line for line in stdout.getvalue().splitlines() if line.startswith("::error ")]
            self.assertEqual(len(ann_lines), rsp.EARLY_FAILURE_ANNOTATION_LIMIT)
            self.assertEqual(len(ann_lines), 3)
            self.assertIn("[grp_0]", ann_lines[0])
            self.assertIn("[grp_1]", ann_lines[1])
            self.assertIn("[grp_2]", ann_lines[2])

    def test_truncation_never_splits_gha_escape_or_utf8_sequence(self) -> None:
        # String full of newlines and '%' that would break naive byte slicing.
        raw = "header\n" + ("100%\r\n" * 400)
        escaped = rsp._truncate_utf8_escaped(raw, escape_fn=rsp.escape_gha_data, max_bytes=128)
        self.assertLessEqual(len(escaped.encode("utf-8")), 128)
        self.assertTrue(escaped.endswith("..."))
        # Every '%' in escaped must be followed by a valid two-char hex escape (25, 0A, 0D).
        idx = 0
        while True:
            pos = escaped.find("%", idx)
            if pos == -1:
                break
            self.assertIn(escaped[pos : pos + 3], ("%25", "%0A", "%0D"))
            idx = pos + 3


class XdistProductsUpgradeTest(unittest.TestCase):
    def test_resolve_xdist_workers_matrix(self) -> None:
        # Isolated per-shard CI products:test defaults to 2 (fits cleanly in c2m9g without OOM/thrashing).
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {"GITHUB_ACTIONS": "true", "ENACT_COMPONENT": "products", "ENACT_JOB": "test"}
            ),
            2,
        )
        # Recording mode in PR CI keeps parallel workers active (2 standalone workers over
        # disjoint file partitions) so products:test stays fast while recording complete footprints.
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {
                    "GITHUB_ACTIONS": "true",
                    "ENACT_COMPONENT": "products",
                    "ENACT_JOB": "test",
                    "ENACT_FOOTPRINT_DIR": "/tmp/fp",
                }
            ),
            2,
        )
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {
                    "GITHUB_ACTIONS": "true",
                    "ENACT_COMPONENT": "products",
                    "ENACT_JOB": "test",
                    "ENACT_FOOTPRINT_DIR": "/tmp/fp",
                    "ENACT_PYTEST_XDIST_WORKERS": "3",
                }
            ),
            3,
        )
        # --collect-only always forces serial (0).
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {
                    "GITHUB_ACTIONS": "true",
                    "ENACT_COMPONENT": "products",
                    "ENACT_JOB": "test",
                    "ENACT_COLLECT_ONLY": "1",
                    "ENACT_PYTEST_XDIST_WORKERS": "3",
                }
            ),
            0,
        )
        # Local multi-shard host (no GITHUB_ACTIONS) defaults to serial (0).
        self.assertEqual(
            rsp.resolve_xdist_workers({"ENACT_COMPONENT": "products", "ENACT_JOB": "test"}),
            0,
        )
        # Non-products jobs (e.g. base:test) default to serial (0).
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {"GITHUB_ACTIONS": "true", "ENACT_COMPONENT": "base", "ENACT_JOB": "test"}
            ),
            0,
        )
        # Explicit override enables or disables xdist cleanly.
        self.assertEqual(rsp.resolve_xdist_workers({"ENACT_PYTEST_XDIST_WORKERS": "4"}), 4)
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {
                    "GITHUB_ACTIONS": "true",
                    "ENACT_COMPONENT": "products",
                    "ENACT_JOB": "test",
                    "ENACT_PYTEST_XDIST_WORKERS": "1",
                }
            ),
            0,
        )
        self.assertEqual(
            rsp.resolve_xdist_workers(
                {
                    "GITHUB_ACTIONS": "true",
                    "ENACT_COMPONENT": "products",
                    "ENACT_JOB": "test",
                    "ENACT_PYTEST_XDIST_WORKERS": "0",
                }
            ),
            0,
        )

    def test_build_pytest_command_xdist_load_and_signals_carveout(self) -> None:
        products_cmd = rsp.build_pytest_command(
            rsp.PlannedRun("products", ".", ("-v", "--tb=short", "products/alpha/backend/tests/test_a.py")),
            plugins=["-p", "pytest_timings"],
            left_out=[],
            reuse_db_arg=["--reuse-db"],
            xdist_workers=3,
        )
        n_idx = products_cmd.index("-n")
        self.assertEqual(products_cmd[n_idx : n_idx + 3], ["-n", "3", "--dist=load"])
        self.assertNotIn("--dist=loadfile", products_cmd)

        # signals stays serial so SIGNALS_PRELOAD_SNIPPET runs in-process.
        signals_cmd = rsp.build_pytest_command(
            rsp.PlannedRun("signals", "products/signals", ("backend/test/test_s.py",)),
            plugins=["-p", "pytest_timings"],
            left_out=[],
            reuse_db_arg=["--reuse-db"],
            xdist_workers=3,
        )
        self.assertNotIn("-n", signals_cmd)
        self.assertIn(rsp.SIGNALS_PRELOAD_SNIPPET, signals_cmd)

    def test_provision_xdist_databases_unsets_controller_worker_and_ch_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env: dict[str, str] = {
                "ENACT_COMPONENT": "products",
                "ENACT_JOB": "test",
                "PYTEST_XDIST_WORKER": "stale_worker",
                "CLICKHOUSE_DATABASE": "test_posthog",
            }
            captured_cmd: list[str] = []

            def fake_provision(cmd: list[str], _cwd: Path, _env) -> subprocess.CompletedProcess[str]:
                captured_cmd.extend(cmd)
                out_json = Path(cmd[3])
                out_json.write_text(
                    json.dumps(
                        {
                            "ENACT_WORKER_ID": "p_s7",
                            "ENACT_XDIST_BASE_WORKER": "p_s7",
                            "PGDATABASE": "posthog_p_s7",
                            "REDIS_URL": "redis://127.0.0.1:6379/16",
                            "AI_GATEWAY_TEST_REDIS_DB": "32",
                        }
                    ),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(cmd, 0)

            worker_id = rsp.provision_xdist_databases(root, env, "7", 3, provision_runner=fake_provision)
            self.assertEqual(worker_id, "p_s7")
            self.assertEqual(captured_cmd[2], "--provision-xdist-db")
            self.assertEqual(captured_cmd[4], "7")
            self.assertEqual(captured_cmd[5], "3")
            self.assertNotIn("PYTEST_XDIST_WORKER", env)
            self.assertNotIn("CLICKHOUSE_DATABASE", env)
            self.assertEqual(env["PGDATABASE"], "posthog_p_s7")

    def test_execute_planned_runs_rewrites_endpoint_for_collapsed_products_group(self) -> None:
        runs = [
            rsp.PlannedRun("core", ".", ("posthog/test_a.py",)),
            rsp.PlannedRun("products", ".", ("products/alpha/backend/tests/test_a.py",)),
            rsp.PlannedRun("signals", "products/signals", ("backend/test/test_s.py",)),
        ]
        seen: list[tuple[str, dict[str, str]]] = []

        def fake_run(_cmd, _cwd, env):
            seen.append((env["ENACT_PYTEST_GROUP"], dict(env)))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            rc = rsp.execute_planned_runs(
                runs,
                root=Path(tmp),
                base_env={
                    "OBJECT_STORAGE_ENDPOINT": "http://localhost:19000",
                    "ENACT_XDIST_BASE_WORKER": "p_s2",
                    "PGUSER": "posthog",
                    "PGPASSWORD": "posthog",
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                },
                plugins=[],
                left_out=[],
                reuse_db_arg=["--reuse-db"],
                services_active=True,
                tz_ld_preload="",
                product_endpoint="http://localhost.:19000",
                xdist_workers=3,
                run_cmd_fn=fake_run,
            )
        self.assertEqual(rc, 0)
        by_group = dict(seen)
        self.assertEqual(by_group["core"]["OBJECT_STORAGE_ENDPOINT"], "http://localhost:19000")
        self.assertEqual(by_group["products"]["OBJECT_STORAGE_ENDPOINT"], "http://localhost.:19000")
        self.assertEqual(by_group["signals"]["OBJECT_STORAGE_ENDPOINT"], "http://localhost.:19000")
        self.assertEqual(by_group["signals"]["PYTEST_XDIST_WORKER"], "gw0")
        self.assertEqual(by_group["signals"]["CLICKHOUSE_DATABASE"], "posthog_test_gw0")
        self.assertEqual(by_group["signals"]["PGDATABASE"], "posthog_p_s2_gw0")

    def test_pytest_timings_worker_guard_skips_writing_on_xdist_workers(self) -> None:
        spec = importlib.util.spec_from_file_location("pytest_timings_under_test", PLUGINS / "pytest_timings.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            results_dir = Path(tmp) / "results"
            with mock.patch.dict(
                os.environ,
                {
                    "ENACT_REPLAY_RESULTS": str(results_dir),
                    "ENACT_SHARD_INDEX": "4",
                    "ENACT_PYTEST_GROUP": "products",
                },
                clear=False,
            ):
                worker_session = types.SimpleNamespace(config=types.SimpleNamespace(workerinput={"workerid": "gw0"}))
                mod.pytest_sessionstart(worker_session)
                mod.pytest_sessionfinish(worker_session, 0)
                self.assertFalse(results_dir.exists(), "xdist worker must not write timings-shard-N.json")

                controller_session = types.SimpleNamespace(config=types.SimpleNamespace())
                mod.pytest_sessionstart(controller_session)
                mod.pytest_sessionfinish(controller_session, 0)
                timings_file = results_dir / "timings-shard-4-products.json"
                self.assertTrue(timings_file.is_file(), "controller must write timings-shard-4-products.json")

    def test_pytest_snapshot_worker_shifts_redis_and_pg_env_for_xdist_workers(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "pytest_snapshot_worker_under_test", PLUGINS / "pytest_snapshot_worker.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # gw2 shifts Redis 16 -> 18, AI_GATEWAY_TEST_REDIS_DB 32 -> 34, and PG URLs to p_s3_gw2.
        env = {
            "PYTEST_XDIST_WORKER": "gw2",
            "REDIS_URL": "redis://127.0.0.1:6379/16",
            "AI_GATEWAY_TEST_REDIS_DB": "32",
            "ENACT_XDIST_BASE_WORKER": "p_s3",
            "PGUSER": "posthog",
            "PGPASSWORD": "posthog",
            "PGHOST": "127.0.0.1",
            "PGPORT": "5432",
        }
        mod._configure_xdist_worker_env(env)
        self.assertEqual(env["REDIS_URL"], "redis://127.0.0.1:6379/18")
        self.assertEqual(env["AI_GATEWAY_TEST_REDIS_DB"], "34")
        self.assertTrue(env["PERSONS_DATABASE_URL"].endswith("/test_posthog_p_s3_gw2_persons"))
        self.assertTrue(env["WAREHOUSE_SOURCES_DATABASE_URL"].endswith("/test_posthog_p_s3_gw2"))
        # Idempotent on repeat invocation.
        mod._configure_xdist_worker_env(env)
        self.assertEqual(env["REDIS_URL"], "redis://127.0.0.1:6379/18")
        self.assertEqual(env["AI_GATEWAY_TEST_REDIS_DB"], "34")

        # Serial worker names (non-gwN) are untouched.
        serial_env = {
            "PYTEST_XDIST_WORKER": "products_test_shard1",
            "REDIS_URL": "redis://127.0.0.1:6379/17",
            "AI_GATEWAY_TEST_REDIS_DB": "33",
        }
        mod._configure_xdist_worker_env(serial_env)
        self.assertEqual(serial_env["REDIS_URL"], "redis://127.0.0.1:6379/17")
        self.assertEqual(serial_env["AI_GATEWAY_TEST_REDIS_DB"], "33")

    def test_execute_planned_runs_parallel_recording_fanout_disjoint_workers(self) -> None:
        runs = [
            rsp.PlannedRun(
                "products",
                ".",
                (
                    "-v",
                    "products/a/backend/tests/test_1.py",
                    "products/b/backend/tests/test_2.py::TestX::test_one",
                    "products/b/backend/tests/test_2.py::TestX::test_two",
                    "products/c/backend/tests/test_3.py",
                    "products/d/backend/tests/test_4.py",
                ),
            ),
        ]
        captured: list[tuple[list[str], dict[str, str]]] = []

        def fake_run(cmd: list[str], _cwd: Path, env: dict[str, str]) -> int:
            captured.append((list(cmd), dict(env)))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            fp_dir = Path(tmp) / "fp"
            fp_dir.mkdir()
            rc = rsp.execute_planned_runs(
                runs,
                root=Path(tmp),
                base_env={
                    "ENACT_FOOTPRINT_DIR": str(fp_dir),
                    "ENACT_XDIST_BASE_WORKER": "p_s5",
                    "PGUSER": "posthog",
                    "PGPASSWORD": "posthog",
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                },
                plugins=["-p", "pytest_footprint"],
                left_out=[],
                reuse_db_arg=["--reuse-db"],
                services_active=True,
                tz_ld_preload="",
                product_endpoint="http://localhost.:19000",
                xdist_workers=3,
                run_cmd_fn=fake_run,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(captured), 3)
        by_worker = {env["PYTEST_XDIST_WORKER"]: (cmd, env) for cmd, env in captured}
        self.assertEqual(set(by_worker.keys()), {"gw0", "gw1", "gw2"})
        all_targets: list[str] = []
        for worker, (cmd, env) in by_worker.items():
            # Each worker is a standalone single-process pytest (no -n) with its own DBs & group.
            self.assertNotIn("-n", cmd)
            self.assertIn("-p", cmd)
            self.assertIn("pytest_footprint", cmd)
            self.assertIn("-v", cmd)
            self.assertEqual(env["ENACT_PYTEST_GROUP"], f"products-{worker}")
            self.assertEqual(env["CLICKHOUSE_DATABASE"], f"posthog_test_{worker}")
            self.assertEqual(env["PGDATABASE"], f"posthog_p_s5_{worker}")
            self.assertTrue(env["DATABASE_URL"].endswith(f"/posthog_p_s5_{worker}"))
            self.assertEqual(env["ENACT_FOOTPRINT_DIR"], str(fp_dir))
            worker_targets = [a for a in cmd if a.startswith("products/")]
            self.assertTrue(worker_targets)
            all_targets.extend(worker_targets)
        # All 5 operands covered disjointly, and both node IDs of test_2.py stayed on the same worker.
        self.assertEqual(
            sorted(all_targets),
            [
                "products/a/backend/tests/test_1.py",
                "products/b/backend/tests/test_2.py::TestX::test_one",
                "products/b/backend/tests/test_2.py::TestX::test_two",
                "products/c/backend/tests/test_3.py",
                "products/d/backend/tests/test_4.py",
            ],
        )
        test_2_workers = [
            w for w, (cmd, _env) in by_worker.items() if any("test_2.py" in a for a in cmd)
        ]
        self.assertEqual(len(test_2_workers), 1)


if __name__ == "__main__":
    unittest.main()

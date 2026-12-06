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


if __name__ == "__main__":
    unittest.main()

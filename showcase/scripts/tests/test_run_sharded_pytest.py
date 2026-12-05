"""Unit tests for run_sharded_pytest.py orchestration."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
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


if __name__ == "__main__":
    unittest.main()

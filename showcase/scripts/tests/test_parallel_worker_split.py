"""Unit tests for deterministic LPT parallel worker partitioning and class-split guards."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "run_sharded_pytest.py"
_SPEC = importlib.util.spec_from_file_location("run_sharded_pytest", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_RSP = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _RSP
_SPEC.loader.exec_module(_RSP)


class ParallelWorkerSplitTests(unittest.TestCase):
    def _operands(self, bucket: tuple[str, ...]) -> list[str]:
        out: list[str] = []
        skip = False
        for tok in bucket:
            if skip:
                skip = False
                continue
            if tok.startswith("-"):
                skip = tok in _RSP._PYTEST_FLAG_TAKES_VALUE
                continue
            out.append(tok)
        return out

    def test_no_durations_preserves_input_order_round_robin_and_all_operands(self) -> None:
        operands = [
            "tests/test_zeta.py",
            "tests/test_alpha.py::TestA::test_one[case-1]",
            "tests/test_alpha.py::TestA::test_one[case-2]",
            "tests/test_beta.py::TestB::test_x[0]",
            "tests/test_gamma.py",
            "tests/test_delta.py",
        ]
        flags = ["-v", "-m", "not slow", "--ignore=tests/ignored.py"]
        b_none = _RSP._partition_args_for_parallel_workers([*flags, *operands], 2)
        b_unmatched = _RSP._partition_args_for_parallel_workers(
            [*flags, *operands], 2, {"tests/other_unrelated.py": 9999}
        )

        # Zero matching duration entries must preserve exact input-order round-robin (matching 40f96bb8 / e42978c8).
        expected_b0 = [
            "tests/test_zeta.py",
            "tests/test_beta.py::TestB::test_x[0]",
            "tests/test_delta.py",
        ]
        expected_b1 = [
            "tests/test_alpha.py::TestA::test_one[case-1]",
            "tests/test_alpha.py::TestA::test_one[case-2]",
            "tests/test_gamma.py",
        ]
        self.assertEqual(len(b_none), 2)
        self.assertEqual(b_none, b_unmatched)
        self.assertEqual(self._operands(b_none[0]), expected_b0)
        self.assertEqual(self._operands(b_none[1]), expected_b1)

        seen: list[str] = []
        for b in b_none:
            self.assertEqual(list(b[: len(flags)]), flags)
            seen.extend(self._operands(b))
        self.assertEqual(sorted(seen), sorted(operands))
        self.assertEqual(len(seen), len(set(seen)))

        # File grouping keeps both parametrised nodes of test_alpha.py in the same worker.
        alpha_workers = [i for i, b in enumerate(b_none) if any("test_alpha.py" in op for op in self._operands(b))]
        self.assertEqual(len(alpha_workers), 1)

        # Reversed input order round-robins by that input order (not sorted by unit key).
        b_rev = _RSP._partition_args_for_parallel_workers([*flags, *reversed(operands)], 2)
        self.assertEqual(
            self._operands(b_rev[0]),
            [
                "tests/test_delta.py",
                "tests/test_beta.py::TestB::test_x[0]",
                "tests/test_zeta.py",
            ],
        )
        self.assertEqual(
            self._operands(b_rev[1]),
            [
                "tests/test_gamma.py",
                "tests/test_alpha.py::TestA::test_one[case-2]",
                "tests/test_alpha.py::TestA::test_one[case-1]",
            ],
        )

    def test_lpt_balances_skewed_base_temporal_durations(self) -> None:
        durations = {
            "f_heavy_0.py": 62900,
            "f_heavy_1.py": 44600,
            "f_heavy_2.py": 41600,
            "f_heavy_3.py": 40600,
            "f_heavy_4.py": 39400,
            **{f"f_small_{i:02d}.py": 2000 for i in range(40)},
        }
        files = list(durations.keys())
        buckets = _RSP._partition_args_for_parallel_workers(files, 2, durations)
        self.assertEqual(len(buckets), 2)

        loads = [sum(durations[f] for f in b) for b in buckets]
        total = sum(durations.values())
        self.assertLessEqual(max(loads) - min(loads), 2000)
        self.assertEqual(sorted(f for b in buckets for f in b), sorted(files))
        self.assertEqual(sum(loads), total)

    def test_class_split_disjoint_union_with_parameterized_class_names(self) -> None:
        p = "posthog/session_recordings/queries/test/listing_recordings/test_session_recording_list_from_query.py"
        nodeids = [
            f"{p}::TestSessionRecordingsListFromQuery_0::test_a[x]",
            f"{p}::TestSessionRecordingsListFromQuery_0::test_b",
            f"{p}::TestSessionRecordingsListFromQuery_1::test_a[x]",
            f"{p}::TestSessionRecordingsListFromQuery_1::test_b",
            f"{p}::TestClickhouseSessionRecordingsListFromQuery::test_c",
            f"{p}::TestNoEventSessionPersonPropertyFiltering::test_d",
        ]
        durations = {
            f"{p}::TestSessionRecordingsListFromQuery_0": 81250,
            f"{p}::TestSessionRecordingsListFromQuery_1": 80650,
            f"{p}::TestClickhouseSessionRecordingsListFromQuery": 32950,
            f"{p}::TestNoEventSessionPersonPropertyFiltering": 1080,
        }
        buckets = _RSP._partition_args_for_parallel_workers(nodeids, 2, durations, group_by_class=True)
        self.assertEqual(len(buckets), 2)
        flat = [n for b in buckets for n in b]
        self.assertEqual(sorted(flat), sorted(nodeids))
        self.assertEqual(len(flat), len(set(flat)))

        # _0 and _1 must land on different workers for balance.
        w0 = next(i for i, b in enumerate(buckets) if any("_0::" in n for n in b))
        w1 = next(i for i, b in enumerate(buckets) if any("_1::" in n for n in b))
        self.assertNotEqual(w0, w1)

    def test_require_per_worker_ch_dbs_fails_closed(self) -> None:
        _RSP._require_per_worker_ch_dbs(
            [{"CLICKHOUSE_DATABASE": "posthog_test_gw0"}, {"CLICKHOUSE_DATABASE": "posthog_test_gw1"}]
        )
        with self.assertRaisesRegex(ValueError, "missing CLICKHOUSE_DATABASE"):
            _RSP._require_per_worker_ch_dbs(
                [{"CLICKHOUSE_DATABASE": "posthog_test_gw0"}, {}]
            )
        with self.assertRaisesRegex(ValueError, "share CLICKHOUSE_DATABASE"):
            _RSP._require_per_worker_ch_dbs(
                [{"CLICKHOUSE_DATABASE": "posthog_test_gw0"}, {"CLICKHOUSE_DATABASE": "posthog_test_gw0"}]
            )

    def test_file_allows_class_split_ast_guards(self) -> None:
        cases = {
            "clean": (
                "class TestA:\n    def setUp(self): pass\n    def test_1(self): pass\n",
                True,
            ),
            "setup_class": (
                "class TestA:\n    @classmethod\n    def setUpClass(cls): pass\n",
                False,
            ),
            "setup_test_data": (
                "class TestA:\n    @classmethod\n    def setUpTestData(cls): pass\n",
                False,
            ),
            "teardown_class": (
                "class TestA:\n    @classmethod\n    def tearDownClass(cls): pass\n",
                False,
            ),
            "module_fixture_kw": (
                "import pytest\n@pytest.fixture(scope='module')\ndef fx(): return 1\n",
                False,
            ),
            "class_fixture_pos": (
                "import pytest\n@pytest.fixture('class')\ndef fx(): return 1\n",
                False,
            ),
            "function_fixture_ok": (
                "import pytest\n@pytest.fixture(scope='function')\ndef fx(): return 1\n",
                True,
            ),
        }
        with tempfile.TemporaryDirectory() as td:
            for name, (src, expected) in cases.items():
                fp = Path(td) / f"test_{name}.py"
                fp.write_text(src, encoding="utf-8")
                self.assertEqual(_RSP._file_allows_class_split(fp), expected, f"AST guard mismatch for {name}")

    def test_duration_cache_readonly_load_and_corrupt_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "durations.json"
            self.assertEqual(_RSP._load_duration_cache(cp), {})
            cp.write_text(
                '{"a.py": 1200, "b.py": 3500, "bad": -5, "zero": 0, "inf": Infinity, "nan": NaN}',
                encoding="utf-8",
            )
            self.assertEqual(_RSP._load_duration_cache(cp), {"a.py": 1200, "b.py": 3500})
            # ENACT_HOST_CACHE must never be used implicitly (read-only explicit path only).
            self.assertIsNone(_RSP._resolve_duration_cache_path({"ENACT_HOST_CACHE": td}))
            self.assertEqual(_RSP._resolve_duration_cache_path({"ENACT_PYTEST_TIMINGS_CACHE": str(cp)}), cp)
            # Corrupt JSON degrades cleanly to {}.
            cp.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(_RSP._load_duration_cache(cp), {})
            # Non-dict JSON degrades cleanly to {}.
            cp.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
            self.assertEqual(_RSP._load_duration_cache(cp), {})

    def test_class_split_admits_only_allowlisted_clean_class_only_files(self) -> None:
        allowed = "posthog/session_recordings/queries/test/listing_recordings/test_session_recording_list_from_query.py"
        # Unlisted file stays whole even with group_by_class=True.
        unlisted = ["tests/other.py::TestA::test_1", "tests/other.py::TestB::test_2"]
        self.assertEqual(len(_RSP._partition_args_for_parallel_workers(unlisted, 2, group_by_class=True)), 1)
        # Mixed whole-file + class operands stay whole.
        mixed = [allowed, f"{allowed}::TestSessionRecordingsListFromQuery_0::test_a"]
        self.assertEqual(len(_RSP._partition_args_for_parallel_workers(mixed, 2, group_by_class=True)), 1)
        # AST rejection keeps file whole when root is passed.
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / allowed
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("class TestA:\n    @classmethod\n    def setUpClass(cls): pass\n", encoding="utf-8")
            ops = [f"{allowed}::TestA::test_1", f"{allowed}::TestB::test_2"]
            self.assertEqual(
                len(_RSP._partition_args_for_parallel_workers(ops, 2, group_by_class=True, root=Path(td))),
                1,
            )

    def test_unmatched_units_get_median_when_history_exists(self) -> None:
        durations = {"a.py": 10000, "b.py": 10000, "c.py": 10000}
        # new.py has no history, so it gets median (10000) instead of 0 and balances evenly (2+2).
        buckets = _RSP._partition_args_for_parallel_workers(
            ["a.py", "b.py", "c.py", "new.py"],
            2,
            durations,
        )
        self.assertEqual([len(b) for b in buckets], [2, 2])

    def test_timings_cache_status_and_loud_logging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.json"
            self.assertEqual(_RSP._load_duration_cache_status(missing), ({}, "missing"))
            msg, is_warn = _RSP._format_timings_cache_summary(
                missing, "missing", {}, ["a.py", "b.py"]
            )
            self.assertTrue(is_warn)
            self.assertIn(str(missing), msg)
            self.assertIn("missing", msg)
            self.assertIn("round-robin", msg)

            invalid = Path(td) / "invalid.json"
            invalid.write_text("{broken", encoding="utf-8")
            self.assertEqual(_RSP._load_duration_cache_status(invalid), ({}, "invalid"))
            msg, is_warn = _RSP._format_timings_cache_summary(
                invalid, "invalid", {}, ["a.py", "b.py"]
            )
            self.assertTrue(is_warn)
            self.assertIn(str(invalid), msg)
            self.assertIn("invalid", msg)

            zero_match = Path(td) / "zero.json"
            zero_match.write_text('{"other.py": 500}', encoding="utf-8")
            d_zero, status = _RSP._load_duration_cache_status(zero_match)
            self.assertEqual(status, "ok")
            msg, is_warn = _RSP._format_timings_cache_summary(
                zero_match, status, d_zero, ["-v", "a.py", "b.py"]
            )
            self.assertTrue(is_warn)
            self.assertIn("0/2", msg)
            self.assertIn("round-robin", msg)

            partial = Path(td) / "partial.json"
            partial.write_text('{"a.py": 1200, "unused.py": 999}', encoding="utf-8")
            d_part, status = _RSP._load_duration_cache_status(partial)
            self.assertEqual(status, "ok")
            msg, is_warn = _RSP._format_timings_cache_summary(
                partial, status, d_part, ["-m", "not slow", "a.py", "b.py"]
            )
            self.assertFalse(is_warn)
            self.assertIn(str(partial), msg)
            self.assertIn("1/2", msg)
            self.assertIn("LPT", msg)

    def test_non_recording_uses_bucket_split_when_timings_cache_set(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_path = root / "timings.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "test_a.py": 8000,
                        "test_b.py": 7000,
                        "test_c.py": 6000,
                        "test_d.py": 5000,
                    }
                ),
                encoding="utf-8",
            )
            calls: list[tuple[list[str], str, str]] = []

            def fake_run(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
                calls.append((list(cmd), env.get("ENACT_PYTEST_GROUP", ""), env.get("PYTEST_XDIST_WORKER", "")))
                return 0

            run = _RSP.PlannedRun("repo", ".", ("test_a.py", "test_b.py", "test_c.py", "test_d.py"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = _RSP.execute_planned_runs(
                    [run],
                    root=root,
                    base_env={"ENACT_PYTEST_TIMINGS_CACHE": str(cache_path)},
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
            self.assertEqual(len(calls), 2)
            for cmd, group, worker in calls:
                self.assertNotIn("-n", cmd)
                self.assertNotIn("--dist=load", cmd)
                self.assertIn(group, ("repo-gw0", "repo-gw1"))
                self.assertIn(worker, ("gw0", "gw1"))
            self.assertEqual({g for _, g, _ in calls}, {"repo-gw0", "repo-gw1"})
            seen_files = sorted(
                tok for cmd, _, _ in calls for tok in cmd if tok.startswith("test_") and tok.endswith(".py")
            )
            self.assertEqual(seen_files, ["test_a.py", "test_b.py", "test_c.py", "test_d.py"])
            out = buf.getvalue()
            self.assertIn("2 parallel workers", out)
            self.assertNotIn("parallel recording workers", out)

    def test_lighter_bucket_under_4s_collapses_to_single_worker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_path = root / "timings.json"
            cache_path.write_text(
                json.dumps({"test_a.py": 5000, "test_b.py": 3999}),
                encoding="utf-8",
            )
            calls: list[tuple[list[str], str, str]] = []

            def fake_run(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
                calls.append((list(cmd), env.get("ENACT_PYTEST_GROUP", ""), env.get("PYTEST_XDIST_WORKER", "")))
                return 0

            run = _RSP.PlannedRun("repo", ".", ("test_a.py", "test_b.py"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = _RSP.execute_planned_runs(
                    [run],
                    root=root,
                    base_env={"ENACT_PYTEST_TIMINGS_CACHE": str(cache_path)},
                    plugins=[],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=True,
                    tz_ld_preload="",
                    product_endpoint="",
                    xdist_workers=2,
                    run_cmd_fn=fake_run,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(calls), 1)
            cmd, group, worker = calls[0]
            self.assertNotIn("-n", cmd)
            self.assertNotIn("--dist=load", cmd)
            self.assertEqual(group, "repo")
            self.assertEqual(worker, "gw0")
            self.assertIn("test_a.py", cmd)
            self.assertIn("test_b.py", cmd)
            out = buf.getvalue()
            self.assertIn("3999ms", out)
            self.assertIn("4000ms", out)
            self.assertIn("1 worker", out)

    def test_non_recording_without_timings_cache_keeps_xdist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
                calls.append(list(cmd))
                return 0

            run = _RSP.PlannedRun("repo", ".", ("test_a.py", "test_b.py"))
            rc = _RSP.execute_planned_runs(
                [run],
                root=Path(td),
                base_env={},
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
            self.assertEqual(len(calls), 1)
            self.assertIn("-n", calls[0])
            self.assertIn("2", calls[0])
            self.assertIn("--dist=load", calls[0])


if __name__ == "__main__":
    unittest.main()

"""Unit tests for `load_all_sources()` process isolation in `product_pytest.py` and `run_sharded_pytest.py`."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_PP = _load_module("product_pytest_under_test", "product_pytest.py")
_RSP = _load_module("run_sharded_pytest_under_test", "run_sharded_pytest.py")


class TestLoadAllSourcesIsolation(unittest.TestCase):
    def test_base_core_culprit_isolated_in_both_orders_and_nodeid(self) -> None:
        culprit = "posthog/management/commands/test/test_sync_hog_function_templates.py"
        n1 = "posthog/caching/test/test_signed_pickle_serializer.py"
        n2 = "posthog/test/test_data_freshness.py"

        for targets in (
            [culprit, n1, n2],
            [n2, n1, culprit],
            [n1, f"{culprit}::TestSyncHogFunctionTemplates::test_sync_python_templates", n2],
        ):
            planned = _PP.runs(targets, repo_root=None)
            by_group = {g: (d, args) for g, d, args in planned}
            self.assertEqual(set(by_group), {"core", "core_load_all_sources"})
            self.assertEqual(by_group["core"][0], ".")
            self.assertEqual(by_group["core_load_all_sources"][0], ".")
            self.assertIn("--force-reruns", by_group["core_load_all_sources"][1])
            self.assertIn(n1, by_group["core"][1])
            self.assertIn(n2, by_group["core"][1])
            self.assertFalse(any(culprit in a for a in by_group["core"][1]))
            self.assertTrue(any(culprit in a for a in by_group["core_load_all_sources"][1]))

    def test_products_culprits_isolated_with_flags_and_nodeid(self) -> None:
        dw_c1 = "products/data_warehouse/backend/test/test_sql_warehouse_migration.py"
        dw_c2 = "products/data_warehouse/backend/tests/api/test_postgres_warehouse_migration.py"
        dw_n = "products/data_warehouse/backend/tests/test_s3.py"
        wiz_c = "products/wizard/backend/tests/test_tool_catalog_presentation.py"
        wiz_n = "products/wizard/backend/tests/runs/test_presentation.py"

        for targets in ([dw_c1, dw_n, dw_c2], [dw_n, dw_c2, dw_c1]):
            planned = _PP.runs(targets, repo_root=None)
            by_group = {g: (d, args) for g, d, args in planned}
            self.assertEqual(set(by_group), {"products", "products_load_all_sources"})
            self.assertEqual(by_group["products_load_all_sources"][0], ".")
            args = by_group["products_load_all_sources"][1]
            self.assertIn("--tb=short", args)
            self.assertIn("--force-reruns", args)
            self.assertIn(dw_c1, args)
            self.assertIn(dw_c2, args)
            self.assertNotIn(dw_n, args)
            self.assertIn(dw_n, by_group["products"][1])

        planned_wiz = _PP.runs([wiz_n, f"{wiz_c}::test_catalog"], repo_root=None)
        by_group = {g: (d, args) for g, d, args in planned_wiz}
        self.assertEqual(set(by_group), {"products", "products_load_all_sources"})
        self.assertIn(f"{wiz_c}::test_catalog", by_group["products_load_all_sources"][1])
        self.assertNotIn(wiz_n, by_group["products_load_all_sources"][1])

    def test_warehouse_sources_3_culprits_route_to_catalog_group(self) -> None:
        culprits = [
            "products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_aws_auth.py",
            "products/warehouse_sources/backend/tests/api/test_external_data_schema.py",
            "products/warehouse_sources/backend/tests/api/test_schema_discovery_executor.py",
        ]
        neighbour = "products/warehouse_sources/backend/tests/test_sync_teardown.py"
        planned = _PP.runs([neighbour, *culprits], repo_root=None)
        by_group = {g: (d, args) for g, d, args in planned}
        self.assertEqual(set(by_group), {"warehouse_sources", "warehouse_sources_catalog"})
        self.assertEqual(by_group["warehouse_sources_catalog"][0], "products/warehouse_sources")
        cat_args = by_group["warehouse_sources_catalog"][1]
        for c in culprits:
            rel = c[len("products/warehouse_sources/") :]
            self.assertIn(rel, cat_args)
            self.assertNotIn(rel, by_group["warehouse_sources"][1])
        self.assertIn("backend/tests/test_sync_teardown.py", by_group["warehouse_sources"][1])

    def test_whole_directory_fallback_splits_with_ignore_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in _PP.ALL_ISOLATED_SESSION_FILES:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# test\n", encoding="utf-8")

            # Bare directory (and trailing slash) for py_data_warehouse
            for dir_arg in ("products/data_warehouse/backend", "products/data_warehouse/backend/"):
                planned = _PP.runs([dir_arg], repo_root=root)
                by_group = {g: (d, args) for g, d, args in planned}
                self.assertEqual(set(by_group), {"products", "products_load_all_sources"})
                prod_args = by_group["products"][1]
                self.assertIn(dir_arg, prod_args)
                self.assertIn(
                    "--ignore=products/data_warehouse/backend/test/test_sql_warehouse_migration.py",
                    prod_args,
                )
                self.assertIn(
                    "--ignore=products/data_warehouse/backend/tests/api/test_postgres_warehouse_migration.py",
                    prod_args,
                )
                iso_args = by_group["products_load_all_sources"][1]
                self.assertIn("products/data_warehouse/backend/test/test_sql_warehouse_migration.py", iso_args)
                self.assertIn("products/data_warehouse/backend/tests/api/test_postgres_warehouse_migration.py", iso_args)
                self.assertNotIn("products/wizard/backend/tests/test_tool_catalog_presentation.py", iso_args)

            # Bare directory for py_wizard isolates all 3 load_all_sources callers
            planned_w = _PP.runs(["products/wizard/backend"], repo_root=root)
            by_group_w = {g: (d, args) for g, d, args in planned_w}
            self.assertEqual(set(by_group_w), {"products", "products_load_all_sources"})
            for wiz_iso_f in (
                "products/wizard/backend/tests/test_tool_catalog_presentation.py",
                "products/wizard/backend/tests/scans/test_logic.py",
                "products/wizard/backend/tests/scans/test_scan_presentation.py",
            ):
                self.assertIn(f"--ignore={wiz_iso_f}", by_group_w["products"][1])
                self.assertIn(wiz_iso_f, by_group_w["products_load_all_sources"][1])

            # Bare directory for repo_invariants isolates test_authentication_credential_types.py without retry flags
            ri_dir = "posthog/test/repo_invariants"
            ri_iso = "posthog/test/repo_invariants/test_authentication_credential_types.py"
            planned_ri = _PP.runs([ri_dir], repo_root=root)
            by_group_ri = {g: (d, args) for g, d, args in planned_ri}
            self.assertEqual(set(by_group_ri), {"repo_invariants", "repo_invariants_isolated"})
            self.assertIn(f"--ignore={ri_iso}", by_group_ri["repo_invariants"][1])
            self.assertIn(ri_iso, by_group_ri["repo_invariants_isolated"][1])
            self.assertNotIn("--force-reruns", by_group_ri["repo_invariants"][1])
            self.assertNotIn("--force-reruns", by_group_ri["repo_invariants_isolated"][1])
            ri_node = f"{ri_iso}::test_every_authentication_class_declares_a_credential_type"
            for pair in ([ri_node, ri_dir], [ri_dir, ri_node]):
                by_group_ri_dedup = {g: (d, args) for g, d, args in _PP.runs(pair, repo_root=root)}
                iso_args_ri = by_group_ri_dedup["repo_invariants_isolated"][1]
                self.assertEqual(iso_args_ri.count(ri_iso), 1)
                self.assertNotIn(ri_node, iso_args_ri)

            # Explicit isolated file + ancestor directory in either order does not duplicate the isolated file
            wiz_dir = "products/wizard/backend"
            wiz_iso = "products/wizard/backend/tests/test_tool_catalog_presentation.py"
            for pair in ([wiz_dir, wiz_iso], [wiz_iso, wiz_dir]):
                by_group_dedup = {g: (d, args) for g, d, args in _PP.runs(pair, repo_root=root)}
                iso_args_dedup = by_group_dedup["products_load_all_sources"][1]
                self.assertEqual(iso_args_dedup.count(wiz_iso), 1)

            # Ancestor directory + `::nodeid` in BOTH orders (`[n, d]` and `[d, n]`) collapses to the whole file once
            wiz_node = f"{wiz_iso}::test_catalog"
            for pair in ([wiz_node, wiz_dir], [wiz_dir, wiz_node]):
                by_group_nodeid = {g: (d, args) for g, d, args in _PP.runs(pair, repo_root=root)}
                iso_args_nodeid = by_group_nodeid["products_load_all_sources"][1]
                self.assertEqual(iso_args_nodeid.count(wiz_iso), 1)
                self.assertFalse(any("::test_catalog" in a for a in iso_args_nodeid))

            # Missing isolated files on disk are not emitted from directory fallback
            for wiz_iso_f in (
                "products/wizard/backend/tests/test_tool_catalog_presentation.py",
                "products/wizard/backend/tests/scans/test_logic.py",
                "products/wizard/backend/tests/scans/test_scan_presentation.py",
            ):
                (root / wiz_iso_f).unlink()
            planned_missing = _PP.runs(["products/wizard/backend"], repo_root=root)
            self.assertEqual([g for g, _, _ in planned_missing], ["products"])

    def test_parallel_recording_preserves_ignore_flags_and_distinct_groups(self) -> None:
        planned_raw = _PP.runs(
            [
                "products/data_warehouse/backend/tests/test_s3.py",
                "products/data_warehouse/backend/tests/test_s3_proxy.py",
                "products/data_warehouse/backend/test/test_sql_warehouse_migration.py",
                "products/data_warehouse/backend/tests/api/test_postgres_warehouse_migration.py",
            ],
            repo_root=None,
        )
        planned = [_RSP.PlannedRun(group=g, directory=d, args=tuple(a)) for g, d, a in planned_raw]
        invocations: list[tuple[list[str], Path, dict[str, str]]] = []

        def fake_run(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
            invocations.append((list(cmd), cwd, dict(env)))
            return 0

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = _RSP.execute_planned_runs(
                planned,
                root=root,
                base_env={
                    "ENACT_SHARD_INDEX": "1",
                    "ENACT_REPLAY_RESULTS": str(root / "results"),
                    "ENACT_FOOTPRINT_DIR": str(root / "fp"),
                },
                plugins=[],
                left_out=[],
                reuse_db_arg=["--reuse-db"],
                services_active=False,
                tz_ld_preload="",
                product_endpoint="http://127.0.0.1:19000",
                xdist_workers=2,
                run_cmd_fn=fake_run,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(invocations), 4)
        groups = [env["ENACT_PYTEST_GROUP"] for _, _, env in invocations]
        disps = [env["ENACT_PYTEST_DISPOSITION_FILE"] for _, _, env in invocations]
        self.assertEqual(
            set(groups),
            {
                "products-gw0",
                "products-gw1",
                "products_load_all_sources-gw0",
                "products_load_all_sources-gw1",
            },
        )
        self.assertEqual(len(set(disps)), 4)
        self.assertTrue(all(env.get("OBJECT_STORAGE_ENDPOINT") == "http://127.0.0.1:19000" for _, _, env in invocations))

        # Partitioning keeps single-token --ignore=... in flags across buckets
        buckets = _RSP._partition_args_for_parallel_workers(
            ["-v", "--ignore=products/wizard/backend/tests/test_tool_catalog_presentation.py", "a.py", "b.py"],
            2,
        )
        self.assertEqual(len(buckets), 2)
        for b in buckets:
            self.assertIn("--ignore=products/wizard/backend/tests/test_tool_catalog_presentation.py", b)

    def test_execute_planned_runs_preserves_product_endpoint_and_unique_artifacts(self) -> None:
        planned_raw = _PP.runs(
            [
                "products/wizard/backend/tests/runs/test_presentation.py",
                "products/wizard/backend/tests/test_tool_catalog_presentation.py",
            ],
            repo_root=None,
        )
        planned = [_RSP.PlannedRun(group=g, directory=d, args=tuple(a)) for g, d, a in planned_raw]
        invocations: list[tuple[list[str], Path, dict[str, str]]] = []

        def fake_run(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
            invocations.append((list(cmd), cwd, dict(env)))
            return 0

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rc = _RSP.execute_planned_runs(
                planned,
                root=root,
                base_env={
                    "ENACT_SHARD_INDEX": "1",
                    "ENACT_REPLAY_RESULTS": str(root / "results"),
                    "ENACT_FOOTPRINT_DIR": str(root / "fp"),
                },
                plugins=[],
                left_out=[],
                reuse_db_arg=["--reuse-db"],
                services_active=False,
                tz_ld_preload="",
                product_endpoint="http://127.0.0.1:19000",
                xdist_workers=0,
                run_cmd_fn=fake_run,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(invocations), 2)
        groups = [env["ENACT_PYTEST_GROUP"] for _, _, env in invocations]
        disps = [env["ENACT_PYTEST_DISPOSITION_FILE"] for _, _, env in invocations]
        tids = [env["ENACT_TIMINGS_RUN_ID"] for _, _, env in invocations]
        endpoints = [env.get("OBJECT_STORAGE_ENDPOINT") for _, _, env in invocations]
        self.assertEqual(set(groups), {"products", "products_load_all_sources"})
        self.assertEqual(len(set(disps)), 2)
        self.assertEqual(len(set(tids)), 2)
        self.assertEqual(endpoints, ["http://127.0.0.1:19000", "http://127.0.0.1:19000"])


if __name__ == "__main__":
    unittest.main()

"""Unit and integration tests for `pytest_empty_operand_guard.py`.

Proves:
1. A planned `file::BareClass` that collects 0 items while a sibling `file2::OtherClass`
   collects >= 1 item is flagged/fails the silent-empty-operand guard (including when
   generated variants like `BareClass_0` exist in the same file).
2. A planned `file::NormalClass` (or `file::NormalClass::test_method` / parametrized
   function) that collects >= 1 item passes cleanly, including from product subdirs.
3. File-level operands (no `::`) and classes whose items were explicitly deselected by
   `-m` / markers or `--deselect` pass without false positives.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from collections.abc import Sequence
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
PLUGINS = Path(__file__).resolve().parents[2] / "pytest_plugins"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PLUGINS))

import pytest_empty_operand_guard as guard  # noqa: E402
import run_sharded_pytest as rsp  # noqa: E402


class _FakeUsageError(Exception):
    pass


class _FakeMarker:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeItem:
    def __init__(self, nodeid: str, config, markers: Sequence[str] = ()) -> None:
        self.nodeid = nodeid
        self.config = config
        self._markers = {name: _FakeMarker(name) for name in markers}

    def get_closest_marker(self, name: str):
        return self._markers.get(name)

    def iter_markers(self):
        return iter(self._markers.values())


class _FakePluginManager:
    def __init__(self, plugins: set[str] | None = None) -> None:
        self._plugins = plugins or set()

    def hasplugin(self, name: str) -> bool:
        return name in self._plugins


class _FakeConfig:
    def __init__(
        self,
        args: list[str],
        rootpath: Path,
        invocation_dir: Path,
        *,
        plugins: set[str] | None = None,
        numprocesses: int | str | None = None,
        workerinput: dict | None = None,
        markexpr: str = "",
        keyword: str = "",
    ) -> None:
        self.args = args
        self.rootpath = rootpath
        self.invocation_params = types.SimpleNamespace(dir=invocation_dir)
        self.pluginmanager = _FakePluginManager(plugins)
        self.option = types.SimpleNamespace(
            numprocesses=numprocesses,
            markexpr=markexpr,
            keyword=keyword,
        )
        if workerinput is not None:
            self.workerinput = workerinput


class _FakeSession:
    def __init__(self, config: _FakeConfig, items: list[_FakeItem], testsfailed: int = 0) -> None:
        self.config = config
        self.items = items
        self.testsfailed = testsfailed


class EmptyOperandGuardContractTest(unittest.TestCase):
    def test_bare_class_collecting_zero_beside_passing_sibling_is_flagged(self) -> None:
        empty = guard.find_empty_operands(
            args=[
                "posthog/test_param.py::TestBareClass",
                "posthog/test_other.py::TestOtherClass",
            ],
            collected_nodeids=[
                # Generated @parameterized_class variant must NOT satisfy bare `TestBareClass`.
                "posthog/test_param.py::TestBareClass_0::test_one",
                "posthog/test_other.py::TestOtherClass::test_ok",
            ],
            rootpath=Path("/repo"),
            invocation_dir=Path("/repo"),
        )
        self.assertEqual(empty, ["posthog/test_param.py::TestBareClass"])

    def test_normal_class_and_product_subdir_operands_pass(self) -> None:
        empty_root = guard.find_empty_operands(
            args=[
                "posthog/test_normal.py::TestNormalClass",
                "posthog/test_normal.py::test_fn",
            ],
            collected_nodeids=[
                "posthog/test_normal.py::TestNormalClass::test_a",
                "posthog/test_normal.py::test_fn[case1]",
            ],
            rootpath=Path("/repo"),
            invocation_dir=Path("/repo"),
        )
        self.assertEqual(empty_root, [])

        # Product pytest runs from `products/alpha` with `--rootdir ../..`.
        empty_product = guard.find_empty_operands(
            args=["backend/tests/test_alpha.py::TestAlpha"],
            collected_nodeids=[
                "products/alpha/backend/tests/test_alpha.py::TestAlpha::test_ok",
            ],
            rootpath=Path("/repo"),
            invocation_dir=Path("/repo/products/alpha"),
        )
        self.assertEqual(empty_product, [])

    def test_file_level_operand_and_marker_deselected_class_do_not_false_positive(self) -> None:
        # File-level operand (no `::`) is ignored by the class/case guard.
        self.assertEqual(
            guard.find_empty_operands(
                args=["posthog/test_file_only.py", "posthog/tests"],
                collected_nodeids=[],
                rootpath=Path("/repo"),
                invocation_dir=Path("/repo"),
            ),
            [],
        )

        # Simulate hook lifecycle when `-m "not slow"` deselects all items of `TestSlow`.
        cfg = _FakeConfig(
            args=["posthog/test_slow.py::TestSlow", "posthog/test_fast.py::TestFast"],
            rootpath=Path("/repo"),
            invocation_dir=Path("/repo"),
        )
        slow_item = _FakeItem("posthog/test_slow.py::TestSlow::test_heavy", cfg)
        fast_item = _FakeItem("posthog/test_fast.py::TestFast::test_quick", cfg)

        guard.pytest_configure(cfg)
        guard.pytest_collection_modifyitems(None, cfg, [slow_item, fast_item])
        guard.pytest_deselected([slow_item])
        # After `-m` filtering, only `fast_item` remains in `session.items`.
        session = _FakeSession(cfg, [fast_item])
        guard.pytest_collection_finish(session)

    def test_hook_lifecycle_raises_usage_error_on_empty_class_operand(self) -> None:
        cfg = _FakeConfig(
            args=["posthog/test_param.py::TestBareClass", "posthog/test_other.py::TestOther"],
            rootpath=Path("/repo"),
            invocation_dir=Path("/repo"),
        )
        sibling = _FakeItem("posthog/test_other.py::TestOther::test_ok", cfg)
        session = _FakeSession(cfg, [sibling])

        orig_pytest = guard.pytest
        guard.pytest = types.SimpleNamespace(UsageError=_FakeUsageError)
        try:
            guard.pytest_configure(cfg)
            guard.pytest_collection_modifyitems(session, cfg, [sibling])
            with self.assertRaises(_FakeUsageError) as ctx:
                guard.pytest_collection_finish(session)
            msg = str(ctx.exception)
            self.assertIn("planning defect", msg)
            self.assertIn("fall back to whole-file selection", msg)
            self.assertIn("posthog/test_param.py::TestBareClass", msg)

            # Collection error (`testsfailed > 0`) must not be masked by UsageError.
            errored_session = _FakeSession(cfg, [sibling], testsfailed=1)
            guard.pytest_collection_finish(errored_session)
        finally:
            guard.pytest = orig_pytest

    def test_xdist_controller_skips_guard_while_xdist_worker_enforces_it(self) -> None:
        orig_pytest = guard.pytest
        guard.pytest = types.SimpleNamespace(UsageError=_FakeUsageError)
        try:
            # Controller with `dsession` plugin (or `-n auto`) has empty `session.items` -> must skip.
            for ctrl_cfg in (
                _FakeConfig(
                    args=["posthog/test_a.py::TestA"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo"),
                    plugins={"dsession"},
                ),
                _FakeConfig(
                    args=["posthog/test_a.py::TestA"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo"),
                    numprocesses="auto",
                ),
            ):
                self.assertTrue(guard.is_xdist_controller(ctrl_cfg))
                guard.pytest_configure(ctrl_cfg)
                guard.pytest_collection_finish(_FakeSession(ctrl_cfg, []))

            # Worker has `workerinput` -> must still enforce the guard.
            worker_cfg = _FakeConfig(
                args=["posthog/test_param.py::TestBareClass", "posthog/test_other.py::TestOther"],
                rootpath=Path("/repo"),
                invocation_dir=Path("/repo"),
                numprocesses=4,
                workerinput={"workerid": "gw0"},
            )
            self.assertFalse(guard.is_xdist_controller(worker_cfg))
            sibling = _FakeItem("posthog/test_other.py::TestOther::test_ok", worker_cfg)
            worker_session = _FakeSession(worker_cfg, [sibling])
            guard.pytest_configure(worker_cfg)
            guard.pytest_collection_modifyitems(worker_session, worker_cfg, [sibling])
            with self.assertRaises(_FakeUsageError) as ctx:
                guard.pytest_collection_finish(worker_session)
            self.assertIn("posthog/test_param.py::TestBareClass", str(ctx.exception))
        finally:
            guard.pytest = orig_pytest

    def test_collection_disposition_records_expected_vendor_exclusion_mixed_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            disp_file = Path(tmp) / "disp.json"
            prev_disp = os.environ.get(guard.DISPOSITION_ENV_VAR)
            prev_group = os.environ.get("ENACT_PYTEST_GROUP")
            os.environ[guard.DISPOSITION_ENV_VAR] = str(disp_file)
            os.environ["ENACT_PYTEST_GROUP"] = "batch_exports_temporal"
            try:
                # 1. All-excluded vendor-credential group (49/49 deselected).
                cfg_all = _FakeConfig(
                    args=["backend/tests/temporal/destinations/snowflake/test_workflow.py"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo/products/batch_exports"),
                )
                vendor_items = [
                    _FakeItem(
                        f"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_workflow.py::test_v_{i}",
                        cfg_all,
                        markers=("requires_vendor_credentials",),
                    )
                    for i in range(49)
                ]
                guard.pytest_configure(cfg_all)
                guard.pytest_collection_modifyitems(None, cfg_all, vendor_items)
                guard.pytest_deselected(vendor_items)
                guard.pytest_collection_finish(_FakeSession(cfg_all, []))
                payload = json.loads(disp_file.read_text(encoding="utf-8"))
                self.assertEqual(payload["disposition"], "expected_all_deselected")
                self.assertEqual(payload["collected"], 49)
                self.assertEqual(payload["selected"], 0)
                self.assertEqual(payload["deselected"], 49)
                self.assertEqual(payload["expected_deselected"], 49)
                self.assertEqual(payload["unexplained_deselected"], 0)
                self.assertEqual(payload["reasons"], {"marker:requires_vendor_credentials": 49})

                # 2. Mixed group (9 eligible + 101 deselected).
                cfg_mixed = _FakeConfig(
                    args=["backend/tests/temporal/test_mixed.py"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo/products/batch_exports"),
                )
                eligible = [
                    _FakeItem(f"products/batch_exports/backend/tests/temporal/test_mixed.py::test_ok_{i}", cfg_mixed)
                    for i in range(9)
                ]
                excluded = [
                    _FakeItem(
                        f"products/batch_exports/backend/tests/temporal/test_mixed.py::test_vendor_{i}",
                        cfg_mixed,
                        markers=("requires_vendor_credentials",),
                    )
                    for i in range(101)
                ]
                guard.pytest_configure(cfg_mixed)
                guard.pytest_collection_modifyitems(None, cfg_mixed, [*eligible, *excluded])
                guard.pytest_deselected(excluded)
                guard.pytest_collection_finish(_FakeSession(cfg_mixed, eligible))
                mixed = json.loads(disp_file.read_text(encoding="utf-8"))
                self.assertEqual(mixed["disposition"], "execute")
                self.assertEqual(mixed["collected"], 110)
                self.assertEqual(mixed["selected"], 9)
                self.assertEqual(mixed["deselected"], 101)

                # 3. Truly empty collection (0 collected, 0 deselected) -> empty_collection (fail closed).
                cfg_empty = _FakeConfig(
                    args=["backend/tests/test_empty.py"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo/products/batch_exports"),
                )
                guard.pytest_configure(cfg_empty)
                guard.pytest_collection_modifyitems(None, cfg_empty, [])
                guard.pytest_collection_finish(_FakeSession(cfg_empty, []))
                empty = json.loads(disp_file.read_text(encoding="utf-8"))
                self.assertEqual(empty["disposition"], "empty_collection")
                self.assertEqual(empty["collected"], 0)

                # 4. Keyword `-k` deselection (even on vendor-marked items) -> unexplained_deselection (fail closed).
                cfg_kw = _FakeConfig(
                    args=["backend/tests/temporal/destinations/snowflake/test_workflow.py"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo/products/batch_exports"),
                    keyword="nonexistent_name",
                )
                kw_item = _FakeItem(
                    "products/batch_exports/backend/tests/temporal/destinations/snowflake/test_workflow.py::test_v",
                    cfg_kw,
                    markers=("requires_vendor_credentials",),
                )
                guard.pytest_configure(cfg_kw)
                guard.pytest_collection_modifyitems(None, cfg_kw, [kw_item])
                guard.pytest_deselected([kw_item])
                guard.pytest_collection_finish(_FakeSession(cfg_kw, []))
                kw_disp = json.loads(disp_file.read_text(encoding="utf-8"))
                self.assertEqual(kw_disp["disposition"], "unexplained_deselection")
                self.assertEqual(kw_disp["unexplained_deselected"], 1)

                # 5. Active `-m "not async_migrations"` deselecting all marked items -> expected_all_deselected.
                cfg_m = _FakeConfig(
                    args=["backend/tests/test_async.py"],
                    rootpath=Path("/repo"),
                    invocation_dir=Path("/repo/products/warehouse_sources"),
                    markexpr="not async_migrations",
                )
                am_item = _FakeItem(
                    "products/warehouse_sources/backend/tests/test_async.py::test_m",
                    cfg_m,
                    markers=("async_migrations",),
                )
                guard.pytest_configure(cfg_m)
                guard.pytest_collection_modifyitems(None, cfg_m, [am_item])
                guard.pytest_deselected([am_item])
                guard.pytest_collection_finish(_FakeSession(cfg_m, []))
                m_disp = json.loads(disp_file.read_text(encoding="utf-8"))
                self.assertEqual(m_disp["disposition"], "expected_all_deselected")
                self.assertEqual(m_disp["reasons"], {"markexpr:not async_migrations": 1})
            finally:
                if prev_disp is None:
                    os.environ.pop(guard.DISPOSITION_ENV_VAR, None)
                else:
                    os.environ[guard.DISPOSITION_ENV_VAR] = prev_disp
                if prev_group is None:
                    os.environ.pop("ENACT_PYTEST_GROUP", None)
                else:
                    os.environ["ENACT_PYTEST_GROUP"] = prev_group

    def test_vendor_gate_attestation_binds_ci_only_and_rejects_keyword_filter(self) -> None:
        from types import SimpleNamespace

        def make_item(nodeid: str, has_vendor: bool):
            return SimpleNamespace(
                nodeid=nodeid,
                get_closest_marker=lambda name: object() if (has_vendor and name == "requires_vendor_credentials") else None,
            )

        def make_plugin(ci_flag: bool):
            deselected_seen: list[str] = []
            attested_during_callback: dict[str, tuple[str, str]] = {}

            def _gate_vendor_credential_tests(config, items):
                gated = [i for i in items if i.get_closest_marker("requires_vendor_credentials") is not None]
                if ci_flag and gated:
                    attested_during_callback.update(getattr(config, "_enact_attested_deselections", {}))
                    deselected_seen.extend(i.nodeid for i in gated)
                    ids = {id(i) for i in gated}
                    items[:] = [i for i in items if id(i) not in ids]

            return SimpleNamespace(
                _gate_vendor_credential_tests=_gate_vendor_credential_tests,
                is_ci=lambda: ci_flag,
                deselected_seen=deselected_seen,
                attested_during_callback=attested_during_callback,
            )

        # 1. CI=True without -k -> attests ONLY vendor item during callback, cleared in finally!
        plugin_ci = make_plugin(True)
        cfg_ci = SimpleNamespace(
            option=SimpleNamespace(keyword="", deselect=None),
            pluginmanager=SimpleNamespace(get_plugins=lambda: [plugin_ci]),
        )
        guard.pytest_configure(cfg_ci)
        items_ci = [make_item("a.py::test_ok", False), make_item("a.py::test_vendor", True)]
        guard.pytest_collection_modifyitems(None, cfg_ci, items_ci)
        plugin_ci._gate_vendor_credential_tests(cfg_ci, items_ci)
        self.assertIn("a.py::test_vendor", plugin_ci.attested_during_callback)
        self.assertNotIn("a.py::test_ok", plugin_ci.attested_during_callback)
        self.assertEqual(
            {},
            cfg_ci._enact_attested_deselections,
            "per-item attestation must be cleared in finally so later filters cannot inherit it",
        )
        self.assertIn(guard.VENDOR_GATE_POLICY_ID, cfg_ci._enact_active_collection_policies)

        # 2. CI=False -> attests nothing, registers no CI policy.
        plugin_local = make_plugin(False)
        cfg_local = SimpleNamespace(
            option=SimpleNamespace(keyword="", deselect=None),
            pluginmanager=SimpleNamespace(get_plugins=lambda: [plugin_local]),
        )
        guard.pytest_configure(cfg_local)
        items_local = [make_item("a.py::test_vendor", True)]
        guard.pytest_collection_modifyitems(None, cfg_local, items_local)
        plugin_local._gate_vendor_credential_tests(cfg_local, items_local)
        self.assertEqual({}, plugin_local.attested_during_callback)
        self.assertEqual({}, cfg_local._enact_attested_deselections)
        self.assertEqual({}, cfg_local._enact_active_collection_policies)

        # 3. CI=True WITH -k keyword filter -> attests nothing (fail closed).
        plugin_kw = make_plugin(True)
        cfg_kw = SimpleNamespace(
            option=SimpleNamespace(keyword="test_ok", deselect=None),
            pluginmanager=SimpleNamespace(get_plugins=lambda: [plugin_kw]),
        )
        guard.pytest_configure(cfg_kw)
        items_kw = [make_item("a.py::test_vendor", True)]
        guard.pytest_collection_modifyitems(None, cfg_kw, items_kw)
        plugin_kw._gate_vendor_credential_tests(cfg_kw, items_kw)
        self.assertEqual({}, plugin_kw.attested_during_callback)
        self.assertEqual({}, cfg_kw._enact_attested_deselections)
        self.assertEqual({}, cfg_kw._enact_active_collection_policies)

        # 4. Unreadable source (exec'd fn without source file) -> fails closed, no attestation!
        ns: dict[str, object] = {}
        exec(
            "def _gate_vendor_credential_tests(config, items):\n"
            "    config._seen_during = dict(getattr(config, '_enact_attested_deselections', {}))\n",
            ns,
        )
        plugin_nosrc = SimpleNamespace(
            _gate_vendor_credential_tests=ns["_gate_vendor_credential_tests"],
            is_ci=lambda: True,
        )
        cfg_nosrc = SimpleNamespace(
            option=SimpleNamespace(keyword="", deselect=None),
            pluginmanager=SimpleNamespace(get_plugins=lambda: [plugin_nosrc]),
        )
        guard.pytest_configure(cfg_nosrc)
        guard.pytest_collection_modifyitems(None, cfg_nosrc, [make_item("a.py::test_vendor", True)])
        plugin_nosrc._gate_vendor_credential_tests(cfg_nosrc, [make_item("a.py::test_vendor", True)])
        self.assertEqual({}, getattr(cfg_nosrc, "_seen_during", {}))
        self.assertEqual({}, cfg_nosrc._enact_active_collection_policies)

    def test_vendor_gate_attestation_discovers_star_import_reexported_conftest_hook(self) -> None:
        """Reproduces `products/conftest.py` doing `from posthog.conftest import *`:
        `products/conftest.py` exposes `pytest_collection_modifyitems` (defined in
        `posthog.conftest`) WITHOUT `_gate_vendor_credential_tests` in its own namespace."""
        import importlib.util
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "_sim_posthog_reexport"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            base_path = pkg / "base_conftest.py"
            base_path.write_text(
                "def is_ci():\n"
                "    return True\n\n"
                "def _gate_vendor_credential_tests(config, items):\n"
                "    gated = [i for i in items if i.get_closest_marker('requires_vendor_credentials') is not None]\n"
                "    if is_ci() and gated:\n"
                "        config._attested_during = dict(getattr(config, '_enact_attested_deselections', {}))\n"
                "        ids = {id(i) for i in gated}\n"
                "        items[:] = [i for i in items if id(i) not in ids]\n\n"
                "def pytest_collection_modifyitems(config, items):\n"
                "    _gate_vendor_credential_tests(config, items)\n",
                encoding="utf-8",
            )
            reexport_path = pkg / "products_conftest.py"
            reexport_path.write_text(
                "from _sim_posthog_reexport.base_conftest import *  # noqa: F403\n",
                encoding="utf-8",
            )

            sys.path.insert(0, str(root))
            try:
                spec_base = importlib.util.spec_from_file_location(
                    "_sim_posthog_reexport.base_conftest", base_path
                )
                assert spec_base and spec_base.loader
                mod_base = importlib.util.module_from_spec(spec_base)
                sys.modules["_sim_posthog_reexport.base_conftest"] = mod_base
                spec_base.loader.exec_module(mod_base)

                spec_prod = importlib.util.spec_from_file_location(
                    "_sim_posthog_reexport.products_conftest", reexport_path
                )
                assert spec_prod and spec_prod.loader
                mod_prod = importlib.util.module_from_spec(spec_prod)
                sys.modules["_sim_posthog_reexport.products_conftest"] = mod_prod
                spec_prod.loader.exec_module(mod_prod)

                # Confirm star-import omitted the private `_gate_vendor_credential_tests` symbol.
                self.assertFalse(hasattr(mod_prod, "_gate_vendor_credential_tests"))
                self.assertTrue(hasattr(mod_prod, "pytest_collection_modifyitems"))

                hookimpl = SimpleNamespace(function=mod_prod.pytest_collection_modifyitems)
                pm = SimpleNamespace(
                    get_plugins=lambda: [mod_prod],
                    hook=SimpleNamespace(
                        pytest_collection_modifyitems=SimpleNamespace(
                            get_hookimpls=lambda: [hookimpl]
                        )
                    ),
                )
                cfg = SimpleNamespace(
                    option=SimpleNamespace(keyword="", deselect=None),
                    pluginmanager=pm,
                )
                guard.pytest_configure(cfg)
                items = [
                    SimpleNamespace(
                        nodeid="products/batch_exports/test_a.py::test_ok",
                        get_closest_marker=lambda _n: None,
                    ),
                    SimpleNamespace(
                        nodeid="products/batch_exports/test_a.py::test_vendor",
                        get_closest_marker=lambda n: object() if n == "requires_vendor_credentials" else None,
                    ),
                ]
                guard.pytest_collection_modifyitems(None, cfg, items)
                mod_prod.pytest_collection_modifyitems(cfg, items)

                self.assertIn(
                    "products/batch_exports/test_a.py::test_vendor",
                    getattr(cfg, "_attested_during", {}),
                )
                self.assertNotIn(
                    "products/batch_exports/test_a.py::test_ok",
                    getattr(cfg, "_attested_during", {}),
                )
                self.assertEqual(
                    {},
                    cfg._enact_attested_deselections,
                    "per-item attestation must be cleared in finally after callback returns",
                )
                self.assertIn(guard.VENDOR_GATE_POLICY_ID, cfg._enact_active_collection_policies)
                self.assertEqual(["products/batch_exports/test_a.py::test_ok"], [i.nodeid for i in items])
            finally:
                sys.path.remove(str(root))
                sys.modules.pop("_sim_posthog_reexport.products_conftest", None)
                sys.modules.pop("_sim_posthog_reexport.base_conftest", None)
                sys.modules.pop("_sim_posthog_reexport", None)


@unittest.skipUnless(importlib.util.find_spec("pytest"), "needs pytest")
class EmptyOperandGuardPytestIntegrationTest(unittest.TestCase):
    def _run_pytest(self, directory: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-p",
                "pytest_empty_operand_guard",
                *args,
            ],
            cwd=directory,
            env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPATH": str(PLUGINS)},
            capture_output=True,
            text=True,
        )

    def test_real_pytest_flags_empty_class_and_allows_normal_and_deselected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pytest.ini").write_text("[pytest]\nmarkers =\n    slow: slow test\n")
            (root / "test_one.py").write_text(
                "import pytest\n\n"
                "class TestEmptyBare:\n"
                "    pass\n\n"
                "class TestEmptyBare_0:\n"
                "    def test_variant(self):\n"
                "        assert True\n\n"
                "class TestSlow:\n"
                "    @pytest.mark.slow\n"
                "    def test_slow_case(self):\n"
                "        assert True\n"
            )
            (root / "test_two.py").write_text(
                "class TestNormal:\n"
                "    def test_ok(self):\n"
                "        assert True\n"
            )

            # 1. Empty bare class alongside passing sibling -> exit 4 UsageError.
            bad = self._run_pytest(root, "test_one.py::TestEmptyBare", "test_two.py::TestNormal")
            self.assertEqual(4, bad.returncode, bad.stdout + bad.stderr)
            self.assertIn("test_one.py::TestEmptyBare", bad.stdout + bad.stderr)

            # 2. Normal class -> exit 0.
            good = self._run_pytest(root, "test_two.py::TestNormal")
            self.assertEqual(0, good.returncode, good.stdout + good.stderr)

            # 3. File-level operand and marker-deselected class -> exit 0.
            deselected = self._run_pytest(
                root, "-m", "not slow", "test_one.py::TestSlow", "test_two.py::TestNormal"
            )
            self.assertEqual(0, deselected.returncode, deselected.stdout + deselected.stderr)
            file_level = self._run_pytest(root, "test_two.py")
            self.assertEqual(0, file_level.returncode, file_level.stdout + file_level.stderr)

    def test_real_pytest_paired_vendor_credentials_contract_through_runner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pytest.ini").write_text(
                "[pytest]\nmarkers =\n"
                "    requires_vendor_credentials: talks to real cloud vendor; deselected in CI\n"
                "    async_migrations: async migration test\n",
                encoding="utf-8",
            )
            # Mirrors upstream `posthog/conftest.py::_gate_vendor_credential_tests`.
            (root / "conftest.py").write_text(
                "import os\n\n"
                "def pytest_collection_modifyitems(config, items):\n"
                "    if os.environ.get('CI') != 'true':\n"
                "        return\n"
                "    gated = [i for i in items if i.get_closest_marker('requires_vendor_credentials') is not None]\n"
                "    if not gated:\n"
                "        return\n"
                "    deselected = {id(i) for i in gated}\n"
                "    config.hook.pytest_deselected(items=gated)\n"
                "    items[:] = [i for i in items if id(i) not in deselected]\n",
                encoding="utf-8",
            )
            (root / "test_snowflake_vendor.py").write_text(
                "import pytest\n\n"
                "pytestmark = [pytest.mark.requires_vendor_credentials('SNOWFLAKE_ACCOUNT')]\n\n"
                "def test_sf_one():\n    assert True\n\n"
                "def test_sf_two():\n    assert True\n\n"
                "def test_sf_three():\n    assert True\n",
                encoding="utf-8",
            )
            (root / "test_mixed_temporal.py").write_text(
                "import pytest\n\n"
                "def test_eligible_one():\n    assert True\n\n"
                "def test_eligible_two():\n    assert True\n\n"
                "@pytest.mark.requires_vendor_credentials('AWS_BUCKET')\n"
                "def test_vendor_excluded():\n    assert False\n",
                encoding="utf-8",
            )
            (root / "test_failing_mixed.py").write_text(
                "import pytest\n\n"
                "def test_eligible_fails():\n    assert False\n\n"
                "@pytest.mark.requires_vendor_credentials('AWS_BUCKET')\n"
                "def test_vendor_excluded():\n    assert True\n",
                encoding="utf-8",
            )
            (root / "test_empty_file.py").write_text("# intentionally has no test_* functions\n", encoding="utf-8")
            (root / "test_async_only.py").write_text(
                "import pytest\n\n"
                "@pytest.mark.async_migrations\n"
                "def test_async_one():\n    assert True\n",
                encoding="utf-8",
            )

            def real_pytest_runner(cmd: list[str], cwd: Path, env: dict[str, str]) -> int:
                # Extract the pytest arguments after `pytest` in build_pytest_command output.
                pytest_idx = cmd.index("pytest")
                pytest_args = [a for a in cmd[pytest_idx + 1 :] if a != "--reuse-db"]
                res = subprocess.run(
                    [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *pytest_args],
                    cwd=cwd,
                    env={
                        **os.environ,
                        **env,
                        "CI": "true",
                        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                        "PYTHONPATH": str(PLUGINS),
                    },
                    capture_output=True,
                    text=True,
                )
                return res.returncode

            def run_group(group: str, *args: str) -> int:
                return rsp.execute_planned_runs(
                    [rsp.PlannedRun(group, ".", args)],
                    root=root,
                    base_env={},
                    plugins=["-p", "pytest_empty_operand_guard"],
                    left_out=[],
                    reuse_db_arg=[],
                    services_active=False,
                    tz_ld_preload="",
                    product_endpoint="",
                    run_cmd_fn=real_pytest_runner,
                )

            # 1. All-excluded vendor-credential group -> exit 0 (expected CI exclusion).
            self.assertEqual(0, run_group("batch_exports_temporal", "test_snowflake_vendor.py"))

            # 2. Mixed group -> executes eligible tests; passes when eligible pass, fails when eligible fail.
            self.assertEqual(0, run_group("batch_exports_temporal", "test_mixed_temporal.py", "test_snowflake_vendor.py"))
            self.assertEqual(1, run_group("batch_exports_temporal", "test_failing_mixed.py", "test_snowflake_vendor.py"))

            # 3. Truly empty selector -> fails closed with exit 5.
            self.assertEqual(5, run_group("batch_exports", "test_empty_file.py"))

            # 4. Non-marker `-k` deselection -> fails closed with exit 5.
            self.assertEqual(5, run_group("batch_exports", "-k", "does_not_match_anything", "test_snowflake_vendor.py"))

            # 5. Active `-m "not async_migrations"` all-deselected -> exit 0 (expected CI exclusion).
            self.assertEqual(0, run_group("warehouse_sources", "-m", "not async_migrations", "test_async_only.py"))


if __name__ == "__main__":
    unittest.main()

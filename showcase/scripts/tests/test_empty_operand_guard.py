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
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

PLUGINS = Path(__file__).resolve().parents[2] / "pytest_plugins"
sys.path.insert(0, str(PLUGINS))

import pytest_empty_operand_guard as guard  # noqa: E402


class _FakeUsageError(Exception):
    pass


class _FakeItem:
    def __init__(self, nodeid: str, config) -> None:
        self.nodeid = nodeid
        self.config = config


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
    ) -> None:
        self.args = args
        self.rootpath = rootpath
        self.invocation_params = types.SimpleNamespace(dir=invocation_dir)
        self.pluginmanager = _FakePluginManager(plugins)
        self.option = types.SimpleNamespace(numprocesses=numprocesses)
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


if __name__ == "__main__":
    unittest.main()

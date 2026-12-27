"""Unit tests for the developer tools' own pytest processes in `product_pytest.py`."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
_ROOT = _SCRIPTS_DIR.parent.parent
_SPEC = importlib.util.spec_from_file_location("product_pytest_tools", _SCRIPTS_DIR / "product_pytest.py")
assert _SPEC is not None and _SPEC.loader is not None
_PP = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PP)

COMMANDS = "tools/hogli-commands/hogli_commands/tests/test_gateway.py"
AGENT = "products/stamphog/packages/pr-approval-agent/test_gateway.py"


class TestToolProcesses(unittest.TestCase):
    def test_tools_with_the_same_file_name_run_apart(self) -> None:
        planned = _PP.runs([COMMANDS, AGENT], repo_root=None)
        self.assertEqual(
            [(group, directory, args) for group, directory, args in planned],
            [
                ("tool_hogli_commands", ".", ["-v", COMMANDS]),
                ("tool_pr_approval_agent", ".", ["-v", AGENT]),
            ],
        )

    def test_a_tool_with_its_own_settings_keeps_them(self) -> None:
        for tool, target in (
            ("tools/hogli", "tools/hogli/tests"),
            ("packages/owners-yaml", "packages/owners-yaml/tests/test_owners.py::test_x"),
        ):
            ((_, directory, args),) = _PP.runs([target], repo_root=None)
            self.assertEqual(directory, ".")
            self.assertEqual(args, ["-v", "-c", f"{tool}/pyproject.toml", "--rootdir", ".", target])
            self.assertIn("[tool.pytest.ini_options]", (_ROOT / tool / "pyproject.toml").read_text())

    def test_the_other_stamphog_tests_stay_with_the_products(self) -> None:
        ((group, _, _),) = _PP.runs(["products/stamphog/backend/tests/test_api.py"], repo_root=None)
        self.assertEqual(group, "products")


if __name__ == "__main__":
    unittest.main()

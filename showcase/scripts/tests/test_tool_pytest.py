"""Unit tests for tool_pytest.py and its exclusion list."""

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import unittest

SHOWCASE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(SHOWCASE / d) for d in ("tools", "scripts", "pytest_plugins")]

import tool_pytest  # noqa: E402
import tool_exclusions  # noqa: E402
import collection_identity  # noqa: E402
import pytest_attested_exclusions as shared_exclusions  # noqa: E402


class ToolPytestTests(unittest.TestCase):
    def test_each_tool_gets_its_own_process_and_settings(self) -> None:
        runs = tool_pytest.plan(
            [
                "tools/query-performance-ai/query_performance_ai/tests/test_gateway.py",
                "products/stamphog/packages/pr-approval-agent/test_gateway.py",
                "tools/hogli-commands/hogli_commands/tests/test_b.py",
                "tools/hogli-commands/hogli_commands/tests/test_a.py",
                "tools/hogli/tests/test_cli.py",
            ]
        )
        self.assertEqual(
            [r.group for r in runs],
            ["tool_hogli", "tool_hogli_commands", "tool_query_performance_ai", "tool_pr_approval_agent"],
        )
        self.assertEqual(runs[0].args, ("-v", *tool_pytest.HOGLI_FLAGS, "tools/hogli/tests/test_cli.py"))
        self.assertEqual(
            runs[1].args,
            (
                "-v",
                "tools/hogli-commands/hogli_commands/tests/test_a.py",
                "tools/hogli-commands/hogli_commands/tests/test_b.py",
            ),
        )

    def test_a_target_of_no_tool_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "posthog/test/test_x.py"):
            tool_pytest.plan(["tools/hogli/tests/test_cli.py", "posthog/test/test_x.py"])

    def test_a_run_of_the_whole_suite_takes_the_default_globs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("t/test_a.py", "t/sub/test_b.py", "t/helper.py", "bin/test_c.py", "bin/test_not_ours.py"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).touch()
            default = ["--default-targets", "t/**/test_*.py bin/test_c.py"]
            whole = ["bin/test_c.py", "t/sub/test_b.py", "t/test_a.py"]
            self.assertEqual(tool_pytest.with_default([*default, "@"], root, {}), whole)
            self.assertEqual(tool_pytest.with_default([*default, "@list"], root, {}), ["@list"])
            self.assertEqual(tool_pytest.with_default(["t/test_a.py"], root, {}), ["t/test_a.py"])
            listed = root / "list"
            for env, want in (
                ({"ENACT_TARGETS_FILE": str(listed)}, ["t/test_a.py"]),
                ({"ENACT_TARGETS_FILE": "gone"}, None),
            ):
                listed.write_text("t/test_a.py\n")
                args = tool_pytest.with_default([*default, "@"], root, env)
                if want:
                    self.assertEqual(tool_pytest.shared.resolve_targets(args, env, "1"), want)
                else:
                    with self.assertRaises(tool_pytest.shared.TargetResolutionError):
                        tool_pytest.shared.resolve_targets(args, env, "1")
            with self.assertRaisesRegex(ValueError, "gone/test_"):
                tool_pytest.with_default(["--default-targets", "gone/test_*.py", "@"], root, {})

    def test_the_tools_list_replaces_the_shared_one_and_leaves_it_alone(self) -> None:
        plugins = tool_pytest.plugins({})
        self.assertIn("tool_exclusions", plugins)
        self.assertNotIn("pytest_attested_exclusions", plugins)
        self.assertNotEqual(shared_exclusions.POLICY_ID, tool_exclusions.POLICY_ID)

        kept = SimpleNamespace(nodeid="tools/hogli/tests/test_cli.py::test_x")
        left_out = SimpleNamespace(nodeid=next(iter(tool_exclusions.EXACT_EXCLUDED_NODEIDS)))
        items, attested = [kept, left_out], {}
        config = SimpleNamespace()
        config.hook = SimpleNamespace(
            pytest_deselected=lambda items: attested.update(config._enact_attested_deselections)
        )
        tool_exclusions.pytest_collection_modifyitems(config, items)
        self.assertEqual(items, [kept])
        policy = (tool_exclusions.POLICY_ID, tool_exclusions.POLICY_DIGEST)
        self.assertEqual(attested, {left_out.nodeid: policy})
        self.assertEqual(config._enact_active_collection_policies, dict([policy]))
        self.assertEqual(
            tool_exclusions.collection_identity(),
            collection_identity._digest_json({"schema": 1, "ci": True, "markexpr": "", "policies": [list(policy)]}),
        )


if __name__ == "__main__":
    unittest.main()

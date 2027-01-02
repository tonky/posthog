"""Unit tests for tool_pytest.py and its exclusion list."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import unittest

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
SHOWCASE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(SHOWCASE / d) for d in ("tools", "scripts", "pytest_plugins")]

import tool_pytest  # noqa: E402
import tool_exclusions  # noqa: E402
import collection_identity  # noqa: E402
import collection_identity_inputs  # noqa: E402
import pytest_attested_exclusions as shared_exclusions  # noqa: E402

SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _mirror_recorder_digest(
    policies: dict[str, str],
    *,
    inputs_digest: str,
    mode_independent: set[str],
    ci_active: bool,
    markexpr: str = "",
) -> str:
    """Mirror `crates/enact-runner/recorders/python/pytest_footprint.py` `schema: 2` formula."""
    clean_markexpr = markexpr.strip()
    effective = dict(policies)
    if clean_markexpr:
        raw_mark = json.dumps(
            {"kind": "markexpr", "markexpr": clean_markexpr, "ci": bool(ci_active)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        effective[f"markexpr:{clean_markexpr}"] = f"sha256:{hashlib.sha256(raw_mark).hexdigest()}"
    payload: dict[str, object] = {
        "schema": 2,
        "markexpr": clean_markexpr,
        "collection_inputs": inputs_digest,
        "policies": sorted([pid, pdig] for pid, pdig in effective.items()),
    }
    if not all(pid in mode_independent for pid in effective):
        payload["ci"] = bool(ci_active)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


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
        for run in runs:
            self.assertNotIn("-m", run.args)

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
        config = SimpleNamespace(rootpath=OVERLAY_ROOT)
        config.hook = SimpleNamespace(
            pytest_deselected=lambda items: attested.update(config._enact_attested_deselections)
        )
        tool_exclusions.pytest_configure(config)
        tool_exclusions.pytest_collection_modifyitems(config, items)
        self.assertEqual(items, [kept])
        policy = (tool_exclusions.POLICY_ID, tool_exclusions.POLICY_DIGEST)
        self.assertEqual(attested, {left_out.nodeid: policy})
        self.assertEqual(config._enact_active_collection_policies, dict([policy]))
        self.assertNotIn(
            collection_identity.VENDOR_GATE_POLICY_ID,
            config._enact_active_collection_policies,
        )
        self.assertIn(tool_exclusions.POLICY_ID, config._enact_mode_independent_policies)

        expected_inputs = collection_identity_inputs.compute_collection_inputs_digest(OVERLAY_ROOT)
        self.assertEqual(config._enact_collection_inputs_digest, expected_inputs)

        expected_empty = _mirror_recorder_digest(
            dict([policy]),
            inputs_digest=expected_inputs,
            mode_independent=config._enact_mode_independent_policies,
            ci_active=False,
            markexpr="",
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            local_cid = tool_exclusions.collection_identity(repo_root=OVERLAY_ROOT)
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True):
            ci_cid = tool_exclusions.collection_identity(repo_root=OVERLAY_ROOT)
        self.assertEqual(local_cid, expected_empty)
        self.assertEqual(ci_cid, expected_empty)
        self.assertRegex(local_cid, SHA256_RE)

        # Non-empty markexpr makes the effective policy set mode-dependent (matches recorder).
        markexpr = "not slow"
        with mock.patch.dict(os.environ, {}, clear=True):
            local_marked = tool_exclusions.collection_identity(repo_root=OVERLAY_ROOT, markexpr=markexpr)
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True):
            ci_marked = tool_exclusions.collection_identity(repo_root=OVERLAY_ROOT, markexpr=markexpr)
        self.assertEqual(
            local_marked,
            _mirror_recorder_digest(
                dict([policy]),
                inputs_digest=expected_inputs,
                mode_independent=config._enact_mode_independent_policies,
                ci_active=False,
                markexpr=markexpr,
            ),
        )
        self.assertEqual(
            ci_marked,
            _mirror_recorder_digest(
                dict([policy]),
                inputs_digest=expected_inputs,
                mode_independent=config._enact_mode_independent_policies,
                ci_active=True,
                markexpr=markexpr,
            ),
        )
        self.assertNotEqual(local_marked, ci_marked)

    def test_cli_matches_locally_and_in_ci_and_cue_inputs_stay_synced(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        ci_env = dict(base_env, GITHUB_ACTIONS="true")
        script = str(SHOWCASE / "tools" / "tool_exclusions.py")
        proc_local = subprocess.run(
            [sys.executable, script],
            cwd=OVERLAY_ROOT,
            env=base_env,
            capture_output=True,
            text=True,
            check=False,
        )
        proc_ci = subprocess.run(
            [sys.executable, script],
            cwd=OVERLAY_ROOT,
            env=ci_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_local.returncode, 0, proc_local.stderr)
        self.assertEqual(proc_ci.returncode, 0, proc_ci.stderr)
        local_lines = proc_local.stdout.splitlines()
        ci_lines = proc_ci.stdout.splitlines()
        self.assertEqual(len(local_lines), 1)
        self.assertEqual(local_lines, ci_lines)
        self.assertRegex(local_lines[0], SHA256_RE)
        self.assertEqual(local_lines[0], tool_exclusions.collection_identity(repo_root=OVERLAY_ROOT, ci=False))

        comp_cue = (OVERLAY_ROOT / ".enact" / "comp_py_tools.cue").read_text(encoding="utf-8")
        m = re.search(
            r"collection_identity:\s*\{.*?inputs:\s*\[(.*?)\]",
            comp_cue,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "collection_identity.inputs missing from .enact/comp_py_tools.cue")
        cue_inputs = re.findall(r'"([^"]+)"', m.group(1))
        self.assertEqual(
            cue_inputs,
            [*collection_identity_inputs.COLLECTION_INPUTS, "showcase/tools/tool_exclusions.py"],
        )


if __name__ == "__main__":
    unittest.main()

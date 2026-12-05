"""Unit tests for the stdlib-only PostHog `products:test` collection_identity producer."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
PLUGINS_DIR = SCRIPTS_DIR.parent / "pytest_plugins"
for _p in (SCRIPTS_DIR, PLUGINS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import collection_identity as ci_mod  # noqa: E402
import pytest_empty_operand_guard as guard  # noqa: E402

SCRIPT_PATH = SCRIPTS_DIR / "collection_identity.py"
SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

SAMPLE_CLOUD_UTILS = '''"""Synthetic posthog/cloud_utils.py fixture."""

import os


def is_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") is not None
'''

SAMPLE_CONFTEST = '''"""Synthetic posthog/conftest.py fixture."""

import os


def is_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") is not None


def _gate_vendor_credential_tests(config, items) -> None:
    """Deselect vendor credential tests in CI."""
    gated = [
        (item, marker)
        for item in items
        if (marker := item.get_closest_marker("requires_vendor_credentials")) is not None
    ]
    if not gated:
        return
    if is_ci():
        deselected = {id(item) for item, _ in gated}
        config.hook.pytest_deselected(items=[item for item, _ in gated])
        items[:] = [item for item in items if id(item) not in deselected]
        return
'''


def _write_repo_fixture(
    root: Path,
    *,
    conftest_src: str = SAMPLE_CONFTEST,
    cloud_utils_src: str | None = SAMPLE_CLOUD_UTILS,
) -> tuple[Path, Path]:
    posthog_dir = root / "posthog"
    posthog_dir.mkdir(parents=True, exist_ok=True)
    conftest = posthog_dir / "conftest.py"
    conftest.write_text(conftest_src, encoding="utf-8")
    cloud_utils = posthog_dir / "cloud_utils.py"
    if cloud_utils_src is not None:
        cloud_utils.write_text(cloud_utils_src, encoding="utf-8")
    return conftest, cloud_utils


def _runtime_collection_identity(conftest_path: Path, *, markexpr: str = "") -> str:
    """Compute the exact digest the runtime pytest plugins produce by importing `conftest_path`
    and calling `pytest_empty_operand_guard._vendor_gate_policy_digest` + `pytest_footprint`'s
    schema-1 formula."""
    spec = importlib.util.spec_from_file_location("_test_synth_conftest", conftest_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    pdig = guard._vendor_gate_policy_digest(module._gate_vendor_credential_tests, True)
    assert pdig is not None
    policies: dict[str, str] = {guard.VENDOR_GATE_POLICY_ID: pdig}
    clean_markexpr = markexpr.strip()
    if clean_markexpr:
        raw_mark = json.dumps(
            {"kind": "markexpr", "markexpr": clean_markexpr, "ci": True},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        policies[f"markexpr:{clean_markexpr}"] = f"sha256:{hashlib.sha256(raw_mark).hexdigest()}"

    raw = json.dumps(
        {
            "schema": 1,
            "ci": True,
            "markexpr": clean_markexpr,
            "policies": sorted([pid, d] for pid, d in policies.items()),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _clean_env(overrides: dict[str, str]) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS")}
    base.update(overrides)
    return base


class TestCollectionIdentity(unittest.TestCase):
    def test_env_matrix_matches_posthog_cloud_utils_is_ci_parity(self) -> None:
        """Sol's 4-case env matrix (`162-sol`): exact parity with `posthog.cloud_utils.is_ci()`."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conftest, _ = _write_repo_fixture(root)
            expected = _runtime_collection_identity(conftest)
            self.assertRegex(expected, SHA256_RE)

            cases = [
                ({}, False),
                ({"CI": "true"}, False),
                ({"CI": "false", "GITHUB_ACTIONS": "true"}, True),
                ({"CI": "true", "GITHUB_ACTIONS": "true"}, True),
            ]
            for env_overrides, expect_active in cases:
                with self.subTest(env=env_overrides):
                    self.assertEqual(ci_mod.is_ci_env(env_overrides), expect_active)
                    proc = subprocess.run(
                        [sys.executable, str(SCRIPT_PATH)],
                        cwd=root,
                        env=_clean_env(env_overrides),
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if expect_active:
                        self.assertEqual(proc.returncode, 0, proc.stderr)
                        self.assertEqual(proc.stdout.strip(), expected)
                    else:
                        self.assertNotEqual(proc.returncode, 0)
                        self.assertEqual(proc.stdout.strip(), "")
                        self.assertIn("GITHUB_ACTIONS", proc.stderr)

    def test_changes_digest_when_gate_function_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conftest, _ = _write_repo_fixture(root)
            d1 = ci_mod.compute_collection_identity(conftest)

            mutated = SAMPLE_CONFTEST.replace(
                '"requires_vendor_credentials"',
                '"requires_vendor_credentials_v2"',
            )
            conftest.write_text(mutated, encoding="utf-8")
            d2 = ci_mod.compute_collection_identity(conftest)
            self.assertRegex(d2, SHA256_RE)
            self.assertNotEqual(d1, d2)
            self.assertEqual(d2, _runtime_collection_identity(conftest))

    def test_markexpr_matches_runtime_formula(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conftest, _ = _write_repo_fixture(root)
            d_empty = ci_mod.compute_collection_identity(conftest, markexpr="")
            d_marked = ci_mod.compute_collection_identity(conftest, markexpr="not slow")
            self.assertNotEqual(d_empty, d_marked)
            self.assertEqual(d_marked, _runtime_collection_identity(conftest, markexpr="not slow"))

    def test_fails_closed_when_conftest_missing_or_lacks_gate_function(self) -> None:
        env = _clean_env({"GITHUB_ACTIONS": "true"})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Missing posthog/conftest.py (even if cloud_utils.py exists)
            (root / "posthog").mkdir(parents=True)
            (root / "posthog" / "cloud_utils.py").write_text(SAMPLE_CLOUD_UTILS, encoding="utf-8")
            proc_missing = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_missing.returncode, 0)
            self.assertEqual(proc_missing.stdout.strip(), "")
            self.assertIn("not found", proc_missing.stderr)

            # 2. Present posthog/conftest.py without _gate_vendor_credential_tests
            (root / "posthog" / "conftest.py").write_text(
                "def other_helper():\n    return 1\n", encoding="utf-8"
            )
            proc_absent = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_absent.returncode, 0)
            self.assertEqual(proc_absent.stdout.strip(), "")
            self.assertIn("_gate_vendor_credential_tests", proc_absent.stderr)

    def test_fails_closed_when_cloud_utils_missing_or_is_ci_mutated(self) -> None:
        env = _clean_env({"GITHUB_ACTIONS": "true"})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, cloud_utils = _write_repo_fixture(root, cloud_utils_src=None)

            # 1. Missing posthog/cloud_utils.py
            proc_missing = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_missing.returncode, 0)
            self.assertEqual(proc_missing.stdout.strip(), "")
            self.assertIn("cloud_utils", proc_missing.stderr)

            # 2. Mutated is_ci() predicate (e.g. switched to CI instead of GITHUB_ACTIONS)
            cloud_utils.write_text(
                'import os\ndef is_ci() -> bool:\n    return os.environ.get("CI") is not None\n',
                encoding="utf-8",
            )
            proc_mutated = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_mutated.returncode, 0)
            self.assertEqual(proc_mutated.stdout.strip(), "")
            self.assertIn("GITHUB_ACTIONS", proc_mutated.stderr)


if __name__ == "__main__":
    unittest.main()

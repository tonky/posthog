"""Unit tests for showcase/scripts/pyrefly_scope.py."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pyrefly_scope as ps  # noqa: E402


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _setup_repo(
    tmp: Path,
    *,
    base_sha: str = "a" * 40,
    with_baseline: bool = True,
    pyrefly_version: str = "1.5.2",
) -> tuple[Path, Path, Path]:
    config_path = _write(tmp, "pyrefly.toml", 'python-version = "3.14"\n')
    _write(tmp, "pyproject.toml", '[project]\nname = "posthog"\n')
    _write(tmp, "uv.lock", "version = 1\n")
    baseline_dir = tmp / ".enact/state/pyrefly-baseline"
    if with_baseline:
        _write(
            tmp,
            ".enact/state/pyrefly-baseline/baseline.json",
            json.dumps({"min_severity": "error", "errors": []}),
        )
        ps.write_baseline_meta(
            repo_root=tmp,
            baseline_dir=baseline_dir,
            config_path=config_path,
            base_sha=base_sha,
            pyrefly_version=pyrefly_version,
        )
    return tmp, config_path, baseline_dir


class TestPyreflyScope(unittest.TestCase):
    def test_leaf_edit_scopes_to_single_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "products/cdp/backend/test_leaf.py", "x: int = 1\n")
            _write(root, "posthog/unrelated.py", "y: str = 'ok'\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["products/cdp/backend/test_leaf.py"],
                changed_base_files=["products/cdp/backend/test_leaf.py"],
            )
            self.assertEqual(plan.mode, "scoped")
            self.assertTrue(plan.use_baseline)
            self.assertEqual(plan.files, ["products/cdp/backend/test_leaf.py"])

    def test_multi_hop_init_reexport_chain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/pkg/inner/leaf.py", "def get_quota() -> str:\n    return 'x'\n")
            _write(
                root,
                "posthog/pkg/inner/__init__.py",
                "from .leaf import get_quota\n__all__ = ['get_quota']\n",
            )
            _write(
                root,
                "posthog/pkg/__init__.py",
                "from posthog.pkg.inner import get_quota\n__all__ = ['get_quota']\n",
            )
            _write(
                root,
                "products/billing/caller.py",
                "from posthog.pkg import get_quota\ndef f() -> int:\n    return get_quota() - 1\n",
            )
            _write(root, "products/billing/other.py", "z = 42\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/pkg/inner/leaf.py"],
                changed_base_files=["posthog/pkg/inner/leaf.py"],
            )
            self.assertEqual(plan.mode, "scoped")
            self.assertTrue(plan.use_baseline)
            self.assertEqual(
                plan.files,
                [
                    "posthog/pkg/__init__.py",
                    "posthog/pkg/inner/__init__.py",
                    "posthog/pkg/inner/leaf.py",
                    "products/billing/caller.py",
                ],
            )

    def test_base_vs_head_rename_or_deletion_includes_old_importer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            # posthog/old_mod.py was renamed to posthog/new_mod.py (old_mod no longer exists in HEAD).
            _write(root, "posthog/new_mod.py", "def helper() -> int:\n    return 1\n")
            _write(
                root,
                "products/app/consumer.py",
                "from posthog.old_mod import helper\nx = helper()\n",
            )

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/new_mod.py"],
                changed_base_files=["posthog/old_mod.py"],
            )
            self.assertEqual(plan.mode, "scoped")
            self.assertTrue(plan.use_baseline)
            self.assertEqual(
                plan.files,
                ["posthog/new_mod.py", "products/app/consumer.py"],
            )

    def test_stale_baseline_commit_sha_mismatch_refuses_baseline(self) -> None:
        """Opus 475 #1: baseline built at commit A, PR based on commit B != A -> full check, no stale baseline."""
        with tempfile.TemporaryDirectory() as td:
            commit_a = "a" * 40
            commit_b = "b" * 40
            root, cfg, bdir = _setup_repo(Path(td), base_sha=commit_a)
            _write(root, "posthog/mod.py", "x = 1\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha=commit_b,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/mod.py"],
                changed_base_files=["posthog/mod.py"],
            )
            self.assertEqual(plan.mode, "need_base_baseline")
            self.assertEqual(plan.target_mode, "scoped")
            self.assertFalse(plan.use_baseline)
            self.assertIsNone(plan.baseline_path)
            self.assertIn("baseline_sha_mismatch", plan.reason)
            self.assertEqual(plan.files, ["posthog/mod.py"])

    def test_missing_baseline_falls_back_to_full_without_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td), with_baseline=False)
            _write(root, "posthog/mod.py", "x = 1\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/mod.py"],
                changed_base_files=["posthog/mod.py"],
            )
            self.assertEqual(plan.mode, "need_base_baseline")
            self.assertEqual(plan.target_mode, "scoped")
            self.assertFalse(plan.use_baseline)
            self.assertEqual(plan.reason, "baseline_missing")
            self.assertEqual(plan.files, ["posthog/mod.py"])

    def test_config_lock_or_stub_change_falls_back_to_full_with_baseline(self) -> None:
        for trigger in (
            "pyproject.toml",
            "uv.lock",
            "pyrefly.toml",
            "showcase/scripts/run_pyrefly.sh",
            "typings/custom.pyi",
        ):
            with self.subTest(trigger=trigger), tempfile.TemporaryDirectory() as td:
                root, cfg, bdir = _setup_repo(Path(td))
                _write(root, "posthog/mod.py", "x = 1\n")

                plan = ps.plan_pyrefly_run(
                    repo_root=root,
                    config_path=cfg,
                    baseline_dir=bdir,
                    base_sha="a" * 40,
                    pyrefly_version="1.5.2",
                    changed_head_files=["posthog/mod.py", trigger],
                    changed_base_files=["posthog/mod.py", trigger],
                )
                self.assertEqual(plan.mode, "full")
                self.assertTrue(plan.use_baseline)
                self.assertIn(trigger, plan.fallback_triggers)

    def test_config_hash_drift_refuses_stale_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/mod.py", "x = 1\n")
            # Mutate .enact/pyrefly.toml after baseline meta was written.
            cfg.write_text('python-version = "3.14"\n# modified\n', encoding="utf-8")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/mod.py"],
                changed_base_files=["posthog/mod.py"],
            )
            self.assertEqual(plan.mode, "need_base_baseline")
            self.assertEqual(plan.target_mode, "scoped")
            self.assertFalse(plan.use_baseline)
            self.assertEqual(plan.reason, "baseline_config_sha_mismatch")

    def test_excluded_files_only_returns_noop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/schema.py", "x = 1\n")
            _write(root, "products/warehouse_sources/sources/foo/_config.py", "y = 2\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=[
                    "posthog/schema.py",
                    "products/warehouse_sources/sources/foo/_config.py",
                ],
                changed_base_files=[
                    "posthog/schema.py",
                    "products/warehouse_sources/sources/foo/_config.py",
                ],
            )
            self.assertEqual(plan.mode, "noop")
            self.assertEqual(plan.files, [])

    def test_syntax_error_in_changed_file_triggers_full_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/broken.py", "def broken(:\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/broken.py"],
                changed_base_files=["posthog/broken.py"],
            )
            self.assertEqual(plan.mode, "full")
            self.assertTrue(plan.use_baseline)
            self.assertIn("unresolved_edges:", plan.reason)

    def test_ordinary_facade_reexport_chain_included(self) -> None:
        """489-sol #2: posthog.edge -> posthog.facade (non-__init__) -> consumer must be included."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/edge.py", "def compute() -> str:\n    return 'x'\n")
            _write(
                root,
                "posthog/facade.py",
                "from posthog.edge import compute\n__all__ = ['compute']\n",
            )
            _write(
                root,
                "products/app/consumer.py",
                "from posthog.facade import compute\nval = compute()\n",
            )
            _write(root, "products/app/unrelated.py", "z = 1\n")

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/edge.py"],
                changed_base_files=["posthog/edge.py"],
            )
            self.assertEqual(plan.mode, "scoped")
            self.assertEqual(
                plan.files,
                [
                    "posthog/edge.py",
                    "posthog/facade.py",
                    "products/app/consumer.py",
                ],
            )

    def test_closure_bound_exceeded_broadens_to_full(self) -> None:
        """489-sol #2: exceeding max_files or max_depth broadens conservatively to full."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/hop0.py", "X = 1\n")
            _write(root, "posthog/hop1.py", "from posthog.hop0 import X\n")
            _write(root, "posthog/hop2.py", "from posthog.hop1 import X\n")
            _write(root, "posthog/hop3.py", "from posthog.hop2 import X\n")

            plan_depth = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/hop0.py"],
                changed_base_files=["posthog/hop0.py"],
                max_depth=2,
            )
            self.assertEqual(plan_depth.mode, "full")
            self.assertIn("closure_bound_exceeded:depth>2", plan_depth.reason)

            plan_files = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/hop0.py"],
                changed_base_files=["posthog/hop0.py"],
                max_files=2,
            )
            self.assertEqual(plan_files.mode, "full")
            self.assertIn("closure_bound_exceeded:files>2", plan_files.reason)

    def test_stripe_mock_conftest_enumerated_when_unchanged(self) -> None:
        """489-sol #2: services/stripe-mock/tests/conftest.py is scanned when unchanged."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td))
            _write(root, "posthog/billing.py", "def charge() -> int:\n    return 1\n")
            _write(
                root,
                "services/stripe-mock/tests/conftest.py",
                "from posthog.billing import charge\nFIXTURE = charge()\n",
            )

            plan = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/billing.py"],
                changed_base_files=["posthog/billing.py"],
            )
            self.assertEqual(plan.mode, "scoped")
            self.assertEqual(
                plan.files,
                [
                    "posthog/billing.py",
                    "services/stripe-mock/tests/conftest.py",
                ],
            )

    def test_explicit_dagster_argv_unions_authoritative_repo_diff(self) -> None:
        """489-sol #2: explicit Dagster argv + --changed-from-git sees deletions and config/lock edits."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "enact")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")

            _write(repo, "pyrefly.toml", 'python-version = "3.14"\n')
            _write(repo, "pyproject.toml", '[project]\nname = "posthog"\n')
            _write(repo, "uv.lock", "version = 1\n")
            _write(repo, "posthog/dags/keep.py", "A = 1\n")
            _write(repo, "posthog/dags/removed.py", "OLD = 1\n")
            _write(repo, "products/analytics/uses_dag.py", "from posthog.dags.removed import OLD\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            base_sha = _git(repo, "rev-parse", "HEAD")

            # Seed exact baseline for base_sha
            bdir = repo / ".enact/state/pyrefly-baseline"
            _write(repo, ".enact/state/pyrefly-baseline/baseline.json", '{"min_severity":"error","errors":[]}')
            ps.write_baseline_meta(
                repo_root=repo,
                baseline_dir=bdir,
                config_path=repo / "pyrefly.toml",
                base_sha=base_sha,
                pyrefly_version="1.5.2",
            )

            # PR modifies keep.py and deletes removed.py
            _write(repo, "posthog/dags/keep.py", "A = 2\n")
            (repo / "posthog/dags/removed.py").unlink()
            _git(repo, "add", "-A", "posthog/dags/keep.py", "posthog/dags/removed.py")
            _git(repo, "commit", "-m", "pr delete")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ps.main(
                    [
                        "plan",
                        "--repo-root",
                        str(repo),
                        "--base-sha",
                        base_sha,
                        "--changed-from-git",
                        "posthog/dags/keep.py",
                    ]
                )
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["mode"], "scoped")
            self.assertEqual(
                data["files"],
                ["posthog/dags/keep.py", "products/analytics/uses_dag.py"],
            )

            # Now also edit uv.lock -> explicit Dagster argv must still see full fallback & env_changed!
            _write(repo, "uv.lock", "version = 2\n")
            _git(repo, "add", "uv.lock")
            _git(repo, "commit", "-m", "pr lock")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = ps.main(
                    [
                        "plan",
                        "--repo-root",
                        str(repo),
                        "--base-sha",
                        base_sha,
                        "--changed-from-git",
                        "posthog/dags/keep.py",
                    ]
                )
            self.assertEqual(rc2, 0)
            data2 = json.loads(buf2.getvalue())
            # Preseeded baseline matches base_sha's config/lock/manifest, so it is accepted
            # even though HEAD modified uv.lock (003-sol).
            self.assertEqual(data2["mode"], "full")
            self.assertEqual(data2["target_mode"], "full")
            self.assertTrue(data2["use_baseline"])
            self.assertTrue(data2["env_changed"])
            self.assertEqual(
                data2["comparison_mode"],
                "exact_cached_baseline",
            )
            self.assertIn("uv.lock", data2["fallback_triggers"])

    def test_config_vs_lock_change_comparison_modes(self) -> None:
        """489-sol #3: config/stub vs lockfile changes produce explicit comparison_mode."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, bdir = _setup_repo(Path(td), with_baseline=False)
            _write(root, "posthog/mod.py", "x = 1\n")

            plan_plain = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["posthog/mod.py"],
                changed_base_files=["posthog/mod.py"],
            )
            self.assertEqual(plan_plain.comparison_mode, "base_worktree_exact_env")
            self.assertFalse(plan_plain.env_changed)

            plan_cfg = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["pyrefly.toml"],
                changed_base_files=["pyrefly.toml"],
            )
            self.assertEqual(plan_cfg.target_mode, "full")
            self.assertEqual(plan_cfg.comparison_mode, "config_or_stub_changed_base_worktree")
            self.assertFalse(plan_cfg.env_changed)

            plan_lock = ps.plan_pyrefly_run(
                repo_root=root,
                config_path=cfg,
                baseline_dir=bdir,
                base_sha="a" * 40,
                pyrefly_version="1.5.2",
                changed_head_files=["uv.lock"],
                changed_base_files=["uv.lock"],
            )
            self.assertEqual(plan_lock.target_mode, "full")
            self.assertEqual(
                plan_lock.comparison_mode,
                "env_changed_base_worktree_base_venv",
            )
            self.assertTrue(plan_lock.env_changed)

    def test_shallow_clone_base_sha_resolution_and_fetch(self) -> None:
        """489-sol #1: cold --depth=1 checkout fetches missing base SHA/ref and matches full-history mirror."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            origin = root / "origin.git"
            _git(root, "init", "--bare", str(origin))

            seed = root / "seed"
            _git(root, "clone", str(origin), str(seed))
            _git(seed, "checkout", "-b", "enact")
            _git(seed, "config", "user.email", "test@example.com")
            _git(seed, "config", "user.name", "Test")
            _write(seed, "pyrefly.toml", 'python-version = "3.14"\n')
            _write(seed, "posthog/a.py", "X = 1\n")
            _copy_scripts(seed)
            _git(seed, "add", ".")
            _git(seed, "commit", "-m", "base")
            base_sha = _git(seed, "rev-parse", "HEAD")
            _git(seed, "push", "-u", "origin", "enact")

            _git(seed, "checkout", "-b", "pr-branch")
            _write(seed, "posthog/a.py", "X = 2\n")
            _git(seed, "add", "posthog/a.py")
            _git(seed, "commit", "-m", "pr")
            _git(seed, "push", "-u", "origin", "pr-branch")

            # 1) Cold --depth=1 clone with ENACT_BASE_SHA=<base_sha>
            cold1 = root / "cold1"
            _git(root, "clone", "--depth=1", "--branch", "pr-branch", f"file://{origin}", str(cold1))
            self.assertNotEqual(
                subprocess.run(
                    ["git", "cat-file", "-e", f"{base_sha}^{{commit}}"],
                    cwd=cold1,
                    capture_output=True,
                ).returncode,
                0,
            )
            env1 = _clean_git_env(ENACT_BASE_SHA=base_sha)
            out1 = _run_script(cold1, ["--resolve-base-only"], env=env1)
            self.assertEqual(out1.stdout.strip(), base_sha)
            self.assertEqual(
                subprocess.run(
                    ["git", "cat-file", "-e", f"{base_sha}^{{commit}}"],
                    cwd=cold1,
                    capture_output=True,
                ).returncode,
                0,
            )

            # 2) Cold --depth=1 clone with GITHUB_EVENT_PATH (pull_request.base.sha)
            cold2 = root / "cold2"
            _git(root, "clone", "--depth=1", "--branch", "pr-branch", f"file://{origin}", str(cold2))
            event_file = root / "event.json"
            event_file.write_text(
                json.dumps({"pull_request": {"base": {"sha": base_sha}}}),
                encoding="utf-8",
            )
            env2 = _clean_git_env(GITHUB_EVENT_PATH=str(event_file), GITHUB_BASE_REF="enact")
            out2 = _run_script(cold2, ["--resolve-base-only"], env=env2)
            self.assertEqual(out2.stdout.strip(), base_sha)

            # 3) Cold --depth=1 clone with ONLY GITHUB_BASE_REF=enact (Sol 489 #1 repro)
            cold3 = root / "cold3"
            _git(root, "clone", "--depth=1", "--branch", "pr-branch", f"file://{origin}", str(cold3))
            env3 = _clean_git_env(GITHUB_BASE_REF="enact")
            out3 = _run_script(cold3, ["--resolve-base-only"], env=env3)
            self.assertEqual(out3.stdout.strip(), base_sha)

            # 4) Host-mirror (full history) clone resolves the exact same base_sha
            mirror = root / "mirror"
            _git(root, "clone", f"file://{origin}", str(mirror))
            _git(mirror, "checkout", "pr-branch")
            out4 = _run_script(mirror, ["--resolve-base-only"], env=env2)
            self.assertEqual(out4.stdout.strip(), base_sha)

    def test_run_pyrefly_preserves_base_config_and_honors_advisory_mode(self) -> None:
        """489-sol #3 + 490-opus #2: detached base worktree preserves base pyrefly.toml & advisory mode exits 0 on type errors."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "enact")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            _write(repo, "pyrefly.toml", "# base-config-marker\n")
            _write(repo, "pyproject.toml", '[project]\nname = "posthog"\n')
            _write(repo, "uv.lock", "version = 1\n")
            _write(repo, "posthog/mod.py", "x = 1\n")
            _copy_scripts(repo)
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            base_sha = _git(repo, "rev-parse", "HEAD")

            # PR modifies pyrefly.toml
            _write(repo, "pyrefly.toml", "# head-config-marker\n")
            _git(repo, "add", "pyrefly.toml")
            _git(repo, "commit", "-m", "pr tighten config")

            # Install a fake pyrefly binary that records which config it saw in base vs head
            (repo / ".venv").mkdir()
            log_file = root / "pyrefly_calls.log"
            fake_bin = _write(
                repo,
                ".enact/state/pyrefly-venv/bin/pyrefly",
                f"""#!/usr/bin/env bash
set -euo pipefail
first_line="$(head -n 1 pyrefly.toml)"
printf '%s|%s\\n' "$PWD" "$first_line" >> "{log_file}"
for arg in "$@"; do
    if [[ "$arg" == "--update-baseline" ]]; then
        for ((i=1; i<=$#; i++)); do
            if [[ "${{!i}}" == "--baseline" ]]; then
                j=$((i+1))
                printf '{{"min_severity":"error","errors":[]}}\\n' > "${{!j}}"
            fi
        done
        exit 0
    fi
done
exit "${{FAKE_PYREFLY_EXIT:-0}}"
""",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
            _write(repo, ".enact/state/pyrefly-venv/.version", "1.5.2\n")

            head_sha = _git(repo, "rev-parse", "HEAD")

            # Advisory mode: rc=0 -> exit 0, verdict=pass
            env_pass = _clean_git_env(
                ENACT_BASE_SHA=base_sha,
                ENACT_PYREFLY_MODE="advisory",
                FAKE_PYREFLY_EXIT="0",
            )
            res_pass = _run_script(repo, [], env=env_pass, check=False)
            self.assertEqual(res_pass.returncode, 0, res_pass.stderr)
            self.assertIn(
                f"pyrefly_verdict=pass rc=0 scope=all target_mode=full comparison=config_or_stub_changed_base_worktree enforcement=advisory base_sha={base_sha} head_sha={head_sha}",
                res_pass.stderr,
            )

            # Advisory mode: rc=1 (type errors) -> exit 0, verdict=would_fail
            log_file.write_text("", encoding="utf-8")
            env_adv = _clean_git_env(
                ENACT_BASE_SHA=base_sha,
                ENACT_PYREFLY_MODE="advisory",
                FAKE_PYREFLY_EXIT="1",
            )
            res_adv = _run_script(repo, [], env=env_adv, check=False)
            self.assertEqual(res_adv.returncode, 0, res_adv.stderr)
            self.assertIn("ADVISORY mode", res_adv.stderr)
            self.assertIn(
                f"pyrefly_verdict=would_fail rc=1 scope=all target_mode=full comparison=config_or_stub_changed_base_worktree enforcement=advisory base_sha={base_sha} head_sha={head_sha}",
                res_adv.stderr,
            )

            calls = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 2, calls)
            self.assertIn("# base-config-marker", calls[0])
            self.assertIn("# head-config-marker", calls[1])

            # 498-opus #1 + 499-sol: advisory mode MUST NOT swallow non-1 exit codes (2, 3, 4, 101).
            for fatal_rc in (2, 3, 4, 101):
                with self.subTest(fatal_rc=fatal_rc):
                    env_fatal = _clean_git_env(
                        ENACT_BASE_SHA=base_sha,
                        ENACT_PYREFLY_MODE="advisory",
                        FAKE_PYREFLY_EXIT=str(fatal_rc),
                    )
                    res_fatal = _run_script(repo, [], env=env_fatal, check=False)
                    self.assertEqual(res_fatal.returncode, fatal_rc, res_fatal.stderr)
                    self.assertIn(
                        f"pyrefly_verdict=infra_error rc={fatal_rc} scope=all target_mode=full",
                        res_fatal.stderr,
                    )

            # Blocking mode: rc=1 -> exit 1, verdict=fail
            env_blk = _clean_git_env(
                ENACT_BASE_SHA=base_sha,
                ENACT_PYREFLY_MODE="blocking",
                FAKE_PYREFLY_EXIT="1",
            )
            res_blk = _run_script(repo, [], env=env_blk, check=False)
            self.assertEqual(res_blk.returncode, 1, res_blk.stderr)
            self.assertIn(
                f"pyrefly_verdict=fail rc=1 scope=all target_mode=full comparison=config_or_stub_changed_base_worktree enforcement=blocking base_sha={base_sha} head_sha={head_sha}",
                res_blk.stderr,
            )

            # Missing base SHA in advisory mode STILL fails loudly with exit 2 and verdict=infra_error!
            env_missing = _clean_git_env(
                ENACT_BASE_SHA="f" * 40,
                ENACT_PYREFLY_MODE="advisory",
            )
            res_missing = _run_script(repo, [], env=env_missing, check=False)
            self.assertEqual(res_missing.returncode, 2, res_missing.stderr)
            self.assertIn("pyrefly_verdict=infra_error rc=2", res_missing.stderr)

            # No-op diff (excluded file only) emits pyrefly_verdict=noop rc=0
            _write(repo, "posthog/schema.py", "S = 1\n")
            _git(repo, "add", "posthog/schema.py")
            _git(repo, "commit", "-m", "noop excluded")
            noop_head = _git(repo, "rev-parse", "HEAD")
            env_noop = _clean_git_env(
                ENACT_BASE_SHA=head_sha,
                ENACT_PYREFLY_MODE="advisory",
            )
            res_noop = _run_script(repo, [], env=env_noop, check=False)
            self.assertEqual(res_noop.returncode, 0, res_noop.stderr)
            self.assertIn(
                f"pyrefly_verdict=noop rc=0 scope=all target_mode=noop comparison=noop enforcement=advisory base_sha={head_sha} head_sha={noop_head}",
                res_noop.stderr,
            )

    def test_changed_lock_baseline_validation_and_base_venv_isolation(self) -> None:
        """003-sol: preseeded base baseline is accepted on changed lock; missing baseline uses base venv or fails closed."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "enact")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            _write(repo, "pyrefly.toml", 'python-version = "3.14"\n')
            _write(repo, "pyproject.toml", '[project]\nname = "posthog"\n')
            _write(repo, "uv.lock", "version = 1\nrevision = 1\n")
            _write(repo, "posthog/control.py", "value: int = 1\n")
            _copy_scripts(repo)
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            base_sha = _git(repo, "rev-parse", "HEAD")

            # Seed baseline at base_sha (before PR mutates uv.lock).
            bdir = repo / ".enact/state/pyrefly-baseline"
            _write(
                repo,
                ".enact/state/pyrefly-baseline/baseline.json",
                '{"min_severity":"error","errors":[]}\n',
            )
            ps.write_baseline_meta(
                repo_root=repo,
                baseline_dir=bdir,
                config_path=repo / "pyrefly.toml",
                base_sha=base_sha,
                pyrefly_version="1.5.2",
            )

            # PR changes only uv.lock.
            _write(repo, "uv.lock", "version = 1\nrevision = 2\n")
            _git(repo, "add", "uv.lock")
            _git(repo, "commit", "-m", "pr lock bump")
            head_sha = _git(repo, "rev-parse", "HEAD")

            # 1) Preseeded base baseline matches base_sha:uv.lock -> accepted!
            plan_ok = ps.plan_pyrefly_run(
                repo_root=repo,
                config_path=repo / "pyrefly.toml",
                baseline_dir=bdir,
                base_sha=base_sha,
                pyrefly_version="1.5.2",
                changed_head_files=["uv.lock"],
                changed_base_files=["uv.lock"],
            )
            self.assertEqual(plan_ok.mode, "full")
            self.assertTrue(plan_ok.use_baseline)
            self.assertTrue(plan_ok.env_changed)
            self.assertEqual(plan_ok.comparison_mode, "exact_cached_baseline")

            # 2) Tampered baseline whose lock_sha256 matches candidate instead of base -> rejected!
            meta_file = bdir / "meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["lock_sha256"] = ps.sha256_file(repo / "uv.lock")
            meta_file.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            plan_bad = ps.plan_pyrefly_run(
                repo_root=repo,
                config_path=repo / "pyrefly.toml",
                baseline_dir=bdir,
                base_sha=base_sha,
                pyrefly_version="1.5.2",
                changed_head_files=["uv.lock"],
                changed_base_files=["uv.lock"],
            )
            self.assertEqual(plan_bad.mode, "need_base_baseline")
            self.assertFalse(plan_bad.use_baseline)
            self.assertEqual(plan_bad.reason, "baseline_lock_sha_mismatch")
            self.assertEqual(plan_bad.comparison_mode, "env_changed_base_worktree_base_venv")

            # Remove preseeded baseline to test missing-baseline behavior in run_pyrefly.sh.
            shutil.rmtree(bdir)

            # Create distinct base-env and candidate-env markers.
            base_venv = root / "base-env"
            cand_venv = root / "candidate-env"
            for venv_dir, tag in ((base_venv, "base"), (cand_venv, "candidate")):
                py = _write(venv_dir, "bin/python", "#!/usr/bin/env bash\nexit 0\n")
                py.chmod(py.stat().st_mode | stat.S_IXUSR)
                _write(venv_dir, "marker.txt", f"{tag}\n")
            (repo / ".venv").symlink_to(cand_venv)

            # Fake pyrefly that records which venv marker it sees and returns rc=1 under candidate venv.
            log_file = root / "pyrefly_env_calls.log"
            fake_bin = _write(
                repo,
                ".enact/state/pyrefly-venv/bin/pyrefly",
                f"""#!/usr/bin/env bash
set -euo pipefail
marker="$(cat .venv/marker.txt 2>/dev/null || echo missing)"
printf '%s|%s\\n' "$PWD" "$marker" >> "{log_file}"
for arg in "$@"; do
    if [[ "$arg" == "--update-baseline" ]]; then
        for ((i=1; i<=$#; i++)); do
            if [[ "${{!i}}" == "--baseline" ]]; then
                j=$((i+1))
                if [[ "$marker" == "base" ]]; then
                    printf '{{"min_severity":"error","errors":[]}}\\n' > "${{!j}}"
                else
                    printf '{{"min_severity":"error","errors":[{{"name":"bad-assignment"}}]}}\\n' > "${{!j}}"
                fi
            fi
        done
        exit 0
    fi
done
if [[ "$marker" == "candidate" ]]; then
    # If baseline already suppressed bad-assignment (false negative), exit 0; else exit 1.
    for ((i=1; i<=$#; i++)); do
        if [[ "${{!i}}" == "--baseline" ]]; then
            j=$((i+1))
            if grep -q 'bad-assignment' "${{!j}}"; then
                exit 0
            fi
        fi
    done
    exit 1
fi
exit 0
""",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
            _write(repo, ".enact/state/pyrefly-venv/.version", "1.5.2\n")

            # 3) Missing baseline + ENACT_PYREFLY_BASE_VENV -> evaluates base under base venv, catches error!
            env_with_base = _clean_git_env(
                ENACT_BASE_SHA=base_sha,
                ENACT_PYREFLY_MODE="advisory",
                ENACT_PYREFLY_BASE_VENV=str(base_venv),
            )
            res_base = _run_script(repo, [], env=env_with_base, check=False)
            self.assertEqual(res_base.returncode, 0, res_base.stderr)
            self.assertIn(
                f"pyrefly_verdict=would_fail rc=1 scope=all target_mode=full comparison=env_changed_base_worktree_base_venv enforcement=advisory base_sha={base_sha} head_sha={head_sha}",
                res_base.stderr,
            )
            calls = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 2, calls)
            self.assertTrue(calls[0].endswith("|base"), calls)
            self.assertTrue(calls[1].endswith("|candidate"), calls)

            # 4) Missing baseline + fake uv on PATH -> provisions isolated base venv via uv sync!
            log_file.write_text("", encoding="utf-8")
            fake_uv_dir = root / "fake-bin"
            uv_log = root / "uv_calls.log"
            fake_uv = _write(
                fake_uv_dir,
                "uv",
                f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s|%s|%s\\n' "$PWD" "${{UV_PROJECT_ENVIRONMENT:-}}" "$*" >> "{uv_log}"
mkdir -p "${{UV_PROJECT_ENVIRONMENT}}/bin"
printf '#!/usr/bin/env bash\\nexit 0\\n' > "${{UV_PROJECT_ENVIRONMENT}}/bin/python"
chmod +x "${{UV_PROJECT_ENVIRONMENT}}/bin/python"
printf 'base\\n' > "${{UV_PROJECT_ENVIRONMENT}}/marker.txt"
""",
            )
            fake_uv.chmod(fake_uv.stat().st_mode | stat.S_IXUSR)
            env_uv = _clean_git_env(
                ENACT_BASE_SHA=base_sha,
                ENACT_PYREFLY_MODE="advisory",
                PATH=f"{fake_uv_dir}:{os.environ.get('PATH', '')}",
            )
            res_uv = _run_script(repo, [], env=env_uv, check=False)
            self.assertEqual(res_uv.returncode, 0, res_uv.stderr)
            self.assertIn(
                f"pyrefly_verdict=would_fail rc=1 scope=all target_mode=full comparison=env_changed_base_worktree_base_venv enforcement=advisory base_sha={base_sha} head_sha={head_sha}",
                res_uv.stderr,
            )
            self.assertIn("sync --frozen --dev", uv_log.read_text(encoding="utf-8"))

            # 5) Missing baseline + failing uv -> fails closed with baseline_env_unavailable (exit 2), NEVER false pass!
            fake_uv.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
            res_fail = _run_script(repo, [], env=env_uv, check=False)
            self.assertEqual(res_fail.returncode, 2, res_fail.stderr)
            self.assertIn(
                f"pyrefly_verdict=infra_error rc=2 scope=all target_mode=full comparison=baseline_env_unavailable enforcement=advisory base_sha={base_sha} head_sha={head_sha}",
                res_fail.stderr,
            )


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _copy_scripts(repo: Path) -> None:
    dst = repo / "showcase/scripts"
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("pyrefly_scope.py", "run_pyrefly.sh"):
        src = SCRIPTS_DIR / name
        target = dst / name
        shutil.copy2(src, target)
        if name.endswith(".sh"):
            target.chmod(target.stat().st_mode | stat.S_IXUSR)


def _clean_git_env(**extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("ENACT_", "GITHUB_"))
    }
    env.update(extra)
    return env


def _run_script(
    repo: Path,
    args: list[str],
    *,
    env: dict[str, str],
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "showcase/scripts/run_pyrefly.sh", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=check,
    )


if __name__ == "__main__":
    unittest.main()

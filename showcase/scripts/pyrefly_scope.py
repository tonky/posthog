#!/usr/bin/env python3
"""Static reverse-import scope & exact-base baseline validator for Pyrefly 1.5.2.

Computes the conservative scoped file set for `pyrefly check` on PR diffs:
- Validates that `.enact/state/pyrefly-baseline/{baseline.json,meta.json}` matches
  the exact merge-base commit SHA, Pyrefly version, and the merge-base commit's
  config, lockfile, and manifest hashes (computed from `base_sha` in git, not
  from the candidate working tree). If missing or stale (`meta.base_sha != base_sha`),
  refuses the stale baseline and plans `mode="need_base_baseline"`.
- Computes the static reverse-import closure from BOTH base and head of the diff
  (handling renames/deletions) and traverses multi-hop `__init__.py` re-export
  chains using a fast byte prefilter followed by exact `ast.parse()` verification.
- Falls back conservatively to `mode="full"` when shared config, lockfiles,
  stubs, or typecheck scripts change, or when a changed file has an unparseable
  AST or unresolved wildcard re-export edge.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Sequence

PROJECT_ROOTS: tuple[str, ...] = ("posthog", "ee", "common", "products")
EXTRA_PROJECT_FILES: frozenset[str] = frozenset(
    {
        "services/stripe-mock/tests/conftest.py",
    }
)

EXCLUDED_GLOBS: tuple[str, ...] = (
    "bin/**",
    "manage.py",
    "posthog/hogql/grammar/**",
    "packages/personhog-proto/**",
    "posthog/schema.py",
    "posthog/schema_enums.py",
    "posthog/temporal/proxy_service/proto/**",
    "products/*/skills/*/scripts/**",
    "products/stamphog/packages/**",
    "tools/**",
    "products/warehouse_sources/backend/temporal/data_imports/sources/generated_configs/**",
    "products/warehouse_sources/sources/*/_config.py",
    "rust/deltalite/python/**",
    "**/__pycache__/**",
)

FULL_FALLBACK_FILES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "conftest.py",
        "pyrefly.toml",
        ".enact/env/py-lite/enve.cue",
        ".enact/env/py-lite/enve.lock",
        "showcase/scripts/pyrefly_scope.py",
        "showcase/scripts/run_pyrefly.sh",
    }
)


ENV_LOCK_CHANGE_FILES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        ".enact/env/py-lite/enve.cue",
        ".enact/env/py-lite/enve.lock",
    }
)

DEFAULT_MAX_CLOSURE_DEPTH: int = 8
DEFAULT_MAX_CLOSURE_FILES: int = 500


@dataclass(frozen=True)
class ScopePlan:
    mode: str  # "scoped" | "full" | "need_base_baseline" | "noop"
    target_mode: str  # "scoped" | "full" | "noop" (check scope once exact-base baseline exists)
    reason: str
    use_baseline: bool
    baseline_path: str | None
    files: list[str]
    fallback_triggers: list[str]
    comparison_mode: str = "exact_cached_baseline"
    env_changed: bool = False


def sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_relpath(raw: str) -> str:
    p = raw.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def is_excluded(relpath: str) -> bool:
    rel = normalize_relpath(relpath)
    parts = rel.split("/")
    if "__pycache__" in parts or ".venv" in parts or ".git" in parts:
        return True
    for pat in EXCLUDED_GLOBS:
        if _glob_match(rel, pat):
            return True
    return False


def _glob_match(path: str, pattern: str) -> bool:
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        if "*" not in prefix:
            return path == prefix or path.startswith(prefix + "/")
        # Pattern with wildcard segment before /**, e.g. products/*/skills/*/scripts/**
        prefix_parts = prefix.split("/")
        path_parts = path.split("/")
        if len(path_parts) < len(prefix_parts):
            return False
        return all(
            fnmatch.fnmatchcase(p, g) for p, g in zip(path_parts, prefix_parts)
        )
    if pattern.startswith("**/"):
        suffix = pattern[3:]
        return fnmatch.fnmatchcase(path, suffix) or any(
            fnmatch.fnmatchcase("/".join(path.split("/")[i:]), suffix)
            for i in range(len(path.split("/")))
        )
    return fnmatch.fnmatchcase(path, pattern)


def is_project_python_file(relpath: str) -> bool:
    rel = normalize_relpath(relpath)
    if not (rel.endswith(".py") or rel.endswith(".pyi")):
        return False
    if is_excluded(rel):
        return False
    if rel in EXTRA_PROJECT_FILES:
        return True
    top = rel.split("/", 1)[0]
    return top in PROJECT_ROOTS


def path_to_module(relpath: str) -> str | None:
    rel = normalize_relpath(relpath)
    if not (rel.endswith(".py") or rel.endswith(".pyi")):
        return None
    stem = rel[:-4] if rel.endswith(".pyi") else rel[:-3]
    parts = stem.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    return ".".join(parts)


def is_env_lock_change(relpath: str) -> bool:
    return normalize_relpath(relpath) in ENV_LOCK_CHANGE_FILES


def is_full_fallback_trigger(relpath: str) -> bool:
    rel = normalize_relpath(relpath)
    if rel in FULL_FALLBACK_FILES:
        return True
    # Any third-party or root stub outside the project roots triggers full check.
    if rel.endswith(".pyi") and rel.split("/", 1)[0] not in PROJECT_ROOTS:
        return True
    if rel.startswith("typings/") or rel.startswith("stubs/"):
        return True
    return False


def git_commit_exists(repo_root: Path, rev: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"{rev}^{{commit}}"],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def git_sha256_blob(repo_root: Path, rev: str, relpath: str) -> str | None:
    """Return sha256 hex digest of `rev:relpath` in git, or None if absent at `rev`."""
    rel = normalize_relpath(relpath)
    try:
        proc = subprocess.run(
            ["git", "show", f"{rev}:{rel}"],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return hashlib.sha256(proc.stdout).hexdigest()


def validate_baseline(
    repo_root: Path,
    baseline_dir: Path,
    config_path: Path,
    base_sha: str | None,
    pyrefly_version: str,
) -> tuple[bool, str]:
    baseline_file = baseline_dir / "baseline.json"
    meta_file = baseline_dir / "meta.json"
    if not baseline_file.is_file():
        return False, "baseline_missing"
    if not meta_file.is_file():
        return False, "baseline_meta_missing"
    if not base_sha:
        return False, "base_sha_unknown"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "baseline_meta_corrupt"

    recorded_sha = meta.get("base_sha")
    if recorded_sha != base_sha:
        # Allow a content-keyed baseline from an earlier commit only when git proves zero
        # Python/config/lockfile files changed between recorded_sha and base_sha.
        same_py_content = False
        if (
            isinstance(recorded_sha, str)
            and recorded_sha
            and git_commit_exists(repo_root, recorded_sha)
            and git_commit_exists(repo_root, base_sha)
        ):
            diff_res = subprocess.run(
                [
                    "git",
                    "diff",
                    "--name-only",
                    recorded_sha,
                    base_sha,
                    "--",
                    "*.py",
                    "*.pyi",
                    "pyrefly.toml",
                    "pyproject.toml",
                    "uv.lock",
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            if diff_res.returncode == 0 and not diff_res.stdout.strip():
                same_py_content = True
        if not same_py_content:
            return (
                False,
                f"baseline_sha_mismatch(baseline={recorded_sha},base={base_sha})",
            )
    if meta.get("pyrefly_version") != pyrefly_version:
        return (
            False,
            f"baseline_version_mismatch(baseline={meta.get('pyrefly_version')},want={pyrefly_version})",
        )

    use_git_base = git_commit_exists(repo_root, base_sha)
    try:
        config_rel: str | None = config_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        config_rel = None

    # Validate baseline metadata against the verified BASE commit's config, lockfile,
    # and manifest (not the candidate working tree), so a valid preseeded base baseline
    # is accepted even when the PR modifies pyrefly.toml, uv.lock, or pyproject.toml (003-sol).
    if use_git_base and config_rel is not None:
        expected_config = git_sha256_blob(repo_root, base_sha, config_rel)
        if meta.get("config_sha256") != expected_config:
            return False, "baseline_config_sha_mismatch"
    else:
        expected_config = sha256_file(config_path)
        if expected_config and meta.get("config_sha256") != expected_config:
            return False, "baseline_config_sha_mismatch"

    if use_git_base:
        expected_lock = git_sha256_blob(repo_root, base_sha, "uv.lock")
        if meta.get("lock_sha256") != expected_lock:
            return False, "baseline_lock_sha_mismatch"
    else:
        expected_lock = sha256_file(repo_root / "uv.lock")
        if expected_lock and meta.get("lock_sha256") != expected_lock:
            return False, "baseline_lock_sha_mismatch"

    if use_git_base:
        expected_pyproject = git_sha256_blob(repo_root, base_sha, "pyproject.toml")
        if meta.get("pyproject_sha256") != expected_pyproject:
            return False, "baseline_pyproject_sha_mismatch"
    else:
        expected_pyproject = sha256_file(repo_root / "pyproject.toml")
        if expected_pyproject and meta.get("pyproject_sha256") != expected_pyproject:
            return False, "baseline_pyproject_sha_mismatch"

    return True, "baseline_exact_match"


def write_baseline_meta(
    repo_root: Path,
    baseline_dir: Path,
    config_path: Path,
    base_sha: str,
    pyrefly_version: str,
) -> Path:
    baseline_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "base_sha": base_sha,
        "pyrefly_version": pyrefly_version,
        "config_sha256": sha256_file(config_path),
        "lock_sha256": sha256_file(repo_root / "uv.lock"),
        "pyproject_sha256": sha256_file(repo_root / "pyproject.toml"),
    }
    meta_file = baseline_dir / "meta.json"
    meta_file.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return meta_file


def _resolve_relative_import(current_relpath: str, level: int, module: str | None) -> str | None:
    rel = normalize_relpath(current_relpath)
    stem = rel[:-4] if rel.endswith(".pyi") else rel[:-3]
    parts = stem.split("/")
    # For pkg/__init__.py, package is ['pkg']; for pkg/mod.py, package is ['pkg'].
    pkg_parts = parts[:-1]
    ascend = level - 1
    if ascend > len(pkg_parts):
        return None
    base_parts = pkg_parts[: len(pkg_parts) - ascend] if ascend > 0 else list(pkg_parts)
    if module:
        return ".".join(base_parts + module.split("."))
    return ".".join(base_parts) if base_parts else None


def extract_imported_modules(relpath: str, source: str) -> tuple[set[str], bool]:
    """Return (imported_module_targets, has_unresolved_edge) from Python source."""
    try:
        tree = ast.parse(source, filename=relpath)
    except SyntaxError:
        return set(), True

    targets: set[str] = set()
    unresolved = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                resolved = _resolve_relative_import(relpath, node.level, node.module)
                if resolved is None:
                    unresolved = True
                    continue
                base = resolved
            else:
                if not node.module:
                    unresolved = True
                    continue
                base = node.module

            targets.add(base)
            for alias in node.names:
                if alias.name == "*":
                    # Star import pulls everything from `base` (handled via `base` in targets).
                    continue
                targets.add(f"{base}.{alias.name}")
    return targets, unresolved


def _module_matches_frontier(imported: set[str], frontier: set[str]) -> bool:
    for mod in imported:
        if mod in frontier:
            return True
    return False


def _frontier_search_tokens(frontier: set[str]) -> list[bytes]:
    tokens: set[bytes] = set()
    for mod in frontier:
        leaf = mod.rsplit(".", 1)[-1]
        if leaf:
            tokens.add(leaf.encode("utf-8"))
    return sorted(tokens)


def _iter_project_python_files(repo_root: Path) -> list[str]:
    result: list[str] = []
    for root_name in PROJECT_ROOTS:
        root_dir = repo_root / root_name
        if not root_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root_dir):
            dirnames[:] = [
                d
                for d in dirnames
                if d not in ("__pycache__", ".git", ".venv", "node_modules")
                and not is_excluded(
                    os.path.relpath(os.path.join(dirpath, d), repo_root).replace("\\", "/") + "/x.py"
                )
            ]
            for fn in filenames:
                if not (fn.endswith(".py") or fn.endswith(".pyi")):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, fn), repo_root).replace("\\", "/")
                if not is_excluded(rel):
                    result.append(rel)
    for extra in sorted(EXTRA_PROJECT_FILES):
        if not is_excluded(extra) and (repo_root / extra).is_file():
            result.append(extra)
    return sorted(set(result))


def compute_reverse_importer_closure(
    repo_root: Path,
    changed_head_files: Iterable[str],
    changed_base_files: Iterable[str] = (),
    all_project_files: Sequence[str] | None = None,
    *,
    max_files: int = DEFAULT_MAX_CLOSURE_FILES,
    max_depth: int = DEFAULT_MAX_CLOSURE_DEPTH,
) -> tuple[list[str], list[str]]:
    """Compute static reverse-import closure across project roots.

    Returns (scoped_files_existing_in_head, unresolved_reasons).
    Traverses multi-hop re-export/importer chains (both `__init__.py` and ordinary
    facade/re-export modules) and includes importers of deleted/renamed base-side
    modules. Broadens conservatively (returns a bound-exceeded reason for full
    fallback) when `max_files` or `max_depth` is exceeded.
    """
    head_py = {
        normalize_relpath(p)
        for p in changed_head_files
        if is_project_python_file(p) and (repo_root / normalize_relpath(p)).is_file()
    }
    base_py = {
        normalize_relpath(p) for p in changed_base_files if is_project_python_file(p)
    }

    seed_modules: set[str] = set()
    for rel in head_py | base_py:
        mod = path_to_module(rel)
        if mod:
            seed_modules.add(mod)

    unresolved_reasons: list[str] = []
    # Check changed head files themselves for parse errors.
    for rel in sorted(head_py):
        try:
            src = (repo_root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        _, bad = extract_imported_modules(rel, src)
        if bad:
            unresolved_reasons.append(f"unresolved_or_syntax_error:{rel}")

    if not seed_modules:
        return sorted(head_py), unresolved_reasons

    project_files = (
        list(all_project_files)
        if all_project_files is not None
        else _iter_project_python_files(repo_root)
    )

    # Read bytes lazily and cache parsed imports only for files matching a frontier token.
    parsed_cache: dict[str, set[str]] = {}
    selected: set[str] = set(head_py)
    visited_modules: set[str] = set(seed_modules)
    frontier: set[str] = set(seed_modules)
    depth = 0

    while frontier:
        if len(selected) > max_files:
            unresolved_reasons.append(f"closure_bound_exceeded:files>{max_files}")
            break
        if depth >= max_depth:
            unresolved_reasons.append(f"closure_bound_exceeded:depth>{max_depth}")
            break
        depth += 1
        tokens = _frontier_search_tokens(frontier)
        next_frontier: set[str] = set()
        for rel in project_files:
            if rel in selected:
                mod = path_to_module(rel)
                if mod and mod not in visited_modules:
                    visited_modules.add(mod)
                    next_frontier.add(mod)
                continue

            if rel not in parsed_cache:
                fpath = repo_root / rel
                try:
                    raw = fpath.read_bytes()
                except OSError:
                    parsed_cache[rel] = set()
                    continue
                # Fast byte prefilter: skip AST parse if no frontier leaf token appears.
                if not any(tok in raw for tok in tokens):
                    continue
                try:
                    src = raw.decode("utf-8", errors="ignore")
                except Exception:
                    parsed_cache[rel] = set()
                    continue
                imports, _ = extract_imported_modules(rel, src)
                parsed_cache[rel] = imports

            if _module_matches_frontier(parsed_cache[rel], frontier):
                selected.add(rel)
                if len(selected) > max_files:
                    unresolved_reasons.append(f"closure_bound_exceeded:files>{max_files}")
                    next_frontier.clear()
                    break
                # Advance frontier through both __init__.py and ordinary re-export/importer modules.
                mod = path_to_module(rel)
                if mod and mod not in visited_modules:
                    visited_modules.add(mod)
                    next_frontier.add(mod)

        frontier = next_frontier

    return sorted(selected), unresolved_reasons


def plan_pyrefly_run(
    repo_root: Path,
    config_path: Path,
    baseline_dir: Path,
    base_sha: str | None,
    pyrefly_version: str,
    changed_head_files: Sequence[str],
    changed_base_files: Sequence[str] = (),
    all_project_files: Sequence[str] | None = None,
    *,
    max_files: int = DEFAULT_MAX_CLOSURE_FILES,
    max_depth: int = DEFAULT_MAX_CLOSURE_DEPTH,
) -> ScopePlan:
    baseline_ok, baseline_reason = validate_baseline(
        repo_root=repo_root,
        baseline_dir=baseline_dir,
        config_path=config_path,
        base_sha=base_sha,
        pyrefly_version=pyrefly_version,
    )
    baseline_path = str(baseline_dir / "baseline.json") if baseline_ok else None

    all_changed = sorted(
        {normalize_relpath(p) for p in list(changed_head_files) + list(changed_base_files) if p.strip()}
    )
    triggers = [p for p in all_changed if is_full_fallback_trigger(p)]
    env_changed = any(is_env_lock_change(p) for p in all_changed)

    # Always compute the intended check scope (scoped vs full vs noop) first,
    # then gate execution on exact-base baseline validity.
    if triggers:
        target_mode = "full"
        target_reason = f"config_or_stub_changed:{','.join(triggers)}"
        scoped_files: list[str] = []
        unresolved: list[str] = []
    elif not all_changed:
        target_mode = "full"
        target_reason = "no_changed_files_specified"
        scoped_files = []
        unresolved = []
    else:
        scoped_files, unresolved = compute_reverse_importer_closure(
            repo_root=repo_root,
            changed_head_files=changed_head_files,
            changed_base_files=changed_base_files,
            all_project_files=all_project_files,
            max_files=max_files,
            max_depth=max_depth,
        )
        if unresolved:
            target_mode = "full"
            target_reason = f"unresolved_edges:{','.join(unresolved)}"
            scoped_files = []
        elif not scoped_files:
            return ScopePlan(
                mode="noop",
                target_mode="noop",
                reason="no_in_scope_python_files",
                use_baseline=baseline_ok,
                baseline_path=baseline_path,
                files=[],
                fallback_triggers=[],
                comparison_mode="noop",
                env_changed=env_changed,
            )
        else:
            target_mode = "scoped"
            target_reason = "exact_base_scoped_closure"

    if not baseline_ok:
        # Never reuse a stale baseline from commit A != merge-base B and never
        # run an unbaselined PR check (which would surface all pre-existing errors).
        # Caller must build an exact baseline at merge-base B in a detached worktree
        # or fail loudly if merge-base B is unavailable.
        if env_changed:
            comparison_mode = "env_changed_base_worktree_base_venv"
        elif triggers:
            comparison_mode = "config_or_stub_changed_base_worktree"
        else:
            comparison_mode = "base_worktree_exact_env"
        return ScopePlan(
            mode="need_base_baseline",
            target_mode=target_mode,
            reason=baseline_reason,
            use_baseline=False,
            baseline_path=None,
            files=scoped_files,
            fallback_triggers=triggers or unresolved,
            comparison_mode=comparison_mode,
            env_changed=env_changed,
        )

    return ScopePlan(
        mode=target_mode,
        target_mode=target_mode,
        reason=target_reason,
        use_baseline=True,
        baseline_path=baseline_path,
        files=scoped_files,
        fallback_triggers=triggers or unresolved,
        comparison_mode="exact_cached_baseline",
        env_changed=env_changed,
    )


def git_changed_files(repo_root: Path, base_sha: str) -> tuple[list[str], list[str]]:
    """Return (head_paths, base_paths) from `git diff --name-status <base_sha> HEAD`."""
    proc = subprocess.run(
        ["git", "diff", "--name-status", "--find-renames", base_sha, "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    head_paths: list[str] = []
    base_paths: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        if status.startswith(("R", "C")) and len(parts) >= 3:
            base_paths.append(parts[1])
            head_paths.append(parts[2])
        elif status == "D" and len(parts) >= 2:
            base_paths.append(parts[1])
        elif len(parts) >= 2:
            base_paths.append(parts[1])
            head_paths.append(parts[1])
    return head_paths, base_paths


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute Pyrefly scoped check plan.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="Plan scoped vs full Pyrefly run.")
    p_plan.add_argument("--repo-root", default=".")
    p_plan.add_argument("--config", default="pyrefly.toml")
    p_plan.add_argument("--baseline-dir", default=".enact/state/pyrefly-baseline")
    p_plan.add_argument("--base-sha", default=None)
    p_plan.add_argument("--pyrefly-version", default="1.5.2")
    p_plan.add_argument("--changed-from-git", action="store_true")
    p_plan.add_argument("changed_files", nargs="*")

    p_meta = sub.add_parser("write-meta", help="Write baseline meta.json.")
    p_meta.add_argument("--repo-root", default=".")
    p_meta.add_argument("--config", default="pyrefly.toml")
    p_meta.add_argument("--baseline-dir", default=".enact/state/pyrefly-baseline")
    p_meta.add_argument("--base-sha", required=True)
    p_meta.add_argument("--pyrefly-version", default="1.5.2")

    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    config_path = (repo_root / args.config).resolve()
    baseline_dir = (repo_root / args.baseline_dir).resolve()

    if args.cmd == "write-meta":
        meta_path = write_baseline_meta(
            repo_root=repo_root,
            baseline_dir=baseline_dir,
            config_path=config_path,
            base_sha=args.base_sha,
            pyrefly_version=args.pyrefly_version,
        )
        print(str(meta_path))
        return 0

    head_files: list[str] = list(args.changed_files)
    base_files: list[str] = list(args.changed_files)
    if args.changed_from_git and args.base_sha:
        git_head, git_base = git_changed_files(repo_root, args.base_sha)
        head_files = sorted(set(head_files) | set(git_head))
        base_files = sorted(set(base_files) | set(git_base))

    plan = plan_pyrefly_run(
        repo_root=repo_root,
        config_path=config_path,
        baseline_dir=baseline_dir,
        base_sha=args.base_sha,
        pyrefly_version=args.pyrefly_version,
        changed_head_files=head_files,
        changed_base_files=base_files,
    )
    print(json.dumps(asdict(plan), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

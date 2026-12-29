#!/usr/bin/env python3
"""Fail-closed Playwright E2E spec selector for Enact (`comp_e2e.cue`).

Mirrors upstream `.github/workflows/ci-e2e-playwright.yml`:
1. Any change to Enact's own E2E / build / environment files forces the full 37-spec suite.
2. Otherwise, checks upstream `changes.filters.shouldRun`:
   - If NO changed file matches `shouldRun` (e.g. `products/*/backend/**` except messaging,
     `rust/**`, `nodejs/**`, `posthog/temporal/**`, `posthog/dags/**`, docs, unit tests),
     answers with an empty target list (so `e2e:test` and its 6 build producers do not run).
3. Otherwise, invokes upstream `tools/playwright_spec_selection.py` against the exact same
   changed-file set (merge-base `git diff --name-only --no-renames` when `--base` is given,
   unioned with explicit `{changed_files}`), validates the JSON output and every spec path on
   disk, and fails closed (non-zero exit -> Enact runs the full suite) on any error:
   - missing selector script or area map
   - non-zero selector exit
   - unreadable / invalid JSON output
   - unknown `mode` (anything other than `"selected"` or `"full"`)
   - `"selected"` with an empty spec list
   - any returned spec path that does not exist in the discovered spec set on disk
"""

from __future__ import annotations

import os
import re
import sys
import json
import shutil
import argparse
import subprocess
from pathlib import Path

SPEC_GLOBS = ("playwright/e2e/**/*.spec.ts", "products/*/frontend/e2e/**/*.spec.ts")

# Enact's own E2E infrastructure, build scripts, and environments: upstream's `shouldRun`
# does not know about these, so any change here forces all 37 specs.
ENACT_FORCE_FULL_PATTERNS = (
    ".enact/comp_e2e.cue",
    ".enact/comp_frontend.cue",
    ".enact/comp_plugin_transpiler.cue",
    ".enact/comp_nodejs_addons.cue",
    ".enact/comp_quill.cue",
    ".enact/env/e2e/**",
    ".enact/env/node/**",
    ".enact/env/nodejs-rust/**",
    ".enact/e2e/**",
    ".enact/e2e-frontend-shims/**",
    ".enact/vitest/node_env_preload.cjs",
    ".enact/scope.cue",
    ".enact/pipeline.cue",
    ".enact/ci*.cue",
    "showcase/playwright.enact.config.ts",
    "showcase/scripts/*e2e*",
    "showcase/scripts/pnpm_policy_receipt.py",
    "showcase/scripts/live_posthog.sh",
    "showcase/scripts/live_stage_rust.sh",
    "showcase/scripts/build_plugin_transpiler.sh",
    "showcase/scripts/build_hogvm.sh",
    "showcase/scripts/build_products.sh",
    "showcase/scripts/build_quill.sh",
    "showcase/scripts/build_replay_headless.sh",
    "showcase/scripts/build_once.sh",
    "showcase/scripts/strip_frontend_sourcemaps.mjs",
    "showcase/scripts/native_addon_cache.py",
    "showcase/scripts/node_reads.mjs",
    "showcase/scripts/seaweedfs_setup.sh",
    "showcase/scripts/create_test_kafka_topics.*",
    "showcase/scripts/snapshot_root.sh",
    "showcase/scripts/template_lock.sh",
    "showcase/scripts/test_databases.sh",
    "showcase/scripts/build_test_db_template.sh",
    "showcase/scripts/restore_prior_test_db_template.py",
    "infra/clickhouse/**",
)

# Exact 1:1 mirror of upstream `.github/workflows/ci-e2e-playwright.yml` `changes.filters.shouldRun`
# at `targets/posthog-onboard/target.toml`'s pinned `upstream.rev` (`91bf421c`).
# Verified against the upstream workflow by `--check-workflow` / `--check-git-ref` at sync time:
# `posthog/!(temporal/**)/**` is normalized to include `posthog/**` + exclude `posthog/temporal/**`,
# and `frontend/**/*` is normalized to `frontend/**`.
UPSTREAM_SHOULD_RUN_INCLUDES = (
    "playwright/**",
    "products/*/frontend/**",
    "products/messaging/backend/**",
    ".github/workflows/ci-e2e-playwright.yml",
    "ee/**",
    "posthog/**",
    "packages/personhog-proto/**",
    "packages/quill/**",
    "common/plugin_transpiler/**",
    "services/mcp/schema/**",
    "services/mcp/src/ui-apps/lib/**",
    "bin/*",
    "frontend/**",
    "package.json",
    "pnpm-lock.yaml",
    "uv.lock",
    ".github/clickhouse-versions.json",
    "docker-compose.dev.yml",
    "docker-compose.base.yml",
    "docker-compose.profiles.yml",
    "tools/playwright_spec_selection.py",
    "tools/playwright_area_map.json",
    "tools/test_playwright_spec_selection.py",
)

UPSTREAM_SHOULD_RUN_EXCLUDES = (
    "posthog/temporal/**",
    "posthog/dags/**",
    "**/*.md",
    "**/*.mdx",
    "posthog/**/test_*.py",
    "posthog/**/conftest.py",
    "ee/**/test_*.py",
    "ee/**/conftest.py",
    "products/messaging/backend/**/test_*.py",
    "products/messaging/backend/**/conftest.py",
    "products/messaging/backend/tests/**",
)


def compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a gitignore-style glob: `*` stays within a path segment, `**` spans segments."""
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + r"\Z")


_ENACT_FORCE_FULL_RX = tuple(compile_glob(p) for p in ENACT_FORCE_FULL_PATTERNS)
_SHOULD_RUN_INC_RX = tuple(compile_glob(p) for p in UPSTREAM_SHOULD_RUN_INCLUDES)
_SHOULD_RUN_EXC_RX = tuple(compile_glob(p) for p in UPSTREAM_SHOULD_RUN_EXCLUDES)


def parse_upstream_should_run(workflow_text: str) -> tuple[list[str], list[str]]:
    """Extract normalized (includes, excludes) from `changes.filters.shouldRun` YAML."""
    lines = workflow_text.splitlines()
    start_idx = None
    base_indent = 0
    for idx, line in enumerate(lines):
        m = re.match(r"^(\s*)shouldRun:\s*(?:#.*)?$", line)
        if m:
            start_idx = idx + 1
            base_indent = len(m.group(1))
            break
    if start_idx is None:
        raise ValueError("workflow does not contain a `shouldRun:` filter block")

    raw_items: list[str] = []
    for line in lines[start_idx:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= base_indent:
            break
        m = re.match(r"^\s*-\s+(.+?)\s*$", line)
        if not m:
            raise ValueError(f"unexpected line inside `shouldRun:` block: {line!r}")
        item = m.group(1).strip()
        if (item.startswith("'") and item.endswith("'")) or (item.startswith('"') and item.endswith('"')):
            item = item[1:-1]
        raw_items.append(item)

    if not raw_items:
        raise ValueError("`shouldRun:` filter block is empty")

    includes: list[str] = []
    excludes: list[str] = []
    for item in raw_items:
        if item.startswith("!"):
            excludes.append(item[1:])
        elif item == "posthog/!(temporal/**)/**":
            includes.append("posthog/**")
            excludes.append("posthog/temporal/**")
        elif item == "frontend/**/*":
            includes.append("frontend/**")
        else:
            includes.append(item)
    return includes, excludes


def diff_upstream_should_run(workflow_text: str) -> list[str]:
    """Return human-readable drift lines comparing upstream workflow vs `UPSTREAM_SHOULD_RUN_*`."""
    wf_inc, wf_exc = parse_upstream_should_run(workflow_text)
    wf_inc_set, my_inc_set = set(wf_inc), set(UPSTREAM_SHOULD_RUN_INCLUDES)
    wf_exc_set, my_exc_set = set(wf_exc), set(UPSTREAM_SHOULD_RUN_EXCLUDES)

    diffs: list[str] = []
    for p in sorted(wf_inc_set - my_inc_set):
        diffs.append(f"upstream added include: {p}")
    for p in sorted(my_inc_set - wf_inc_set):
        diffs.append(f"upstream removed include: {p}")
    for p in sorted(wf_exc_set - my_exc_set):
        diffs.append(f"upstream added exclude: !{p}")
    for p in sorted(my_exc_set - wf_exc_set):
        diffs.append(f"upstream removed exclude: !{p}")
    return diffs


def normalize_path(raw: str) -> str:
    p = raw.strip()
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def discover_specs(repo_root: Path) -> set[str]:
    found: set[str] = set()
    for glob_pat in SPEC_GLOBS:
        for path in repo_root.glob(glob_pat):
            if path.is_file():
                found.add(path.relative_to(repo_root).as_posix())
    return found


def matches_enact_force_full(files: list[str]) -> bool:
    return any(rx.match(f) for f in files for rx in _ENACT_FORCE_FULL_RX)


def matches_upstream_should_run(files: list[str]) -> bool:
    for f in files:
        if any(rx.match(f) for rx in _SHOULD_RUN_EXC_RX):
            continue
        if any(rx.match(f) for rx in _SHOULD_RUN_INC_RX):
            return True
    return False


def git_changed_files(repo_root: Path, base_ref: str) -> list[str]:
    """Return merge-base diff paths with `--no-renames` (matches upstream `select-specs`)."""
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git diff --name-only --no-renames {base_ref}...HEAD failed "
            f"(exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return [normalize_path(line) for line in proc.stdout.splitlines() if line.strip()]


def _probe_py310(exe: str) -> bool:
    try:
        proc = subprocess.run(
            [exe, "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _python_for_upstream(repo_root: Path) -> str:
    """Return a working Python >= 3.10 interpreter for `tools/playwright_spec_selection.py`."""
    if sys.version_info >= (3, 10):  # noqa: UP036 -- runs under the host python3, which may be older
        return sys.executable
    candidates: list[str] = []
    venv_py = repo_root / ".venv/bin/python"
    if venv_py.is_file() and os.access(venv_py, os.X_OK):
        candidates.append(str(venv_py))
    for name in ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    uv_dir = Path.home() / ".local/share/uv/python"
    if uv_dir.is_dir():
        for minor in ("3.13", "3.12", "3.14", "3.11", "3.10"):
            for cand in sorted(uv_dir.glob(f"cpython-{minor}*/bin/python3")):
                if cand.is_file() and os.access(cand, os.X_OK):
                    candidates.append(str(cand))
    for cand in candidates:
        if _probe_py310(cand):
            return cand
    return sys.executable


def run_upstream_selector(
    repo_root: Path,
    selector_script: Path,
    area_map_path: Path,
    changed_files: list[str],
    all_specs: set[str],
    *,
    base_ref: str = "",
) -> dict:
    """Invoke upstream `tools/playwright_spec_selection.py` in a subprocess and parse JSON.

    Always runs the selector script as a real subprocess so missing scripts, syntax/runtime
    errors, non-zero exit codes, and malformed JSON fail closed identically in tests and CI.
    """
    if not selector_script.is_file():
        raise RuntimeError(f"upstream selector script missing: {selector_script}")
    if not area_map_path.is_file():
        raise RuntimeError(f"upstream area map missing: {area_map_path}")

    # When `--base` is given AND no extra uncommitted positional files differ from git diff,
    # run the script's CLI directly (exact upstream entry point); otherwise call its `select()`
    # function inside a subprocess so `--files` dry-runs and uncommitted edits use the exact
    # same validator and subprocess failure boundary.
    use_cli = bool(base_ref) and os.environ.get("ENACT_E2E_FORCE_CHANGED_LIST", "") != "1"
    py_exe = _python_for_upstream(repo_root)
    if use_cli:
        cmd = [
            py_exe,
            str(selector_script),
            "--base-ref",
            base_ref,
            "--map",
            str(area_map_path),
        ]
        stdin_payload = None
    else:
        driver = (
            "import importlib.util, json, pathlib, sys; "
            "payload = json.loads(sys.stdin.read()); "
            "spec = importlib.util.spec_from_file_location('pw_sel', payload['script']); "
            "mod = importlib.util.module_from_spec(spec); "
            "sys.modules['pw_sel'] = mod; "
            "spec.loader.exec_module(mod); "
            "area_map = mod.load_map(pathlib.Path(payload['map'])); "
            "all_specs = set(payload['all_specs']); "
            "res = mod.select(payload['changed_files'], area_map, all_specs); "
            "sys.stdout.write(json.dumps(res) + '\\n')"
        )
        cmd = [py_exe, "-c", driver]
        stdin_payload = json.dumps(
            {
                "script": str(selector_script),
                "map": str(area_map_path),
                "changed_files": changed_files,
                "all_specs": sorted(all_specs),
            }
        )

    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        input=stdin_payload,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"upstream selector exited with {proc.returncode}: {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    if not raw:
        raise RuntimeError("upstream selector produced empty stdout")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"upstream selector emitted invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"upstream selector emitted non-object JSON: {type(parsed).__name__}")
    return parsed


def select_specs(
    repo_root: Path,
    changed_files: list[str],
    *,
    base_ref: str = "",
    selector_script: Path | None = None,
    area_map_path: Path | None = None,
) -> list[str]:
    """Return sorted Playwright spec paths to run, or raise RuntimeError to fail closed."""
    all_specs = discover_specs(repo_root)
    if not all_specs:
        raise RuntimeError(f"no Playwright specs discovered under {repo_root}")

    merged: list[str] = []
    seen: set[str] = set()
    git_files: list[str] = []
    if base_ref:
        git_files = git_changed_files(repo_root, base_ref)
        for f in git_files:
            if f and f not in seen:
                seen.add(f)
                merged.append(f)
    for raw in changed_files:
        f = normalize_path(raw)
        if f and f not in seen:
            seen.add(f)
            merged.append(f)

    if not merged:
        raise RuntimeError("empty changed-file list (failing closed to full E2E suite)")

    # 1. Our own Enact / E2E infra files always force all specs.
    if matches_enact_force_full(merged):
        return sorted(all_specs)

    # 2. Upstream `changes.filters.shouldRun`: explicit zero-spec skip when nothing matches.
    if not matches_upstream_should_run(merged):
        return []

    # 3. Upstream `tools/playwright_spec_selection.py`.
    script = selector_script or (repo_root / "tools/playwright_spec_selection.py")
    area_map = area_map_path or (repo_root / "tools/playwright_area_map.json")
    # If caller supplied extra files beyond git diff (e.g. uncommitted edits or --files),
    # pass the merged list directly so nothing is dropped.
    extra_beyond_git = bool(base_ref) and set(merged) != set(git_files)
    result = run_upstream_selector(
        repo_root,
        script,
        area_map,
        merged,
        all_specs,
        base_ref="" if extra_beyond_git else base_ref,
    )

    mode = result.get("mode")
    if mode == "full":
        return sorted(all_specs)
    if mode != "selected":
        raise RuntimeError(f"unknown upstream selector mode: {mode!r}")

    spec_files = result.get("spec_files")
    if not isinstance(spec_files, list) or not spec_files:
        raise RuntimeError("upstream selector returned mode='selected' with empty/invalid spec_files")

    validated: list[str] = []
    for entry in spec_files:
        if not isinstance(entry, str) or not entry.strip():
            raise RuntimeError(f"invalid spec entry in upstream selector output: {entry!r}")
        norm = normalize_path(entry)
        if norm not in all_specs or not (repo_root / norm).is_file():
            raise RuntimeError(f"upstream selector returned non-existent spec: {norm!r}")
        validated.append(norm)

    return sorted(set(validated))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default="", help="Repository root (default: auto from script path)")
    parser.add_argument("--base", default="", help="Git base ref / SHA (`{diff_base}`)")
    parser.add_argument("--selector-script", default="", help="Override tools/playwright_spec_selection.py")
    parser.add_argument("--map", default="", help="Override tools/playwright_area_map.json")
    parser.add_argument(
        "--check-workflow",
        default="",
        help="Sync-time check: verify UPSTREAM_SHOULD_RUN_* matches this ci-e2e-playwright.yml file",
    )
    parser.add_argument(
        "--check-git-ref",
        default="",
        help="Sync-time check: verify UPSTREAM_SHOULD_RUN_* matches <ref>:.github/workflows/ci-e2e-playwright.yml",
    )
    parser.add_argument("changed_files", nargs="*", help="Changed file paths (`{changed_files}`)")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve() if args.repo_root else Path(__file__).resolve().parents[2]

    if args.check_workflow or args.check_git_ref:
        try:
            if args.check_workflow:
                wf_text = Path(args.check_workflow).read_text(encoding="utf-8")
            else:
                proc = subprocess.run(
                    ["git", "show", f"{args.check_git_ref}:.github/workflows/ci-e2e-playwright.yml"],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"git show {args.check_git_ref}:.github/workflows/ci-e2e-playwright.yml failed: "
                        f"{proc.stderr.strip()}"
                    )
                wf_text = proc.stdout
            diffs = diff_upstream_should_run(wf_text)
        except Exception as exc:
            sys.stderr.write(f"select_e2e_specs.py: workflow parity check error: {exc}\n")
            return 1
        if diffs:
            sys.stderr.write(
                "select_e2e_specs.py: UPSTREAM_SHOULD_RUN_* drifted from upstream ci-e2e-playwright.yml:\n"
                + "".join(f"  - {d}\n" for d in diffs)
            )
            return 1
        return 0

    selector_script = Path(args.selector_script) if args.selector_script else None
    area_map_path = Path(args.map) if args.map else None

    try:
        specs = select_specs(
            repo_root,
            args.changed_files,
            base_ref=args.base.strip(),
            selector_script=selector_script,
            area_map_path=area_map_path,
        )
    except Exception as exc:
        sys.stderr.write(f"select_e2e_specs.py: fail-closed -> full suite: {exc}\n")
        return 1

    # An explicit answer even for no specs: `comp_e2e.cue` takes silence as a failure, so a
    # selector that exits 0 without answering runs every spec instead of none.
    sys.stdout.write(json.dumps({"status": "selected", "targets": specs}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

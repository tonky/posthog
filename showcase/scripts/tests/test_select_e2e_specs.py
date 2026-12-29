"""Unit tests for `.enact/e2e/select_e2e_specs.py` (fail-closed contract + upstream parity)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
SELECTOR_PATH = OVERLAY_ROOT / ".enact/e2e/select_e2e_specs.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("select_e2e_specs", SELECTOR_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["select_e2e_specs"] = mod
    spec.loader.exec_module(mod)
    return mod


SEL = _load_module()


def _answer(res: subprocess.CompletedProcess[str]) -> list[str]:
    """The specs of the selector's answer, which is explicit even for none: `comp_e2e.cue`
    takes silence as a failure."""
    answer = json.loads(res.stdout)
    assert answer["status"] == "selected"
    return answer["targets"]


def _make_repo(tmp_path: Path, *, selector_body: str | None = None) -> Path:
    specs = [
        "playwright/e2e/auth.spec.ts",
        "playwright/e2e/product-analytics/dashboards.spec.ts",
        "products/surveys/frontend/e2e/surveys.spec.ts",
    ]
    for s in specs:
        p = tmp_path / s
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("// spec\n", encoding="utf-8")

    tools = tmp_path / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    area_map = {
        "force_full": ["frontend/src/lib/**"],
        "smoke_subset": ["playwright/e2e/auth.spec.ts"],
        "backend_smoke": ["posthog/**/*.py"],
        "backend_smoke_specs": [
            "playwright/e2e/auth.spec.ts",
            "playwright/e2e/product-analytics/dashboards.spec.ts",
        ],
        "products": {"surveys": ["products/surveys/frontend/e2e/"]},
    }
    (tools / "playwright_area_map.json").write_text(json.dumps(area_map), encoding="utf-8")

    if selector_body is None:
        selector_body = """
import argparse, json, pathlib, subprocess, sys
def load_map(p): return json.loads(p.read_text())
def select(changed_files, area_map, all_specs):
    for f in changed_files:
        if f.startswith("frontend/src/lib/"):
            return {"mode": "full", "spec_files": [], "full_run_reasons": [f]}
    specs = set()
    for f in changed_files:
        if f.startswith("products/surveys/frontend/"):
            specs.add("products/surveys/frontend/e2e/surveys.spec.ts")
        elif f.startswith("posthog/") and f.endswith(".py"):
            specs.update(area_map["backend_smoke_specs"])
        else:
            return {"mode": "full", "spec_files": [], "full_run_reasons": [f]}
    return {"mode": "selected", "spec_files": sorted(specs)}
if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-ref", required=True)
    ap.add_argument("--map", required=True)
    args = ap.parse_args()
    out = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", f"{args.base_ref}...HEAD"],
        text=True,
    )
    files = [l.strip() for l in out.splitlines() if l.strip()]
    all_specs = {
        "playwright/e2e/auth.spec.ts",
        "playwright/e2e/product-analytics/dashboards.spec.ts",
        "products/surveys/frontend/e2e/surveys.spec.ts",
    }
    print(json.dumps(select(files, load_map(pathlib.Path(args.map)), all_specs)))
"""
    (tools / "playwright_spec_selection.py").write_text(selector_body, encoding="utf-8")
    return tmp_path


def _run_cli(repo: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SELECTOR_PATH), "--repo-root", str(repo), *extra_args],
        capture_output=True,
        text=True,
    )


def test_enact_own_files_force_full_suite(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    for own_file in [
        ".enact/comp_e2e.cue",
        ".enact/env/e2e/enve.lock",
        ".enact/e2e/live_posthog.py",
        ".enact/vitest/node_env_preload.cjs",
        "showcase/scripts/run_e2e_tests.sh",
        "showcase/scripts/build_e2e.sh",
        "showcase/scripts/build_replay_headless.sh",
        "showcase/scripts/snapshot_root.sh",
        "showcase/scripts/template_lock.sh",
        "infra/clickhouse/config.xml",
    ]:
        res = _run_cli(repo, "--", own_file)
        assert res.returncode == 0, res.stderr
        assert _answer(res) == [
            "playwright/e2e/auth.spec.ts",
            "playwright/e2e/product-analytics/dashboards.spec.ts",
            "products/surveys/frontend/e2e/surveys.spec.ts",
        ], own_file


def test_prior_template_helper_selects_the_same_specs_as_the_template_build(tmp_path: Path) -> None:
    """`build_test_db_template.sh` runs the helper, so an edit to either changes the template."""
    repo = _make_repo(tmp_path)
    answers = []
    for own_file in [
        "showcase/scripts/build_test_db_template.sh",
        "showcase/scripts/restore_prior_test_db_template.py",
    ]:
        assert (OVERLAY_ROOT / own_file).is_file(), own_file
        res = _run_cli(repo, "--", own_file)
        assert res.returncode == 0, res.stderr
        answers.append(_answer(res))
    assert len(answers[0]) == 3
    assert answers[1] == answers[0]


def test_non_should_run_paths_return_explicit_zero_specs(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    for skipped_files in [
        ["products/signals/backend/report_task_actions.py"],
        ["rust/capture/src/main.rs"],
        ["nodejs/src/cdp/services/foo.ts"],
        ["posthog/temporal/batch_exports/foo.py"],
        ["posthog/api/test/test_user.py"],
        ["README.md", "posthog/personhog_client/README.md"],
    ]:
        res = _run_cli(repo, "--", *skipped_files)
        assert res.returncode == 0, res.stderr
        assert _answer(res) == [], skipped_files


def test_selected_narrow_subset_and_full_mode(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    res_narrow = _run_cli(repo, "--", "products/surveys/frontend/SurveyView.tsx")
    assert res_narrow.returncode == 0, res_narrow.stderr
    assert _answer(res_narrow) == ["products/surveys/frontend/e2e/surveys.spec.ts"]

    res_backend = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res_backend.returncode == 0, res_backend.stderr
    assert _answer(res_backend) == [
        "playwright/e2e/auth.spec.ts",
        "playwright/e2e/product-analytics/dashboards.spec.ts",
    ]

    res_full = _run_cli(repo, "--", "frontend/src/lib/foo.ts")
    assert res_full.returncode == 0, res_full.stderr
    assert len(_answer(res_full)) == 3


def test_fails_closed_when_selector_script_missing(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "tools/playwright_spec_selection.py").unlink()
    res = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res.returncode != 0
    assert "missing" in res.stderr.lower()


def test_fails_closed_on_nonzero_selector_exit(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        selector_body="import sys\ndef load_map(p): return {}\ndef select(*a): sys.exit(2)\n",
    )
    res = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res.returncode != 0


def test_fails_closed_on_unreadable_json_stdout(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        selector_body="import sys\nprint('not-json!!!')\nsys.exit(0)\n",
    )
    # Exercise CLI path via git repo with --base so raw stdout is parsed directly.
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "posthog").mkdir()
    (repo / "posthog/a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "posthog/a.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "edit"], cwd=repo, check=True)

    res = _run_cli(repo, f"--base={base}", "--", "posthog/a.py")
    assert res.returncode != 0
    assert "invalid json" in res.stderr.lower()


def test_fails_closed_on_unknown_mode(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        selector_body="def load_map(p): return {}\ndef select(*a): return {'mode': 'skip_all', 'spec_files': []}\n",
    )
    res = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res.returncode != 0
    assert "unknown" in res.stderr.lower()


def test_fails_closed_on_nonexistent_spec_name(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        selector_body=(
            "def load_map(p): return {}\n"
            "def select(*a): return {'mode': 'selected', 'spec_files': ['playwright/e2e/does-not-exist.spec.ts']}\n"
        ),
    )
    res = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res.returncode != 0
    assert "non-existent spec" in res.stderr.lower()


def test_fails_closed_on_empty_selected_spec_list(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        selector_body="def load_map(p): return {}\ndef select(*a): return {'mode': 'selected', 'spec_files': []}\n",
    )
    res = _run_cli(repo, "--", "posthog/admin/__init__.py")
    assert res.returncode != 0


def test_renamed_file_out_of_force_full_tree_still_triggers_full_via_base_diff(tmp_path: Path) -> None:
    """A rename from `frontend/src/lib/old.ts` to `docs/old.md` must still see the old path."""
    repo = _make_repo(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "frontend/src/lib").mkdir(parents=True)
    (repo / "frontend/src/lib/old.ts").write_text("export const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    (repo / "docs").mkdir()
    subprocess.run(["git", "mv", "frontend/src/lib/old.ts", "docs/old.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "rename to docs"], cwd=repo, check=True)

    # Even if `{changed_files}` only hands us the surviving new path `docs/old.md`,
    # `--base` runs `git diff --name-only --no-renames` and sees `frontend/src/lib/old.ts`.
    res = _run_cli(repo, f"--base={base}", "--", "docs/old.md")
    assert res.returncode == 0, res.stderr
    assert len(_answer(res)) == 3


def test_check_workflow_passes_on_matching_yaml_and_fails_on_drift(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    matching_yaml = """
jobs:
  changes:
    steps:
      - uses: ./.github/actions/paths-filter
        with:
          filters: |
            shouldRun:
              - playwright/**
              - 'products/*/frontend/**'
              - 'products/messaging/backend/**'
              - .github/workflows/ci-e2e-playwright.yml
              - 'ee/**'
              - 'posthog/!(temporal/**)/**'
              - 'packages/personhog-proto/**'
              - 'packages/quill/**'
              - 'common/plugin_transpiler/**'
              - 'services/mcp/schema/**'
              - 'services/mcp/src/ui-apps/lib/**'
              - 'bin/*'
              - frontend/**/*
              - package.json
              - pnpm-lock.yaml
              - uv.lock
              - .github/clickhouse-versions.json
              - docker-compose.dev.yml
              - docker-compose.base.yml
              - docker-compose.profiles.yml
              - tools/playwright_spec_selection.py
              - tools/playwright_area_map.json
              - tools/test_playwright_spec_selection.py
              - '!**/*.md'
              - '!**/*.mdx'
              - '!posthog/**/test_*.py'
              - '!posthog/**/conftest.py'
              - '!ee/**/test_*.py'
              - '!ee/**/conftest.py'
              - '!products/messaging/backend/**/test_*.py'
              - '!products/messaging/backend/**/conftest.py'
              - '!products/messaging/backend/tests/**'
              - '!posthog/dags/**'
"""
    wf = tmp_path / "ci-e2e-playwright.yml"
    wf.write_text(matching_yaml, encoding="utf-8")
    res_ok = _run_cli(repo, "--check-workflow", str(wf))
    assert res_ok.returncode == 0, res_ok.stderr

    # Added upstream include must fail loudly.
    wf.write_text(matching_yaml + "              - 'rust/capture/**'\n", encoding="utf-8")
    res_add = _run_cli(repo, "--check-workflow", str(wf))
    assert res_add.returncode != 0
    assert "upstream added include: rust/capture/**" in res_add.stderr

    # Removed upstream include must fail loudly.
    wf.write_text(matching_yaml.replace("              - docker-compose.dev.yml\n", ""), encoding="utf-8")
    res_rm = _run_cli(repo, "--check-workflow", str(wf))
    assert res_rm.returncode != 0
    assert "upstream removed include: docker-compose.dev.yml" in res_rm.stderr

    # Added upstream exclude must fail loudly.
    wf.write_text(matching_yaml + "              - '!posthog/hogql/**'\n", encoding="utf-8")
    res_exc = _run_cli(repo, "--check-workflow", str(wf))
    assert res_exc.returncode != 0
    assert "upstream added exclude: !posthog/hogql/**" in res_exc.stderr

    # Missing shouldRun block must fail loudly.
    wf.write_text("jobs:\n  changes:\n    steps: []\n", encoding="utf-8")
    res_missing = _run_cli(repo, "--check-workflow", str(wf))
    assert res_missing.returncode != 0
    assert "shouldRun:" in res_missing.stderr


def test_sync_time_workflow_matches_upstream_if_present() -> None:
    """When synced into a PostHog checkout containing upstream's workflow, fail on any drift."""
    wf = OVERLAY_ROOT / ".github/workflows/ci-e2e-playwright.yml"
    if not wf.is_file():
        return
    diffs = SEL.diff_upstream_should_run(wf.read_text(encoding="utf-8"))
    assert diffs == [], f"UPSTREAM_SHOULD_RUN_* drifted from {wf}: {diffs}"

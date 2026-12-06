"""Parity guard for the standalone `.enact/storybook-runner` manifest and slim runner config.

Prevents silent version drift between `.enact/storybook-runner/package.json` (and Jest
transitive resolution) and root `pnpm-lock.yaml`, patch drift against
`patches/jest-junit@16.0.0.patch`, and `DEFAULT_STORY_ROOTS` / `STORYBOOK_STORIES` drift
between `common/storybook/.storybook-enact-runner/main.ts` and upstream
`common/storybook/.storybook/main.ts`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_DIR = REPO_ROOT / ".enact/storybook-runner"
RUNNER_PKG = RUNNER_DIR / "package.json"
RUNNER_LOCK = RUNNER_DIR / "pnpm-lock.yaml"
RUNNER_PATCH = RUNNER_DIR / "patches/jest-junit@16.0.0.patch"
RUNNER_MAIN = REPO_ROOT / "common/storybook/.storybook-enact-runner/main.ts"
SETUP_SCRIPT = REPO_ROOT / "showcase/scripts/setup_storybook_runner.sh"

UPSTREAM_LOCK = REPO_ROOT / "pnpm-lock.yaml"
UPSTREAM_PATCH = REPO_ROOT / "patches/jest-junit@16.0.0.patch"
UPSTREAM_MAIN = REPO_ROOT / "common/storybook/.storybook/main.ts"


def _extract_default_story_roots(main_ts: str) -> list[str]:
    block = re.search(r"const\s+DEFAULT_STORY_ROOTS\s*=\s*\[(.*?)\]", main_ts, re.S)
    if block:
        return re.findall(r"['\"]([^'\"]+)['\"]", block.group(1))
    return re.findall(r"createStoriesPathFor\(['\"]([^'\"]+)['\"]\)", main_ts)


def _strip_peer_suffix(version: str) -> str:
    return version.split("(", 1)[0].strip().strip("'\"")


def _resolve_root_storybook_versions(lock_text: str) -> dict[str, str]:
    m = re.search(r"^  common/storybook:\n((?:    .*\n)+)", lock_text, re.M)
    if not m:
        raise AssertionError("Could not find `common/storybook:` importer in root pnpm-lock.yaml")
    section = m.group(1)
    versions: dict[str, str] = {}
    current_pkg: str | None = None
    for line in section.splitlines():
        pkg_match = re.match(r"^      '?([^':\s][^':]*)'?:\s*$", line)
        if pkg_match:
            current_pkg = pkg_match.group(1).strip("'\"")
            continue
        ver_match = re.match(r"^        version:\s*(.+?)\s*$", line)
        if ver_match and current_pkg is not None:
            versions[current_pkg] = _strip_peer_suffix(ver_match.group(1))
            current_pkg = None
    jj = re.search(r"^  jest-junit@([^\s(':]+)", lock_text, re.M)
    if jj:
        versions["jest-junit"] = jj.group(1)
    # Jest 30 transitive version used by `jest-image-snapshot` in `common/storybook`
    jis_jest = re.search(r"jest-image-snapshot:\n\s+specifier:[^\n]+\n\s+version:\s*[^\n]*\(jest@([^\s()]+)", section)
    if jis_jest:
        versions["jest"] = jis_jest.group(1)
    return versions


def _resolve_runner_lock_version(lock_text: str, pkg: str) -> str | None:
    m = re.search(rf"^  '?{re.escape(pkg)}@([^\s(':]+)", lock_text, re.M)
    return m.group(1) if m else None


class StorybookRunnerParityTest(unittest.TestCase):
    def test_runner_files_exist_and_setup_script_is_executable(self) -> None:
        for path in (RUNNER_PKG, RUNNER_LOCK, RUNNER_PATCH, RUNNER_MAIN, SETUP_SCRIPT):
            self.assertTrue(path.is_file(), f"missing {path}")
        self.assertTrue(
            os.access(SETUP_SCRIPT, os.X_OK),
            f"{SETUP_SCRIPT} must be executable",
        )

    def test_runner_manifest_versions_match_root_pnpm_lock(self) -> None:
        if not UPSTREAM_LOCK.is_file():
            self.skipTest("root pnpm-lock.yaml not present in overlay-only tree")
        pkg = json.loads(RUNNER_PKG.read_text(encoding="utf-8"))
        deps: dict[str, str] = pkg["dependencies"]
        root_versions = _resolve_root_storybook_versions(UPSTREAM_LOCK.read_text(encoding="utf-8"))
        for name, pinned in deps.items():
            self.assertIn(
                name,
                root_versions,
                f"Package {name!r} in .enact/storybook-runner/package.json not found in root pnpm-lock.yaml",
            )
            self.assertEqual(
                pinned,
                root_versions[name],
                f"Version drift for {name!r}: runner pins {pinned!r}, root pnpm-lock.yaml resolves {root_versions[name]!r}",
            )
        if "jest" in root_versions:
            runner_jest = _resolve_runner_lock_version(RUNNER_LOCK.read_text(encoding="utf-8"), "jest")
            self.assertEqual(
                runner_jest,
                root_versions["jest"],
                f"Jest transitive drift: runner resolves {runner_jest!r}, root storybook resolves {root_versions['jest']!r}",
            )

    def test_jest_junit_patch_matches_upstream(self) -> None:
        if not UPSTREAM_PATCH.is_file():
            self.skipTest("root patches/jest-junit@16.0.0.patch not present in overlay-only tree")
        self.assertEqual(
            RUNNER_PATCH.read_bytes(),
            UPSTREAM_PATCH.read_bytes(),
            ".enact/storybook-runner/patches/jest-junit@16.0.0.patch drifted from patches/jest-junit@16.0.0.patch",
        )

    def test_runner_main_default_roots_and_override_match_upstream(self) -> None:
        runner_text = RUNNER_MAIN.read_text(encoding="utf-8")
        runner_roots = _extract_default_story_roots(runner_text)
        self.assertTrue(runner_roots, "runner main.ts must declare default story roots")
        self.assertIn("STORYBOOK_STORIES", runner_text)

        if UPSTREAM_MAIN.is_file():
            upstream_text = UPSTREAM_MAIN.read_text(encoding="utf-8")
            upstream_roots = _extract_default_story_roots(upstream_text)
            self.assertEqual(
                runner_roots,
                upstream_roots,
                "common/storybook/.storybook-enact-runner/main.ts DEFAULT_STORY_ROOTS drifted from upstream main.ts",
            )
            if "STORYBOOK_STORIES" in upstream_text:
                self.assertIn("STORYBOOK_STORIES", runner_text)

    def test_runner_main_evaluates_default_and_storybook_stories_override(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        eval_code = (
            "import(process.argv[1]).then((m) => process.stdout.write(JSON.stringify(m.default.stories)))"
        )
        # 1. Default (unset STORYBOOK_STORIES)
        env_default = {k: v for k, v in os.environ.items() if k != "STORYBOOK_STORIES"}
        out_default = subprocess.check_output(
            [node, "--input-type=module", "-e", eval_code, RUNNER_MAIN.as_uri()],
            env=env_default,
            text=True,
        )
        expected_default = [
            f"../../../{r}/**/*.stories.@(js|jsx|ts|tsx)"
            for r in _extract_default_story_roots(RUNNER_MAIN.read_text(encoding="utf-8"))
        ]
        self.assertEqual(json.loads(out_default), expected_default)

        # 2. Override with both a directory (with trailing slash) and an individual story file
        env_override = dict(env_default)
        env_override["STORYBOOK_STORIES"] = (
            " frontend/src/lib/ , products/replay/frontend/Player.stories.tsx , "
        )
        out_override = subprocess.check_output(
            [node, "--input-type=module", "-e", eval_code, RUNNER_MAIN.as_uri()],
            env=env_override,
            text=True,
        )
        self.assertEqual(
            json.loads(out_override),
            [
                "../../../frontend/src/lib/**/*.stories.@(js|jsx|ts|tsx)",
                "../../../products/replay/frontend/Player.stories.tsx",
            ],
        )


if __name__ == "__main__":
    unittest.main()

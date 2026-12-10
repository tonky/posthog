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
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER_DIR = REPO_ROOT / ".enact/storybook-runner"
RUNNER_PKG = RUNNER_DIR / "package.json"
RUNNER_LOCK = RUNNER_DIR / "pnpm-lock.yaml"
RUNNER_PATCH = RUNNER_DIR / "patches/jest-junit@16.0.0.patch"
RUNNER_MAIN = REPO_ROOT / "common/storybook/.storybook-enact-runner/main.ts"
SETUP_SCRIPT = REPO_ROOT / "showcase/scripts/setup_storybook_runner.sh"
RUN_STORYBOOK_SCRIPT = REPO_ROOT / "showcase/scripts/run_storybook_tests.sh"
BUILD_ONCE_SCRIPT = REPO_ROOT / "showcase/scripts/build_once.sh"
EXCLUSIVE_SCRIPT = REPO_ROOT / "showcase/scripts/exclusive.sh"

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


class StorybookBuildScopeTest(unittest.TestCase):
    """Gate 148 / 263-sol: build_once.sh key/argv isolation across full and subset STORYBOOK_STORIES."""

    def _seed_build_repo(self) -> Path:
        repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, repo)
        scripts = repo / "showcase" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(RUN_STORYBOOK_SCRIPT, scripts / "run_storybook_tests.sh")
        for helper in ("build_quill.sh", "build_hogvm.sh", "build_products.sh"):
            stub = scripts / helper
            stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
        for rel in (
            "frontend/src/A.stories.tsx",
            "frontend/src/B.stories.tsx",
            "products/replay/frontend/P.stories.tsx",
            "common/storybook/.storybook-enact/main.ts",
            "packages/quill/index.ts",
            "ee/frontend/index.ts",
            "services/mcp/src/ui-apps/index.ts",
            "posthog/templates/replay_player_frame/index.html",
            "package.json",
            "pnpm-lock.yaml",
            "pnpm-workspace.yaml",
            "turbo.json",
            "tsconfig.json",
            "patches/jest-junit@16.0.0.patch",
        ):
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"// {rel}\n", encoding="utf-8")
        (repo / ".gitignore").write_text("common/storybook/dist/\n.enact/\n", encoding="utf-8")
        return repo

    def test_build_once_argv_strictly_separates_full_and_subset_scopes(self) -> None:
        repo = self._seed_build_repo()
        capture_file = repo / "captured_argv.json"
        build_once_stub = repo / "showcase" / "scripts" / "build_once.sh"
        build_once_stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(capture_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        build_once_stub.chmod(0o755)

        def capture_cmd(stories: str | None) -> list[str]:
            env = {k: v for k, v in os.environ.items() if k != "STORYBOOK_STORIES"}
            if stories is not None:
                env["STORYBOOK_STORIES"] = stories
            subprocess.run(
                ["bash", "showcase/scripts/run_storybook_tests.sh", "--build"],
                cwd=repo,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            argv: list[str] = json.loads(capture_file.read_text(encoding="utf-8"))
            sep = argv.index("--")
            return argv[sep + 1 :]

        cmd_unset = capture_cmd(None)
        cmd_empty = capture_cmd("")
        cmd_a = capture_cmd("frontend/src/A.stories.tsx")
        cmd_b = capture_cmd("frontend/src/B.stories.tsx")
        cmd_literal_full = capture_cmd("full")

        self.assertEqual(cmd_unset, cmd_empty)
        self.assertEqual(cmd_unset[-1], "STORYBOOK_STORIES=full")
        self.assertEqual(cmd_a[-1], "STORYBOOK_STORIES=subset:frontend/src/A.stories.tsx")
        self.assertEqual(cmd_b[-1], "STORYBOOK_STORIES=subset:frontend/src/B.stories.tsx")
        self.assertEqual(cmd_literal_full[-1], "STORYBOOK_STORIES=subset:full")
        self.assertEqual(len({tuple(c) for c in (cmd_unset, cmd_a, cmd_b, cmd_literal_full)}), 4)
        self.assertIn("rm -rf common/storybook/dist", " ".join(cmd_unset))

    @unittest.skipUnless(
        os.environ.get("ENACT_EXE") or os.environ.get("ENACT_BIN") or shutil.which("enact"),
        "needs enact",
    )
    def test_build_once_a_to_b_to_a_stamp_isolation(self) -> None:
        repo = self._seed_build_repo()
        scripts = repo / "showcase" / "scripts"
        shutil.copy2(BUILD_ONCE_SCRIPT, scripts / "build_once.sh")
        shutil.copy2(EXCLUSIVE_SCRIPT, scripts / "exclusive.sh")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
            cwd=repo,
            check=True,
        )

        # Stub pnpm to simulate Storybook build writing dist/index.json and a scope-specific marker.
        shim_dir = repo / ".test-bin"
        shim_dir.mkdir()
        build_log = repo / ".enact-build-count"
        pnpm_stub = shim_dir / "pnpm"
        pnpm_stub.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "mkdir -p common/storybook/dist\n"
            'scope="${STORYBOOK_STORIES:-__FULL__}"\n'
            'tag="$(printf "%s" "$scope" | tr "/:, " "____")"\n'
            'printf \'{"scope":"%s"}\\n\' "$scope" > common/storybook/dist/index.json\n'
            'printf "%s\\n" "$scope" > "common/storybook/dist/marker-${tag}"\n'
            f'echo "$scope" >> {str(build_log)!r}\n',
            encoding="utf-8",
        )
        pnpm_stub.chmod(0o755)

        dist = repo / "common" / "storybook" / "dist"
        stamp_file = dist / ".enact-build-key"

        def run_build(stories: str | None) -> tuple[int, str, str, list[str]]:
            env = {k: v for k, v in os.environ.items() if k != "STORYBOOK_STORIES"}
            env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
            if stories is not None:
                env["STORYBOOK_STORIES"] = stories
            subprocess.run(
                ["bash", "showcase/scripts/run_storybook_tests.sh", "--build"],
                cwd=repo,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            builds = len(build_log.read_text(encoding="utf-8").splitlines())
            stamp = stamp_file.read_text(encoding="utf-8").strip()
            index_scope = json.loads((dist / "index.json").read_text(encoding="utf-8"))["scope"]
            markers = sorted(p.name for p in dist.glob("marker-*"))
            return builds, stamp, index_scope, markers

        subset_a = "frontend/src/A.stories.tsx"
        subset_b = "frontend/src/B.stories.tsx"

        # 1. Full build -> cache miss
        b1, k_full, s1, m1 = run_build(None)
        self.assertEqual((b1, s1, m1), (1, "__FULL__", ["marker-__FULL__"]))

        # 2. Full repeat -> cache hit (no rebuild)
        b2, k_full2, s2, m2 = run_build(None)
        self.assertEqual((b2, k_full2, s2, m2), (1, k_full, "__FULL__", ["marker-__FULL__"]))

        # 3. Full -> Subset A -> cache miss, dist wiped so no stale full marker/index remains
        b3, k_a, s3, m3 = run_build(subset_a)
        self.assertEqual(b3, 2)
        self.assertNotEqual(k_a, k_full)
        self.assertEqual(s3, subset_a)
        self.assertEqual(len(m3), 1)
        self.assertNotIn("marker-__FULL__", m3)

        # 4. Subset A repeat -> cache hit
        b4, k_a2, s4, m4 = run_build(subset_a)
        self.assertEqual((b4, k_a2, s4, m4), (2, k_a, subset_a, m3))

        # 5. Subset A -> Subset B -> cache miss, dist wiped
        b5, k_b, s5, m5 = run_build(subset_b)
        self.assertEqual(b5, 3)
        self.assertEqual(len({k_full, k_a, k_b}), 3)
        self.assertEqual(s5, subset_b)
        self.assertEqual(len(m5), 1)
        self.assertNotEqual(m5, m3)

        # 6. Subset B -> Subset A (A -> B -> A) -> cache miss, wipes B, restores A cleanly
        b6, k_a3, s6, m6 = run_build(subset_a)
        self.assertEqual((b6, k_a3, s6, m6), (4, k_a, subset_a, m3))

        # 7. Subset A -> Full -> cache miss, wipes A, restores full cleanly
        b7, k_full3, s7, m7 = run_build(None)
        self.assertEqual((b7, k_full3, s7, m7), (5, k_full, "__FULL__", ["marker-__FULL__"]))


if __name__ == "__main__":
    unittest.main()

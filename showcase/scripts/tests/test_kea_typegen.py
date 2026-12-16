"""Unit tests for showcase/scripts/run_kea_typegen.py."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
WRAPPER = SCRIPTS / "run_kea_typegen.py"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_exec(path: Path, text: str) -> None:
    _write(path, text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class KeaTypegenWrapperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, check=True)

        _write(
            self.repo / "tsconfig.kea-typegen.json",
            json.dumps(
                {
                    "files": [
                        "frontend/src/lib/lemon-ui/LemonField/LemonField.stories.tsx",
                        "frontend/src/lib/lemon-ui/LemonField/LemonField.test.tsx",
                        "frontend/src/lib/logic/bindModalToUrl.test.ts",
                        "frontend/src/lib/logic/scenes/useAttachedLogic.test.tsx",
                        "products/conversations/frontend/scenes/tickets/SupportTicketsScene.test.tsx",
                    ],
                    "include": ["frontend/src/**/*", "products/**/frontend/**/*", "products/**/manifest.tsx"],
                    "exclude": ["**/*.test.*", "**/*.spec.*", "**/*.stories.*"],
                }
            ),
        )
        _write(self.repo / "tsconfig.json", "{}\n")
        _write(self.repo / ".kearc", "{}\n")
        _write(self.repo / "package.json", "{}\n")
        _write(self.repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
        _write(self.repo / "frontend/src/lib/utils/arrays.ts", "export const a = 1;\n")
        _write(self.repo / "frontend/src/lib/utils/arrays.test.ts", "export const t = 1;\n")
        _write(self.repo / "frontend/src/lib/logic/bindModalToUrl.test.ts", "export const b = 1;\n")
        _write(self.repo / "products/analytics/frontend/sceneLogic.ts", "export const s = 1;\n")

        self.invocations = self.repo / ".invocations.log"
        self.stub_bin = self.repo / "stub_kea_typegen.py"
        _write_exec(
            self.stub_bin,
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "repo = pathlib.Path.cwd()\n"
            "with open(repo / '.invocations.log', 'a') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "expected = {\n"
            "    'frontend/src/lib/utils/arraysLogicType.ts',\n"
            "    'products/analytics/frontend/sceneLogicType.ts',\n"
            "}\n"
            "# Mirror --delete: remove any stale *Type.ts in working tree not in expected\n"
            "for p in list(repo.rglob('*Type.ts')):\n"
            "    rel = p.relative_to(repo).as_posix()\n"
            "    if rel.startswith('.typegen/'):\n"
            "        continue\n"
            "    if rel not in expected:\n"
            "        p.unlink()\n"
            "for rel in sorted(expected):\n"
            "    content = '// generated ' + (repo / 'frontend/src/lib/utils/arrays.ts').read_text()\n"
            "    for base in (repo, repo / '.typegen'):\n"
            "        p = base / rel\n"
            "        p.parent.mkdir(parents=True, exist_ok=True)\n"
            "        p.write_text(content)\n",
        )

        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=self.repo, check=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_wrapper(self) -> tuple[subprocess.CompletedProcess[str], float]:
        env = os.environ.copy()
        env["KEA_TYPEGEN_REPO"] = str(self.repo)
        env["KEA_TYPEGEN_BIN"] = str(self.stub_bin)
        t0 = time.monotonic()
        proc = subprocess.run(
            [sys.executable, str(WRAPPER)],
            cwd=self.repo,
            env=env,
            text=True,
            capture_output=True,
        )
        return proc, time.monotonic() - t0

    def _invocation_count(self) -> int:
        if not self.invocations.is_file():
            return 0
        return len([ln for ln in self.invocations.read_text().splitlines() if ln.strip()])

    def test_1_hash_hit_skips_kea_typegen_and_restores_fast(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        self.assertEqual(self._invocation_count(), 1)
        self.assertIn("write --delete --use-cache", self.invocations.read_text())

        # Wipe working-tree *Type.ts (simulating fresh checkout with restored .typegen cache)
        (self.repo / "frontend/src/lib/utils/arraysLogicType.ts").unlink()
        (self.repo / "products/analytics/frontend/sceneLogicType.ts").unlink()

        proc2, elapsed = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 1, "kea-typegen should be skipped on exact manifest hit")
        self.assertIn("Exact input-hash + output-manifest hit", proc2.stdout)
        self.assertTrue((self.repo / "frontend/src/lib/utils/arraysLogicType.ts").is_file())
        self.assertTrue((self.repo / "products/analytics/frontend/sceneLogicType.ts").is_file())
        self.assertLess(elapsed, 5.0)

    def test_2_non_test_frontend_edit_misses_and_refreshes_manifest(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        m1 = json.loads((self.repo / ".typegen/.output-manifest.json").read_text())

        _write(self.repo / "frontend/src/lib/utils/arrays.ts", "export const a = 2;\n")
        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 2)
        m2 = json.loads((self.repo / ".typegen/.output-manifest.json").read_text())
        self.assertNotEqual(m1["input_hash"], m2["input_hash"])

        proc3, _ = self._run_wrapper()
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(self._invocation_count(), 2)

    def test_3_literal_test_file_in_tsconfig_misses_hash(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)

        _write(self.repo / "frontend/src/lib/logic/bindModalToUrl.test.ts", "export const b = 2;\n")
        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 2, "explicitly listed test file in tsconfig.kea-typegen.json must miss")

    def test_4_unlisted_test_file_edit_hits_hash(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)

        _write(self.repo / "frontend/src/lib/utils/arrays.test.ts", "export const t = 2;\n")
        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 1, "unlisted *.test.ts edit must still hit cache")
        self.assertIn("Exact input-hash + output-manifest hit", proc2.stdout)

    def test_5_partial_cache_falls_through_and_repairs_missing_output(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        self.assertEqual(self._invocation_count(), 1)

        # Delete one cached *Type.ts and both working-tree copies, leaving manifest intact
        (self.repo / ".typegen/products/analytics/frontend/sceneLogicType.ts").unlink()
        (self.repo / "frontend/src/lib/utils/arraysLogicType.ts").unlink()
        (self.repo / "products/analytics/frontend/sceneLogicType.ts").unlink()

        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 2, "partial cache must fall through to kea-typegen")
        self.assertIn("incomplete cache", proc2.stdout)
        self.assertTrue((self.repo / "frontend/src/lib/utils/arraysLogicType.ts").is_file())
        self.assertTrue((self.repo / "products/analytics/frontend/sceneLogicType.ts").is_file())
        self.assertTrue((self.repo / ".typegen/products/analytics/frontend/sceneLogicType.ts").is_file())

    def test_6_corrupted_cached_bytes_fall_through_and_repair(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)

        cached = self.repo / ".typegen/frontend/src/lib/utils/arraysLogicType.ts"
        cached.write_text("// CORRUPTED BYTES\n", encoding="utf-8")
        (self.repo / "frontend/src/lib/utils/arraysLogicType.ts").unlink()

        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 2, "corrupted cached bytes must fall through to kea-typegen")
        self.assertIn("digest mismatch", proc2.stdout)
        self.assertNotIn("CORRUPTED", (self.repo / "frontend/src/lib/utils/arraysLogicType.ts").read_text())

    def test_7_extra_stale_file_in_cache_or_working_tree_falls_through_and_cleans(self) -> None:
        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)

        # Case A: extra stale *Type.ts in working tree
        stale_ws = self.repo / "frontend/src/lib/utils/orphanLogicType.ts"
        _write(stale_ws, "// stale orphan\n")
        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 2, "extra working-tree *Type.ts must fall through")
        self.assertIn("extra working-tree", proc2.stdout)
        self.assertFalse(stale_ws.exists(), "stub --delete should have removed stale working-tree *Type.ts")

        # Case B: extra stale *Type.ts in .typegen cache
        stale_cache = self.repo / ".typegen/frontend/src/lib/utils/orphanCacheLogicType.ts"
        _write(stale_cache, "// stale cache orphan\n")
        proc3, _ = self._run_wrapper()
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(self._invocation_count(), 3, "extra cached *Type.ts must fall through")
        self.assertIn("extra cached", proc3.stdout)
        self.assertFalse(stale_cache.exists(), "sync_cache_and_write_manifest must prune stale cached *Type.ts")

    def test_8_inline_mode_zero_external_outputs_hits_when_clean(self) -> None:
        # Mirror PostHog's .kearc ("inline": true): kea-typegen writes 0 *Type.ts files when up to date.
        inline_stub = self.repo / "stub_inline_clean.py"
        _write_exec(
            inline_stub,
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "with open(pathlib.Path.cwd() / '.invocations.log', 'a') as f:\n"
            "    f.write('inline-clean\\n')\n",
        )
        self.stub_bin = inline_stub

        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        self.assertEqual(self._invocation_count(), 1)
        m1 = json.loads((self.repo / ".typegen/.output-manifest.json").read_text())
        self.assertEqual(m1["outputs"], {})

        # Unlisted test edit -> exact manifest hit even with 0 external *Type.ts files!
        _write(self.repo / "frontend/src/lib/utils/arrays.test.ts", "export const t = 99;\n")
        proc2, _ = self._run_wrapper()
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self._invocation_count(), 1, "inline-clean repo must hit fast-path on test-only edit")
        self.assertIn("Exact input-hash + output-manifest hit", proc2.stdout)

    def test_9_inline_mode_mutating_tracked_file_does_not_cache_manifest(self) -> None:
        # If kea-typegen rewrites a tracked inline logic file, do NOT bind pre-rewrite hash to a manifest.
        mutating_stub = self.repo / "stub_inline_mutate.py"
        _write_exec(
            mutating_stub,
            f"#!{sys.executable}\n"
            "import pathlib\n"
            "repo = pathlib.Path.cwd()\n"
            "with open(repo / '.invocations.log', 'a') as f:\n"
            "    f.write('inline-mutate\\n')\n"
            "(repo / 'frontend/src/lib/utils/arrays.ts').write_text('export const a = 42; // inlined\\n')\n",
        )
        self.stub_bin = mutating_stub

        proc1, _ = self._run_wrapper()
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        self.assertEqual(self._invocation_count(), 1)
        self.assertIn("skipping manifest write", proc1.stdout)
        self.assertFalse((self.repo / ".typegen/.output-manifest.json").exists())


if __name__ == "__main__":
    unittest.main()

# canary commit 6: prove sharded + unsharded recording + deterministic pr_pass_reuse carry on eab108e2

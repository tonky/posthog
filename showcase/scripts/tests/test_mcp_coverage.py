"""Regression tests for MCP coverage wiring (unit, Hono, and Cloudflare Workers)
and `.enact/vitest/vitest.sh` Hono attribution routing.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
VITEST_SH = OVERLAY_DIR / ".enact/vitest/vitest.sh"


class McpCoverageWiringTest(unittest.TestCase):
    def _export_pipeline(self) -> dict:
        proc = subprocess.run(
            ["cue", "export", "--out", "json", "-e", "pipeline", "./.enact"],
            cwd=OVERLAY_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_mcp_components_cover_unit_hono_and_workers_and_narrow_not_run(self) -> None:
        pipeline = self._export_pipeline()
        comps = pipeline["components"]

        # 1. mcp covers all unit tests (including non-tests/unit/ files), excludes workers/hono,
        #    and declares integration + live canary explicitly in target_scope.not_run.
        mcp = comps["mcp"]
        self.assertEqual(mcp["target_scope"]["tests"], ["services/mcp/tests/**/*.test.ts"])
        self.assertEqual(
            set(mcp["target_scope"]["exclude"]),
            {"services/mcp/tests/workers/**", "services/mcp/tests/hono/**"},
        )
        not_run_globs = {
            pat
            for entry in mcp["target_scope"]["not_run"]
            for pat in entry["tests"]
        }
        self.assertEqual(
            not_run_globs,
            {"services/mcp/tests/**/*.integration.test.ts", "services/mcp/tests/live/**"},
        )

        # 2. mcp_hono covers tests/hono/**/*.test.ts without depending on frontend/quill.
        hono = comps["mcp_hono"]
        self.assertEqual(hono["depends_on"], ["js-root"])
        self.assertEqual(hono["recorder"], "own_linux")
        self.assertEqual(hono["recorded_by"], ["enact-node"])
        self.assertEqual(hono["target_scope"]["tests"], ["services/mcp/tests/hono/**/*.test.ts"])
        self.assertTrue(
            {
                ".enact/vitest/vitest.sh",
                "services/mcp/vitest.hono.config.mts",
                "services/mcp/tests/hono/setup.ts",
            }.issubset(set(hono["target_scope"]["full_component_paths"]))
        )
        self.assertIn("--config vitest.hono.config.mts", hono["jobs"]["test"]["tasks"][0]["command"])
        self.assertIn('--maxWorkers="${ENACT_SHARD_WORKERS:-2}"', hono["jobs"]["test"]["tasks"][0]["command"])

        # 3. mcp_workers covers tests/workers/**/*.test.ts via trace recorder (workerd runs outside
        #    Node's V8 coverage) without depending on frontend/quill.
        workers = comps["mcp_workers"]
        self.assertEqual(workers["depends_on"], ["js-root"])
        self.assertEqual(workers["recorder"], "trace")
        self.assertEqual(workers["target_scope"]["tests"], ["services/mcp/tests/workers/**/*.test.ts"])
        self.assertTrue(
            {
                "services/mcp/vitest.workers.config.mts",
                "services/mcp/wrangler.jsonc",
                "services/mcp/tests/workers/fixtures/handlers.ts",
            }.issubset(set(workers["target_scope"]["full_component_paths"]))
        )
        self.assertEqual(
            workers["jobs"]["test"]["tasks"][0]["command"],
            "pnpm exec vitest run --config vitest.workers.config.mts {relative_targets}",
        )

        # 4. Top-level tests_not_run.cue no longer blanket-excludes services/mcp/**
        #    and accounts for services/mcp/scripts/load-test.ts.
        top_not_run = {
            pat
            for entry in pipeline["tests_not_run"]
            for pat in entry["tests"]
        }
        self.assertNotIn("services/mcp/**", top_not_run)
        self.assertIn("services/mcp/scripts/load-test.ts", top_not_run)


class VitestHonoRecordingTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        vitest_dir = self.repo / ".enact/vitest"
        vitest_dir.mkdir(parents=True)
        shutil.copy2(VITEST_SH, vitest_dir / "vitest.sh")
        (vitest_dir / "node_marker.mjs").write_text("export default class {}\n", encoding="utf-8")
        self.recorders = self.repo / "recorders"
        (self.recorders / "js").mkdir(parents=True)
        (self.recorders / "js/vitest-attribution.mjs").write_text("export default class {}\n", encoding="utf-8")

        self.pkg = self.repo / "services/mcp"
        (self.pkg / "tests/hono").mkdir(parents=True)
        (self.pkg / "vitest.hono.config.mts").write_text("export default {}\n", encoding="utf-8")
        (self.pkg / "tests/hono/app-routes.test.ts").write_text("", encoding="utf-8")

        self.bin_dir = self.repo / "bin"
        self.bin_dir.mkdir()
        self.log = self.repo / "calls.log"
        self._write_stub(
            "pnpm",
            """#!/usr/bin/env bash
printf 'PNPM:%s|ATTR=%s\\n' "$*" "${ENACT_ATTRIBUTION_FILE:-}" >> "$STUB_LOG"
""",
        )
        self._write_stub(
            "enact",
            """#!/usr/bin/env bash
printf 'ENACT:%s\\n' "$*" >> "$STUB_LOG"
reach=""
attr=""
args=("$@")
i=0
while [ "$i" -lt "${#args[@]}" ]; do
    case "${args[$i]}" in
        --reach-file) reach="${args[$((i+1))]}"; i=$((i+2)) ;;
        --attribution) attr="${args[$((i+1))]}"; i=$((i+2)) ;;
        --) i=$((i+1)); break ;;
        *) i=$((i+1)) ;;
    esac
done
cmd=("${args[@]:$i}")
ENACT_ATTRIBUTION_FILE="$attr" "${cmd[@]}"
cat > "$reach" <<'JSON'
{"targets":{"services/mcp/tests/hono/app-routes.test.ts":{"files":["a.ts"]}}}
JSON
""",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_stub(self, name: str, body: str) -> None:
        path = self.bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _env(self, **extra: str) -> dict[str, str]:
        env = {
            **os.environ,
            "PATH": f"{self.bin_dir}:{os.environ['PATH']}",
            "STUB_LOG": str(self.log),
            "ENACT_EXE": str(self.bin_dir / "enact"),
            "ENACT_RECORDERS_DIR": str(self.recorders),
            "ENACT_VITEST_FORCE_TRACE": "Linux",
        }
        env.update(extra)
        return env

    def test_hono_config_uses_vitest_attribution_pool_forks(self) -> None:
        out_dir = self.repo / "footprints-hono"
        res = subprocess.run(
            [
                str(self.repo / ".enact/vitest/vitest.sh"),
                "run",
                "--config",
                "vitest.hono.config.mts",
                "tests/hono/app-routes.test.ts",
            ],
            cwd=self.pkg,
            env=self._env(ENACT_FOOTPRINT_DIR=str(out_dir)),
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, res.returncode, res.stdout + res.stderr)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any("--attribution" in line for line in lines), lines)
        self.assertTrue(any("--config vitest.hono.config.mts" in line and "--pool=forks" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()

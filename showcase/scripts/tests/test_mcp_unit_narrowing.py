from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
RUN_SCRIPT = OVERLAY_DIR / ".enact/vitest/run_mcp_unit_tests.sh"
NOGLOBAL_CFG = OVERLAY_DIR / ".enact/vitest/mcp.noglobal.config.mts"

PIN_GLOBAL_RE = re.compile(r'^PINNED_GLOBAL_SETUP_SHA256="([0-9a-f]{64})"$', re.M)
PIN_VITEST_RE = re.compile(r'^PINNED_VITEST_CONFIG_SHA256="([0-9a-f]{64})"$', re.M)


def _pinned_hashes() -> tuple[str, str]:
    text = RUN_SCRIPT.read_text(encoding="utf-8")
    gm = PIN_GLOBAL_RE.search(text)
    vm = PIN_VITEST_RE.search(text)
    assert gm and vm, "missing pinned sha256 constants in run_mcp_unit_tests.sh"
    return gm.group(1), vm.group(1)


def _make_executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _build_fake_repo(
    root: Path,
    *,
    global_setup_bytes: bytes,
    vitest_config_bytes: bytes,
    pnpm_script: str,
    vitest_script: str | None = None,
) -> tuple[Path, Path, Path]:
    """Create a minimal fake repo copying the real run_mcp_unit_tests.sh with patched pins."""
    script_dst = root / ".enact/vitest/run_mcp_unit_tests.sh"
    script_dst.parent.mkdir(parents=True, exist_ok=True)
    text = RUN_SCRIPT.read_text(encoding="utf-8")
    g_sha = hashlib.sha256(global_setup_bytes).hexdigest()
    v_sha = hashlib.sha256(vitest_config_bytes).hexdigest()
    text = PIN_GLOBAL_RE.sub(f'PINNED_GLOBAL_SETUP_SHA256="{g_sha}"', text, count=1)
    text = PIN_VITEST_RE.sub(f'PINNED_VITEST_CONFIG_SHA256="{v_sha}"', text, count=1)
    _make_executable(script_dst, text)

    shutil.copy2(NOGLOBAL_CFG, root / ".enact/vitest/mcp.noglobal.config.mts")

    vitest_log = root / "vitest_called.log"
    _make_executable(
        root / ".enact/vitest/vitest.sh",
        vitest_script
        if vitest_script is not None
        else f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "{vitest_log}"
""",
    )

    (root / "services/mcp/tests").mkdir(parents=True, exist_ok=True)
    (root / "services/mcp/scripts").mkdir(parents=True, exist_ok=True)
    (root / "services/mcp/tests/global-setup.ts").write_bytes(global_setup_bytes)
    (root / "services/mcp/vitest.config.mts").write_bytes(vitest_config_bytes)
    (root / "services/mcp/scripts/copy-instructions.ts").write_text("// copier v1\n", encoding="utf-8")

    src_g = root / "products/posthog_ai/skills/querying-posthog-data/references/guidelines.md"
    src_p = root / "products/ai_observability/backend/prompts/parser_recipe_examples.yaml"
    src_g.parent.mkdir(parents=True, exist_ok=True)
    src_p.parent.mkdir(parents=True, exist_ok=True)
    src_g.write_text("# guidelines v1\n", encoding="utf-8")
    src_p.write_text("examples:\n  - a\n", encoding="utf-8")

    bin_dir = root / "fake-bin"
    _make_executable(bin_dir / "pnpm", pnpm_script)
    return script_dst, vitest_log, bin_dir


def _pnpm_counting_copier(counter_log: Path, *, sleep_sec: float = 0.0) -> str:
    delay = f"sleep {sleep_sec}\n" if sleep_sec > 0 else ""
    return f"""#!/usr/bin/env bash
set -euo pipefail
echo copy >> "{counter_log}"
{delay}mkdir -p shared
rm -f shared/guidelines.md shared/parser_recipe_examples.yaml
cp ../../products/posthog_ai/skills/querying-posthog-data/references/guidelines.md shared/guidelines.md
cp ../../products/ai_observability/backend/prompts/parser_recipe_examples.yaml shared/parser_recipe_examples.yaml
"""


class McpUnitNarrowingTest(unittest.TestCase):
    def test_copy_failure_fails_loudly_and_clears_stale_files_before_vitest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script, vitest_log, bin_dir = _build_fake_repo(
                root,
                global_setup_bytes=b"global-setup-v1\n",
                vitest_config_bytes=b"vitest-config-v1\n",
                pnpm_script="#!/usr/bin/env bash\necho 'copy exploded' >&2\nexit 17\n",
            )
            stale_g = root / "services/mcp/shared/guidelines.md"
            stale_p = root / "services/mcp/shared/parser_recipe_examples.yaml"
            stale_g.parent.mkdir(parents=True, exist_ok=True)
            stale_g.write_text("STALE", encoding="utf-8")
            stale_p.write_text("STALE", encoding="utf-8")

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TMPDIR"] = str(root / "tmp-fail")
            Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
            res = subprocess.run(
                [str(script), "tests/unit/exec.test.ts"],
                cwd=root / "services/mcp",
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 17, res.stderr)
            self.assertFalse(vitest_log.exists(), "vitest.sh must NOT be invoked when copy-instructions fails")
            self.assertFalse(stale_g.exists(), "stale guidelines.md must be removed before copy-instructions runs")
            self.assertFalse(stale_p.exists(), "stale parser_recipe_examples.yaml must be removed before copy-instructions runs")

    def test_copy_writing_nothing_or_empty_or_mismatched_fails_before_vitest(self) -> None:
        bad_scripts = [
            ("noop", "#!/usr/bin/env bash\nexit 0\n"),
            (
                "empty",
                "#!/usr/bin/env bash\nmkdir -p shared && : > shared/guidelines.md && : > shared/parser_recipe_examples.yaml\n",
            ),
            (
                "mismatched",
                "#!/usr/bin/env bash\nmkdir -p shared && echo wrong > shared/guidelines.md && echo wrong > shared/parser_recipe_examples.yaml\n",
            ),
        ]
        for label, body in bad_scripts:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                script, vitest_log, bin_dir = _build_fake_repo(
                    root,
                    global_setup_bytes=b"global-setup-v1\n",
                    vitest_config_bytes=b"vitest-config-v1\n",
                    pnpm_script=body,
                )
                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env['PATH']}"
                env["TMPDIR"] = str(root / f"tmp-{label}")
                Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
                res = subprocess.run(
                    [str(script), "tests/unit/exec.test.ts"],
                    cwd=root / "services/mcp",
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(res.returncode, 0, f"expected failure for {label}")
                self.assertFalse(vitest_log.exists(), f"vitest.sh must NOT run on {label}")
                self.assertFalse((root / "services/mcp/shared/guidelines.md").exists())
                self.assertFalse((root / "services/mcp/shared/parser_recipe_examples.yaml").exists())

    def test_happy_path_and_reuse_preserve_inodes_without_unlinking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter_log = root / "copy_count.log"
            script, vitest_log, bin_dir = _build_fake_repo(
                root,
                global_setup_bytes=b"global-setup-v1\n",
                vitest_config_bytes=b"vitest-config-v1\n",
                pnpm_script=_pnpm_counting_copier(counter_log),
            )
            env1 = os.environ.copy()
            env1["PATH"] = f"{bin_dir}:{env1['PATH']}"
            env1["TMPDIR"] = str(root / "shard-tmp-1")
            Path(env1["TMPDIR"]).mkdir(parents=True, exist_ok=True)

            res1 = subprocess.run(
                [str(script), "tests/unit/exec.test.ts"],
                cwd=root / "services/mcp",
                env=env1,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res1.returncode, 0, res1.stderr)
            args = vitest_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(args[0], "run")
            self.assertEqual(args[1], "--config")
            self.assertTrue(args[2].endswith("/.enact/vitest/mcp.noglobal.config.mts"), args)
            self.assertEqual(args[3:6], ["--project", "unit", "--testTimeout=30000"])
            self.assertEqual(args[6:], ["tests/unit/exec.test.ts"])

            dst_g = root / "services/mcp/shared/guidelines.md"
            dst_p = root / "services/mcp/shared/parser_recipe_examples.yaml"
            inodes_before = (dst_g.stat().st_ino, dst_p.stat().st_ino)
            self.assertEqual(len(counter_log.read_text(encoding="utf-8").splitlines()), 1)

            # Second run with a DIFFERENT per-shard TMPDIR and unchanged inputs must still reuse without unlinking.
            env2 = os.environ.copy()
            env2["PATH"] = f"{bin_dir}:{env2['PATH']}"
            env2["TMPDIR"] = str(root / "shard-tmp-2")
            Path(env2["TMPDIR"]).mkdir(parents=True, exist_ok=True)
            res2 = subprocess.run(
                [str(script), "tests/unit/execute-sql-description.test.ts"],
                cwd=root / "services/mcp",
                env=env2,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual((dst_g.stat().st_ino, dst_p.stat().st_ino), inodes_before)
            self.assertEqual(len(counter_log.read_text(encoding="utf-8").splitlines()), 1)

    def test_invalidation_on_output_corruption_missing_or_input_or_copier_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter_log = root / "copy_count.log"
            script, _, bin_dir = _build_fake_repo(
                root,
                global_setup_bytes=b"global-setup-v1\n",
                vitest_config_bytes=b"vitest-config-v1\n",
                pnpm_script=_pnpm_counting_copier(counter_log),
            )
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["TMPDIR"] = str(root / "shard-tmp-inv")
            Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)

            def run_once() -> None:
                res = subprocess.run(
                    [str(script), "tests/unit/exec.test.ts"],
                    cwd=root / "services/mcp",
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

            def copies() -> int:
                return len(counter_log.read_text(encoding="utf-8").splitlines())

            dst_g = root / "services/mcp/shared/guidelines.md"
            dst_p = root / "services/mcp/shared/parser_recipe_examples.yaml"
            src_g = root / "products/posthog_ai/skills/querying-posthog-data/references/guidelines.md"
            src_p = root / "products/ai_observability/backend/prompts/parser_recipe_examples.yaml"
            copier = root / "services/mcp/scripts/copy-instructions.ts"
            stamp_file = root / ".enact/state/locks/mcp-shared-prep.stamp"

            run_once()
            self.assertEqual(copies(), 1)
            self.assertTrue(stamp_file.is_file())

            # 1. Corrupt output (stamp still present) -> must re-copy and heal output.
            dst_g.write_text("CORRUPTED\n", encoding="utf-8")
            run_once()
            self.assertEqual(copies(), 2)
            self.assertEqual(dst_g.read_text(encoding="utf-8"), src_g.read_text(encoding="utf-8"))

            # 2. Delete output (stamp still present) -> must re-copy.
            dst_p.unlink()
            run_once()
            self.assertEqual(copies(), 3)
            self.assertEqual(dst_p.read_text(encoding="utf-8"), src_p.read_text(encoding="utf-8"))

            # 3. Edit source guidelines.md -> must re-copy and refresh.
            src_g.write_text("# guidelines v2\n", encoding="utf-8")
            run_once()
            self.assertEqual(copies(), 4)
            self.assertEqual(dst_g.read_text(encoding="utf-8"), "# guidelines v2\n")

            # 4. Edit source parser_recipe_examples.yaml -> must re-copy and refresh.
            src_p.write_text("examples:\n  - b\n", encoding="utf-8")
            run_once()
            self.assertEqual(copies(), 5)
            self.assertEqual(dst_p.read_text(encoding="utf-8"), "examples:\n  - b\n")

            # 5. Edit copy-instructions.ts -> copier identity changed, must re-copy.
            copier.write_text("// copier v2\n", encoding="utf-8")
            run_once()
            self.assertEqual(copies(), 6)

            # 6. Failure after invalidation removes stale outputs and stamp, never invokes vitest.
            (bin_dir / "pnpm").write_text("#!/usr/bin/env bash\nexit 9\n", encoding="utf-8")
            (root / "vitest_called.log").unlink(missing_ok=True)
            copier.write_text("// copier v3\n", encoding="utf-8")
            bad = subprocess.run(
                [str(script), "tests/unit/exec.test.ts"],
                cwd=root / "services/mcp",
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(bad.returncode, 9, bad.stderr)
            self.assertFalse((root / "vitest_called.log").exists())
            self.assertFalse(dst_g.exists())
            self.assertFalse(dst_p.exists())
            self.assertFalse(stamp_file.exists())

    def test_overlapping_reader_and_writer_sees_zero_enoent_and_unchanged_inodes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter_log = root / "copy_count.log"
            script, _, bin_dir = _build_fake_repo(
                root,
                global_setup_bytes=b"global-setup-v1\n",
                vitest_config_bytes=b"vitest-config-v1\n",
                pnpm_script=_pnpm_counting_copier(counter_log),
            )
            env0 = os.environ.copy()
            env0["PATH"] = f"{bin_dir}:{env0['PATH']}"
            env0["TMPDIR"] = str(root / "shard-tmp-warm")
            Path(env0["TMPDIR"]).mkdir(parents=True, exist_ok=True)

            # Warm once so files exist as if shard 1 is already running vitest.
            first = subprocess.run(
                [str(script), "tests/unit/exec.test.ts"],
                cwd=root / "services/mcp",
                env=env0,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            dst_g = root / "services/mcp/shared/guidelines.md"
            dst_p = root / "services/mcp/shared/parser_recipe_examples.yaml"
            inodes_before = (dst_g.stat().st_ino, dst_p.stat().st_ino)

            stop = threading.Event()
            read_errors: list[str] = []
            read_count = 0

            def reader() -> None:
                nonlocal read_count
                while not stop.is_set():
                    try:
                        g = dst_g.read_text(encoding="utf-8")
                        p = dst_p.read_text(encoding="utf-8")
                        if not g or not p:
                            read_errors.append("empty read")
                        read_count += 1
                    except Exception as exc:  # noqa: BLE001
                        read_errors.append(repr(exc))

            t = threading.Thread(target=reader, daemon=True)
            t.start()
            try:
                for i in range(4):
                    env_i = os.environ.copy()
                    env_i["PATH"] = f"{bin_dir}:{env_i['PATH']}"
                    env_i["TMPDIR"] = str(root / f"shard-tmp-reader-{i}")
                    Path(env_i["TMPDIR"]).mkdir(parents=True, exist_ok=True)
                    res = subprocess.run(
                        [str(script), "tests/unit/execute-sql-description.test.ts"],
                        cwd=root / "services/mcp",
                        env=env_i,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
            finally:
                stop.set()
                t.join(timeout=5)

            self.assertGreater(read_count, 0)
            self.assertEqual(read_errors, [], f"reader saw errors while second wrapper ran: {read_errors}")
            self.assertEqual((dst_g.stat().st_ino, dst_p.stat().st_ino), inodes_before)
            self.assertEqual(len(counter_log.read_text(encoding="utf-8").splitlines()), 1)

    def test_four_way_concurrent_cold_start_copies_once_and_overlaps_vitest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter_log = root / "copy_count.log"
            timing_log = root / "vitest_timings.log"
            vitest_overlap = f"""#!/usr/bin/env bash
set -euo pipefail
python3 - "$PWD" "{timing_log}" "$$" <<'PY'
import sys, time
from pathlib import Path

mcp_dir, log_path, pid = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
t0 = time.monotonic()
g = (mcp_dir / "shared/guidelines.md").read_text(encoding="utf-8")
p = (mcp_dir / "shared/parser_recipe_examples.yaml").read_text(encoding="utf-8")
assert g == "# guidelines v1\\n", repr(g)
assert p == "examples:\\n  - a\\n", repr(p)
time.sleep(0.35)
# Re-read after sleep to prove no late-arriving shard unlinked the files.
assert (mcp_dir / "shared/guidelines.md").read_text(encoding="utf-8") == g
assert (mcp_dir / "shared/parser_recipe_examples.yaml").read_text(encoding="utf-8") == p
t1 = time.monotonic()
with log_path.open("a", encoding="utf-8") as f:
    f.write(f"{{pid}} {{t0:.6f}} {{t1:.6f}}\\n")
PY
"""
            script, _, bin_dir = _build_fake_repo(
                root,
                global_setup_bytes=b"global-setup-v1\n",
                vitest_config_bytes=b"vitest-config-v1\n",
                pnpm_script=_pnpm_counting_copier(counter_log, sleep_sec=0.25),
                vitest_script=vitest_overlap,
            )

            # Mirror enact-runner's ShardTemp: each concurrent shard gets its own distinct TMPDIR.
            procs = []
            for i in range(4):
                shard_tmp = root / f"shard-tmp-{i}"
                shard_tmp.mkdir(parents=True, exist_ok=True)
                env_i = os.environ.copy()
                env_i.pop("ENACT_MCP_PREP_STATE_DIR", None)
                env_i["PATH"] = f"{bin_dir}:{env_i['PATH']}"
                env_i["TMPDIR"] = str(shard_tmp)
                procs.append(
                    subprocess.Popen(
                        [str(script), f"tests/unit/shard{i}.test.ts"],
                        cwd=root / "services/mcp",
                        env=env_i,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )
            for i, proc in enumerate(procs):
                out, err = proc.communicate(timeout=20)
                self.assertEqual(proc.returncode, 0, f"shard {i} failed: stdout={out} stderr={err}")

            # Copier ran exactly once across all 4 cold shards despite distinct TMPDIRs.
            self.assertEqual(len(counter_log.read_text(encoding="utf-8").splitlines()), 1)

            # All 4 vitest runs overlapped in wall time (lock released before exec vitest.sh).
            intervals = []
            for line in timing_log.read_text(encoding="utf-8").splitlines():
                _, s, e = line.split()
                intervals.append((float(s), float(e)))
            self.assertEqual(len(intervals), 4)
            latest_start = max(s for s, _ in intervals)
            earliest_end = min(e for _, e in intervals)
            self.assertLess(
                latest_start,
                earliest_end,
                f"expected all 4 vitest runs to overlap (lock released before exec): {intervals}",
            )

    def test_pin_mutation_fails_closed_for_both_upstream_files(self) -> None:
        for mutated_rel in ("services/mcp/tests/global-setup.ts", "services/mcp/vitest.config.mts"):
            with self.subTest(mutated=mutated_rel), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                script, vitest_log, bin_dir = _build_fake_repo(
                    root,
                    global_setup_bytes=b"global-setup-v1\n",
                    vitest_config_bytes=b"vitest-config-v1\n",
                    pnpm_script="#!/usr/bin/env bash\nexit 0\n",
                )
                # Control: --check-pins passes before mutation.
                ok = subprocess.run([str(script), "--check-pins", str(root)], capture_output=True, text=True)
                self.assertEqual(ok.returncode, 0, ok.stderr)

                # Mutate the upstream file: both --check-pins and full run must fail closed.
                (root / mutated_rel).write_bytes(b"drifted-upstream-content\n")
                bad_check = subprocess.run([str(script), "--check-pins", str(root)], capture_output=True, text=True)
                self.assertNotEqual(bad_check.returncode, 0)
                self.assertIn(mutated_rel, bad_check.stderr)

                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env['PATH']}"
                env["TMPDIR"] = str(root / "shard-tmp-pin")
                Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
                bad_run = subprocess.run(
                    [str(script), "tests/unit/exec.test.ts"],
                    cwd=root / "services/mcp",
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(bad_run.returncode, 0)
                self.assertIn(mutated_rel, bad_run.stderr)
                self.assertFalse(vitest_log.exists(), "vitest.sh must NOT run after upstream drift")

    def test_cue_wiring_covers_derived_producer_and_full_component_guards(self) -> None:
        proc = subprocess.run(
            ["cue", "export", "--out", "json", "-e", "pipeline", "./.enact"],
            cwd=OVERLAY_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        pipeline = json.loads(proc.stdout)

        derived = pipeline["analysis"]["derived"]
        by_output = {tuple(r["outputs"]): set(r["inputs"]) for r in derived}
        self.assertIn(
            "services/mcp/scripts/copy-instructions.ts",
            by_output[("services/mcp/shared/guidelines.md",)],
        )
        self.assertIn(
            "services/mcp/scripts/copy-instructions.ts",
            by_output[("services/mcp/shared/parser_recipe_examples.yaml",)],
        )

        mcp = pipeline["components"]["mcp"]
        full_paths = set(mcp["target_scope"]["full_component_paths"])
        for req in (
            ".enact/vitest/run_mcp_unit_tests.sh",
            ".enact/vitest/vitest.sh",
            ".enact/vitest/mcp.noglobal.config.mts",
            "services/mcp/tests/global-setup.ts",
            "services/mcp/vitest.config.mts",
        ):
            self.assertIn(req, full_paths)

    def test_sync_time_upstream_mcp_pins_match_if_present(self) -> None:
        """When synced into a PostHog checkout containing upstream MCP files, fail on any drift."""
        g = OVERLAY_DIR / "services/mcp/tests/global-setup.ts"
        v = OVERLAY_DIR / "services/mcp/vitest.config.mts"
        if not g.is_file() and not v.is_file():
            return
        res = subprocess.run(
            [str(RUN_SCRIPT), "--check-pins", str(OVERLAY_DIR)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()

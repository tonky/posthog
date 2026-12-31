"""Unit tests for Board 323 opt-in PostHog E2E Node setup overlap (unrecorded runs only)."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
RUN_E2E_SH = OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh"
LIVE_POSTHOG_SH = OVERLAY_DIR / "showcase" / "scripts" / "live_posthog.sh"
COMP_E2E_CUE = OVERLAY_DIR / ".enact" / "comp_e2e.cue"


def _extract_fn(text: str, name: str) -> str:
    start = text.index(f"{name}() {{")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


class TestE2ENodeOverlap(unittest.TestCase):
    def setUp(self) -> None:
        self.run_text = RUN_E2E_SH.read_text(encoding="utf-8")
        self.cue_text = COMP_E2E_CUE.read_text(encoding="utf-8")
        self.helpers = "\n".join(
            _extract_fn(self.run_text, name)
            for name in (
                "e2e_phase_log",
                "e2e_should_overlap_node_setup",
                "e2e_node_setup_launch",
                "e2e_node_setup_join",
            )
        )

    def _preamble(self, root: Path, logs: Path, *, live_recording: str = "") -> str:
        return f"""
set -euo pipefail
e2e_script_t0=$SECONDS
root="{root}"
live_logs="{logs}"
node_setup_pid=""
node_setup_t0=0
node_setup_log=""
node_setup_done_file=""
source "{LIVE_POSTHOG_SH}"
live_recording="{live_recording}"
{self.helpers}
"""

    def test_wiring_opt_in_defaults_and_comp_e2e_order(self) -> None:
        verify_pos = self.cue_text.index('name:    "Verify Restored E2E Outputs"')
        setup_pos = self.cue_text.index('name:    "Setup E2E Node Dependencies"')
        run_pos = self.cue_text.index('name:    "Run Tests"')
        self.assertLess(verify_pos, setup_pos)
        self.assertLess(setup_pos, run_pos)
        self.assertIn("ENACT_FOOTPRINT_DIR:-", self.cue_text)
        cue_defaults = set(re.findall(r"ENACT_E2E_OVERLAP_NODE:-([01])", self.cue_text))
        run_defaults = set(re.findall(r"ENACT_E2E_OVERLAP_NODE:-([01])", self.run_text))
        self.assertEqual(cue_defaults, {"1"}, f"expected comp_e2e.cue default 1, got {cue_defaults}")
        self.assertEqual(run_defaults, cue_defaults, "comp_e2e.cue and run_e2e_tests.sh defaults must match")
        self.assertIn("exec showcase/scripts/setup_e2e_runner.sh", self.cue_text)
        self.assertNotIn('env:     ENACT_E2E_OVERLAP_NODE: "1"', self.cue_text)
        self.assertNotIn("canary-only", self.cue_text)

        # Uses #694 live_start_async directly (no os.setsid / custom _reap / e2e_kill_and_reap_pid).
        self.assertNotIn("os.setsid", self.run_text)
        self.assertNotIn("_reap()", self.run_text)
        self.assertNotIn("e2e_kill_and_reap_pid", self.run_text)
        self.assertIn('command -v timeout >/dev/null 2>&1 && timeout_cmd=(timeout -k 10 10m)', self.run_text)
        self.assertIn('live_start_async node_setup ${timeout_cmd[@]+"${timeout_cmd[@]}"}', self.run_text)

        # Ordering invariants: launch after live_setup_done, before live_run proxy and live_record; join before services_launch.
        self.assertLess(
            self.run_text.index('phase=live_setup_done'),
            self.run_text.index("\ne2e_node_setup_launch\n"),
        )
        self.assertLess(
            self.run_text.index("\ne2e_node_setup_launch\n"),
            self.run_text.index("HTTP_PROXY=http://127.0.0.1:9"),
        )
        self.assertLess(
            self.run_text.index("\ne2e_node_setup_launch\n"),
            self.run_text.index("\nlive_record\n"),
        )
        self.assertLess(
            self.run_text.index("\ne2e_node_setup_launch\n"),
            self.run_text.index('e2e_phase_log "phase=collectstatic_launch"'),
        )
        self.assertLess(
            self.run_text.index('e2e_phase_log "phase=setup_dev_done '),
            self.run_text.index("\ne2e_node_setup_join\n"),
        )
        self.assertLess(
            self.run_text.index("\ne2e_node_setup_join\n"),
            self.run_text.index('e2e_phase_log "phase=services_launch"'),
        )

    def test_overlap_disabled_by_default_zero_or_recording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            marker = root / "ran"
            installer = root / "installer.sh"
            installer.write_text(f"#!/usr/bin/env bash\ntouch '{marker}'\n", encoding="utf-8")
            installer.chmod(0o755)

            cases = (
                {"live_recording": "", "env_extra": {"ENACT_E2E_OVERLAP_NODE": "0"}},
                {"live_recording": "1", "env_extra": {}},  # unset default 1 but recording -> serial
                {"live_recording": "1", "env_extra": {"ENACT_E2E_OVERLAP_NODE": "1"}},
                {
                    "live_recording": "",
                    "env_extra": {"ENACT_E2E_OVERLAP_NODE": "1", "ENACT_FOOTPRINT_DIR": str(root / "fp")},
                },
            )
            for case in cases:
                with self.subTest(case=case):
                    marker.unlink(missing_ok=True)
                    env = os.environ.copy()
                    env.pop("ENACT_FOOTPRINT_DIR", None)
                    env.pop("ENACT_E2E_OVERLAP_NODE", None)
                    env["ENACT_E2E_NODE_SETUP_CMD"] = str(installer)
                    env.update(case["env_extra"])
                    script = (
                        self._preamble(root, logs, live_recording=case["live_recording"])
                        + 'e2e_node_setup_launch\n[ -z "$node_setup_pid" ]\ne2e_node_setup_join\n'
                    )
                    res = subprocess.run(
                        ["bash", "-c", script], cwd=root, env=env, text=True, capture_output=True
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertFalse(marker.exists(), f"installer must not run in {case}")
                    self.assertNotIn("phase=node_setup_launch", res.stderr)
                    self.assertNotIn("phase=node_setup_done", res.stderr)

    def test_opt_in_preserves_ambient_proxy_and_emits_phase_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            env_dump = root / "env.txt"
            installer = root / "installer.sh"
            installer.write_text(
                f"#!/usr/bin/env bash\nenv > '{env_dump}'\necho 'Progress: resolved 1270, reused 0, downloaded 1270, added 1270, done'\necho 'e2e_npm_native_cache: restored 12 verified native binary(ies) across 6 entry(ies) (4457248 bytes, 0 compiles, key=abc)'\n",
                encoding="utf-8",
            )
            installer.chmod(0o755)
            env = os.environ.copy()
            env.pop("ENACT_FOOTPRINT_DIR", None)
            env.pop("ENACT_E2E_OVERLAP_NODE", None)  # unset -> default ON (1)
            env["ENACT_E2E_NODE_SETUP_CMD"] = str(installer)
            env["HTTP_PROXY"] = "http://corp-proxy.example:3128"
            env["HTTPS_PROXY"] = "http://corp-proxy.example:3128"
            env["NO_PROXY"] = "internal.example"
            env["NODE_OPTIONS"] = "--max-old-space-size=1024"

            script = (
                self._preamble(root, logs)
                + "trap live_stop EXIT\n"
                + "e2e_node_setup_launch\n"
                + "e2e_node_setup_join\n"
                + 'e2e_phase_log "phase=services_launch"\n'
                + '[ "${#live_pids[@]}" -eq 0 ]\n'
            )
            res = subprocess.run(
                ["bash", "-c", script], cwd=root, env=env, text=True, capture_output=True
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            dumped = env_dump.read_text(encoding="utf-8")
            self.assertIn("HTTP_PROXY=http://corp-proxy.example:3128", dumped)
            self.assertIn("HTTPS_PROXY=http://corp-proxy.example:3128", dumped)
            self.assertIn("NO_PROXY=internal.example", dumped)
            self.assertIn("NODE_OPTIONS=--max-old-space-size=1024", dumped)
            self.assertIn("phase=node_setup_launch", res.stderr)
            self.assertIsNotNone(
                re.search(
                    r"phase=node_setup_done node_setup_total=\d+s node_setup_wait=\d+s node_setup_done_at=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
                    res.stderr,
                ),
                f"missing/malformed node_setup_done log: {res.stderr}",
            )
            self.assertLess(res.stderr.index("phase=node_setup_done"), res.stderr.index("phase=services_launch"))
            self.assertIn("node_setup_summary: e2e_npm_native_cache: restored 12 verified native binary(ies)", res.stderr)
            self.assertIn("node_setup_summary: Progress: resolved 1270, reused 0, downloaded 1270, added 1270, done", res.stderr)

    def test_timeout_wrapper_used_when_present_and_omitted_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            args_file = root / "timeout_args.txt"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_timeout = fake_bin / "timeout"
            fake_timeout.write_text(
                f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{args_file}'\nshift 3\nexec \"$@\"\n",
                encoding="utf-8",
            )
            fake_timeout.chmod(0o755)
            installer = root / "installer.sh"
            installer.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
            installer.chmod(0o755)

            # With `timeout` available -> passes `-k 10 10m` as outermost command.
            env_with = os.environ.copy()
            env_with.pop("ENACT_FOOTPRINT_DIR", None)
            env_with["PATH"] = f"{fake_bin}:{env_with['PATH']}"
            env_with["ENACT_E2E_OVERLAP_NODE"] = "1"
            env_with["ENACT_E2E_NODE_SETUP_CMD"] = str(installer)
            res = subprocess.run(
                ["bash", "-c", self._preamble(root, logs) + "e2e_node_setup_launch\ne2e_node_setup_join\n"],
                cwd=root,
                env=env_with,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            argv = args_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(argv[:4], ["-k", "10", "10m", "bash"])

            # Without `timeout` (simulates macOS) -> still launches cleanly via bash directly.
            args_file.unlink()
            env_without = os.environ.copy()
            env_without.pop("ENACT_FOOTPRINT_DIR", None)
            env_without["ENACT_E2E_OVERLAP_NODE"] = "1"
            env_without["ENACT_E2E_NODE_SETUP_CMD"] = str(installer)
            res2 = subprocess.run(
                [
                    "bash",
                    "-c",
                    self._preamble(root, logs)
                    + "command() { [ \"$2\" = timeout ] && return 1; builtin command \"$@\"; }\n"
                    + "e2e_node_setup_launch\ne2e_node_setup_join\n",
                ],
                cwd=root,
                env=env_without,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertFalse(args_file.exists())

    def test_join_failure_delegates_to_exit_trap_and_preserves_rc_and_log(self) -> None:
        # Pure Mac-safe check: stub live_start_async / live_forget_pid / live_stop so zero raw group signals run on Mac.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            stop_log = root / "stop.log"
            installer = root / "installer.sh"
            installer.write_text(
                "#!/usr/bin/env bash\necho 'ERR_PNPM_LOCKFILE_MISMATCH simulated'\nexit 37\n",
                encoding="utf-8",
            )
            installer.chmod(0o755)
            env = os.environ.copy()
            env.pop("ENACT_FOOTPRINT_DIR", None)
            env["ENACT_E2E_OVERLAP_NODE"] = "1"
            env["ENACT_E2E_NODE_SETUP_CMD"] = str(installer)

            script = (
                self._preamble(root, logs)
                + f"""
live_start_async() {{
    local name="$1"; shift
    "$@" >"$live_logs/$name.log" 2>&1 &
    LIVE_LAST_PID=$!
    live_pids+=("$LIVE_LAST_PID")
    live_pid_names+=("$name")
}}
live_stop() {{
    local rc=$?
    printf 'rc=%s names=%s\\n' "$rc" "${{live_pid_names[*]}}" > "{stop_log}"
}}
trap live_stop EXIT
live_pids=(999001 999002)
live_pid_names=(setup_dev server)
e2e_node_setup_launch
e2e_node_setup_join
e2e_phase_log "phase=services_launch"
"""
            )
            res = subprocess.run(
                ["bash", "-c", script], cwd=root, env=env, text=True, capture_output=True
            )
            self.assertEqual(res.returncode, 37, res.stderr)
            self.assertNotIn("phase=services_launch", res.stderr)
            self.assertIn("run_e2e_tests.sh: node_setup failed (37)", res.stderr)
            self.assertIn("ERR_PNPM_LOCKFILE_MISMATCH simulated", res.stderr)
            self.assertEqual(
                stop_log.read_text(encoding="utf-8").strip(),
                "rc=37 names=setup_dev server node_setup",
            )


if __name__ == "__main__":
    unittest.main()

"""Regression tests for dedicated process-group cleanup in live_posthog.sh (Board 357).

Split into two classes per review (`357-opus-pg-cleanup-review`):
- `TestLivePgidGuards`: Mac-safe checks (no group signals sent). Covers the PGID refusal table,
  `run_e2e_tests.sh` failure-branch contract, and `live_stop_from` post-KILL drain retention.
- `TestLiveProcessGroupCleanup`: Group-signal integration tests. Run in a throwaway PID namespace
  on Linux (`unshare -Urpf --kill-child --mount-proc python3 -m unittest ...`).
"""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
LIVE_POSTHOG_SH = OVERLAY_DIR / "showcase" / "scripts" / "live_posthog.sh"
RUN_E2E_SH = OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh"


def _base_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    if extra:
        env.update(extra)
    return env


def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        time.sleep(0.05)
    raise TimeoutError(f"timed out waiting for {path}")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    res = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    stat = res.stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def _pgid_members(pgid: int) -> list[tuple[int, str]]:
    res = subprocess.run(
        ["ps", "-e", "-o", "pid=,pgid=,stat="],
        capture_output=True,
        text=True,
        check=False,
    )
    members: list[tuple[int, str]] = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            row_pgid = int(parts[1])
        except ValueError:
            continue
        stat = parts[2]
        if row_pgid == pgid and not stat.startswith("Z"):
            members.append((pid, stat))
    return members


def _cleanup_pgid_if_ours(pgid: int, known_pids: set[int], *, drained: bool) -> None:
    """Never signal a PGID once already observed empty; only clean up known live members we started."""
    if drained or pgid <= 1:
        return
    live_member_pids = {pid for pid, _ in _pgid_members(pgid)}
    if not (live_member_pids & known_pids):
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class TestLivePgidGuards(unittest.TestCase):
    """Mac-safe checks: zero group signals sent."""

    def test_pgid_guard_refuses_self_parent_and_invalid_pgids(self) -> None:
        """Test 3: guard refuses self_pgid, parent_pgid, 0, 1, empty, non-numeric, and mismatched PID!=PGID."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            sentinel_pid_file = tmp / "sentinel.pid"
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""

# Spawn a sentinel process staying in our own process group (must never be killed!).
python3 -c 'import os, time; open("{sentinel_pid_file}", "w").write(str(os.getpid())); time.sleep(30)' >/dev/null 2>&1 &
sentinel_pid=$!
trap 'kill -KILL "$sentinel_pid" 2>/dev/null || true; wait "$sentinel_pid" 2>/dev/null || true' EXIT
while [ ! -s "{sentinel_pid_file}" ]; do sleep 0.05; done

self_pgid="$(_live_get_pgid "$$")"
parent_pgid="$(_live_get_pgid "$PPID" || true)"

assert_rejected() {{
    local label="$1" pid="$2" pgid="$3" rc=0
    _live_check_pgid "$pid" "$pgid" || rc=$?
    if [ "$rc" -ne 1 ]; then
        echo "FAIL $label: expected rc=1 got rc=$rc (pid=$pid pgid=$pgid)" >&2
        exit 1
    fi
}}

assert_rejected "pgid=0" "12345" "0"
assert_rejected "pgid=1" "12345" "1"
assert_rejected "pgid=empty" "12345" ""
assert_rejected "pgid=alpha" "12345" "notanumber"
assert_rejected "pgid=neg" "12345" "-123"
assert_rejected "mismatch" "12345" "54321"
assert_rejected "self_pgid" "$self_pgid" "$self_pgid"
if [ -n "$parent_pgid" ]; then
    assert_rejected "parent_pgid" "$parent_pgid" "$parent_pgid"
fi

# Startup-race case: live PID is still in self_pgid while recorded PGID == PID.
# Must return rc=2 (direct PID only, NEVER group signal).
rc=0
_live_check_pgid "$sentinel_pid" "$sentinel_pid" || rc=$?
if [ "$rc" -ne 2 ]; then
    echo "FAIL startup_race: expected rc=2 got rc=$rc" >&2
    exit 1
fi

# Behavioral check: live_stop refuses all invalid entries and leaves sentinel alive.
live_pids=("$sentinel_pid" "$sentinel_pid" "$sentinel_pid" "$sentinel_pid" "$sentinel_pid" "$sentinel_pid" "$self_pgid")
live_pid_names=("zero" "one" "empty" "alpha" "mismatch" "self" "selfleader")
live_pgids=("0" "1" "" "abc" "99999" "$self_pgid" "$self_pgid")
live_stop

kill -0 "$sentinel_pid" 2>/dev/null || {{ echo "FAIL: sentinel was killed!" >&2; exit 1; }}
kill -TERM "$sentinel_pid" 2>/dev/null || true
wait "$sentinel_pid" 2>/dev/null || true
echo "GUARD_OK"
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
            self.assertIn("GUARD_OK", res.stdout)
            self.assertIn("refusing to signal unsafe pgid=", res.stderr)

    def test_run_e2e_tests_failure_branches_defer_to_exit_trap(self) -> None:
        """Early failure branches must not PID-kill/wait/forget live services before EXIT drains their groups."""
        text = RUN_E2E_SH.read_text(encoding="utf-8")
        cs_marker = 'if [ "$collectstatic_rc" -ne 0 ]; then'
        cs_start = text.index(cs_marker)
        cs_block = text[cs_start : text.index("\nfi", cs_start) + 3]
        self.assertNotIn("kill -KILL", cs_block)
        self.assertNotIn("live_forget_pid", cs_block)
        self.assertIn('exit "$collectstatic_rc"', cs_block)

        sd_marker = 'if [ "$setup_dev_rc" -ne 0 ]; then'
        sd_start = text.index(sd_marker)
        sd_block = text[sd_start : text.index("\nfi", sd_start) + 3]
        self.assertNotIn("kill -KILL", sd_block)
        self.assertNotIn("live_forget_pid", sd_block)
        self.assertIn('exit "$setup_dev_rc"', sd_block)

    def test_live_stop_from_retains_entry_if_still_alive_after_kill(self) -> None:
        """Pure stubbed check: live_stop_from verifies drain after KILL and retains undrained entries."""
        script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"

# Stub helpers so zero real signals are sent.
_live_entry_mode() {{
    _live_mode="group"
    _live_pid="${{live_pids[$1]}}"
    _live_pgid="${{live_pgids[$1]}}"
    return 0
}}
_live_signal_at() {{
    echo "SIG:$1:$2"
}}
sleep() {{ :; }}
wait() {{ :; }}

# Case 1: idx=1 stays alive even after KILL -> must remain tracked AND return nonzero!
_live_alive_at() {{ return 0; }}
live_pids=("1001" "2002")
live_pid_names=("keep" "stuck")
live_pgids=("1001" "2002")
rc1=0
live_stop_from 1 || rc1=$?
echo "RC1=$rc1 RETAINED=${{#live_pids[@]}}:${{live_pids[*]}}:${{live_pid_names[*]}}:${{live_pgids[*]}}"

# Case 1b: live_each_spec refuses to write footprint map if live_stop_from fails!
live_pids=("1001")
live_pid_names=("keep")
live_pgids=("1001")
live_recording="/tmp/unused-rec"
live_clear_caches() {{ :; }}
live_set_target() {{ :; }}
fake_start() {{
    live_pids+=("2002")
    live_pid_names+=("stuck")
    live_pgids+=("2002")
}}
fake_run() {{ :; }}
uv() {{ echo "MAP_WRITE_CALLED"; return 0; }}
rc_each=0
live_each_spec fake_start fake_run spec_a.spec.ts || rc_each=$?
echo "RC_EACH=$rc_each"

# Case 2: idx=1 dies on the second poll after KILL -> must be forgotten cleanly with rc=0!
kill_sent=0
_live_signal_at() {{
    echo "SIG2:$1:$2"
    if [ "$1" = "KILL" ]; then
        kill_sent=1
    fi
}}
drain_checks=0
_live_alive_at() {{
    if [ "$kill_sent" -eq 0 ]; then
        return 0
    fi
    drain_checks=$(( drain_checks + 1 ))
    [ "$drain_checks" -lt 2 ] && return 0
    return 1
}}
live_pids=("1001" "3003")
live_pid_names=("keep" "drained")
live_pgids=("1001" "3003")
rc2=0
live_stop_from 1 || rc2=$?
echo "RC2=$rc2 FORGOTTEN=${{#live_pids[@]}}:${{live_pids[*]}}:${{live_pid_names[*]}}:${{live_pgids[*]}}"
"""
        res = subprocess.run(
            ["bash", "-c", script],
            env=_base_env(),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("RC1=1 RETAINED=2:1001 2002:keep stuck:1001 2002", res.stdout)
        self.assertIn("RC_EACH=1", res.stdout)
        self.assertNotIn("MAP_WRITE_CALLED", res.stdout)
        self.assertIn("refusing to write footprint map", res.stderr)
        self.assertIn("outcome=KILL-STILL-ALIVE", res.stderr)
        self.assertIn("RC2=0 FORGOTTEN=1:1001:keep:1001", res.stdout)
        self.assertIn("outcome=KILL", res.stderr)

    def test_live_stop_from_fails_closed_on_unverified_entry_and_unverified_drain(self) -> None:
        """No-signal stubbed check: refused _live_entry_mode and post-KILL unverified drain retain + return 1."""
        script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"

sleep() {{ :; }}
wait() {{ :; }}
kill() {{
    echo "KILL_CALLED:$*"
    return 0
}}

# Case A: _live_entry_mode refuses (e.g. ps cannot read launcher PGID) -> zero signals, retained, rc=1.
_live_entry_mode() {{
    _live_mode="skip"
    _live_pid="${{live_pids[$1]:-}}"
    _live_pgid="${{live_pgids[$1]:-}}"
    return 1
}}
live_pids=("1001" "2002")
live_pid_names=("keep" "unverified")
live_pgids=("1001" "2002")
rc_a=0
live_stop_from 1 || rc_a=$?
echo "RC_A=$rc_a RETAINED_A=${{#live_pids[@]}}:${{live_pids[*]}}:${{live_pid_names[*]}}:${{live_pgids[*]}}"

# Case B: post-KILL drain becomes unverified (_live_entry_mode flips to 1 after KILL) -> retained, rc=1.
kill_sent=0
_live_signal_at() {{
    [ "$1" = "KILL" ] && kill_sent=1
    return 0
}}
_live_entry_mode() {{
    _live_pid="${{live_pids[$1]:-}}"
    _live_pgid="${{live_pgids[$1]:-}}"
    if [ "$kill_sent" -eq 0 ]; then
        _live_mode="group"
        return 0
    fi
    _live_mode="skip"
    return 1
}}
_live_pgid_alive() {{ return 0; }}
live_pids=("1001" "3003")
live_pid_names=("keep" "postkill_unverified")
live_pgids=("1001" "3003")
rc_b=0
live_stop_from 1 || rc_b=$?
echo "RC_B=$rc_b RETAINED_B=${{#live_pids[@]}}:${{live_pids[*]}}:${{live_pid_names[*]}}:${{live_pgids[*]}}"
"""
        res = subprocess.run(
            ["bash", "-c", script],
            env=_base_env(),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertNotIn("KILL_CALLED:-TERM -- -2002", res.stdout)
        self.assertNotIn("KILL_CALLED:-KILL -- -2002", res.stdout)
        self.assertIn("RC_A=1 RETAINED_A=2:1001 2002:keep unverified:1001 2002", res.stdout)
        self.assertIn("outcome=skipped", res.stderr)
        self.assertIn("unverified; refusing to signal and keeping tracked", res.stderr)
        self.assertIn("RC_B=1 RETAINED_B=2:1001 3003:keep postkill_unverified:1001 3003", res.stdout)
        self.assertIn("outcome=KILL-UNVERIFIED", res.stderr)
        self.assertIn("drain unverified after KILL; keeping tracked", res.stderr)


class TestLiveProcessGroupCleanup(unittest.TestCase):
    """Group-signal tests: run inside a throwaway PID namespace on Linux
    (`unshare -Urpf --kill-child --mount-proc python3 -m unittest ...`).
    """

    def _spawn_renamed_worker_wrapper(
        self,
        tmp: Path,
        *,
        worker_name: str = "granian asgi posthog worker-1",
        ignore_term: bool = False,
        term_delay: float = 0.0,
        term_marker: Path | None = None,
        wrapper_exits_early: bool = False,
    ) -> tuple[Path, Path, Path]:
        """Write a fake wrapper script that spawns a renamed child worker in the same PGID."""
        wrapper = tmp / "fake_wrapper.py"
        wrapper_meta = tmp / "wrapper.meta"
        worker_pid_file = tmp / "worker.pid"
        term_marker_str = str(term_marker) if term_marker else ""
        wrapper.write_text(
            f"""#!/usr/bin/env python3
import os, signal, subprocess, sys, time
from pathlib import Path

worker_code = r'''
import os, signal, sys, time
from pathlib import Path

ignore_term = {ignore_term!r}
term_delay = {term_delay!r}
marker = {term_marker_str!r}

def on_term(_sig, _frame):
    if term_delay > 0:
        time.sleep(term_delay)
    if marker:
        Path(marker).write_text("graceful\\n", encoding="utf-8")
    sys.exit(0)

if ignore_term:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
else:
    signal.signal(signal.SIGTERM, on_term)

Path({str(worker_pid_file)!r}).write_text(f"{{os.getpid()}}\\n", encoding="utf-8")
while True:
    time.sleep(0.1)
'''

proc = subprocess.Popen(
    ["bash", "-c", 'exec -a "$1" "$2" -c "$3"', "_", {worker_name!r}, sys.executable, worker_code]
)
Path({str(wrapper_meta)!r}).write_text(f"{{os.getpid()}} {{os.getpgrp()}}\\n", encoding="utf-8")

if {wrapper_exits_early!r}:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not Path({str(worker_pid_file)!r}).exists():
        time.sleep(0.05)
    sys.exit(0)

signal.signal(signal.SIGTERM, lambda _s, _f: sys.exit(0))
while True:
    time.sleep(0.1)
""",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        return wrapper, wrapper_meta, worker_pid_file

    def test_live_stop_kills_wrapper_and_term_ignoring_renamed_worker(self) -> None:
        """Test 1a: live_stop terminates wrapper and escalates to KILL for a renamed child worker."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=True
            )
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async server python3 "{wrapper}"
echo "LAST_PID=$LIVE_LAST_PID"
echo "SELF_PGID=$(_live_get_pgid "$$")"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
sleep 0.1
live_stop
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
            last_pid = int(next(l.split("=", 1)[1] for l in res.stdout.splitlines() if l.startswith("LAST_PID=")))
            self_pgid = int(next(l.split("=", 1)[1] for l in res.stdout.splitlines() if l.startswith("SELF_PGID=")))
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            drained = False
            try:
                self.assertEqual(last_pid, wpid)
                self.assertEqual(wpid, wpgid, "service must run in its own dedicated PGID (PID == PGID)")
                self.assertNotEqual(wpgid, self_pgid, "service PGID must differ from launcher PGID")
                self.assertFalse(_pid_alive(wpid), f"wrapper {wpid} survived live_stop")
                self.assertFalse(_pid_alive(worker_pid), f"renamed worker {worker_pid} survived live_stop")
                self.assertEqual(_pgid_members(wpgid), [], f"dedicated PGID {wpgid} not empty after live_stop")
                drained = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)

    def test_live_stop_waits_for_group_drain_after_wrapper_exits(self) -> None:
        """Test 1b: live_stop waits for the child worker in the group, not just the wrapper PID."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            marker = tmp / "worker.graceful"
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=False, term_delay=0.5, term_marker=marker
            )
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async server python3 "{wrapper}"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
sleep 0.1
live_stop
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            drained = False
            try:
                self.assertTrue(marker.exists(), "live_stop must wait for child worker's graceful TERM exit")
                self.assertFalse(_pid_alive(wpid))
                self.assertFalse(_pid_alive(worker_pid))
                self.assertEqual(_pgid_members(wpgid), [])
                drained = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)

    def test_live_stop_cleans_orphan_worker_when_wrapper_already_exited(self) -> None:
        """Test 1c: even if the wrapper exited before live_stop, its surviving worker group is reaped."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=True, wrapper_exits_early=True
            )
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async server python3 "{wrapper}"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
sleep 0.3
live_stop
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            drained = False
            try:
                self.assertFalse(_pid_alive(worker_pid), f"orphan renamed worker {worker_pid} survived live_stop")
                self.assertEqual(_pgid_members(wpgid), [])
                drained = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)

    def test_live_stop_from_cleans_group_and_keeps_earlier_services(self) -> None:
        """Test 1d: live_stop_from stops only groups started after mark and keeps arrays aligned."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=True
            )
            keep_pid_file = tmp / "keep.pid"
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async keeper python3 -c 'import os, time; open("{keep_pid_file}", "w").write(str(os.getpid())); time.sleep(30)'
mark=${{#live_pids[@]}}
live_start_async server python3 "{wrapper}"
while [ ! -s "{keep_pid_file}" ] || [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
sleep 0.1
live_stop_from "$mark"
echo "COUNT=${{#live_pids[@]}}:${{#live_pid_names[@]}}:${{#live_pgids[@]}}"
echo "KEEP_NAME=${{live_pid_names[0]}}"
echo "KEEP_MATCH=$([ "${{live_pids[0]}}" = "${{live_pgids[0]}}" ] && echo yes || echo no)"
live_stop
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("COUNT=1:1:1", res.stdout)
            self.assertIn("KEEP_NAME=keeper", res.stdout)
            self.assertIn("KEEP_MATCH=yes", res.stdout)
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            keep_pid = int(keep_pid_file.read_text(encoding="utf-8").strip())
            drained_w = False
            drained_k = False
            try:
                self.assertFalse(_pid_alive(worker_pid))
                self.assertEqual(_pgid_members(wpgid), [])
                drained_w = True
                self.assertFalse(_pid_alive(keep_pid))
                self.assertEqual(_pgid_members(keep_pid), [])
                drained_k = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained_w)
                _cleanup_pgid_if_ours(keep_pid, {keep_pid}, drained=drained_k)

    def test_early_failure_exit_trap_drains_orphan_grandchild_and_preserves_rc(self) -> None:
        """Test 1e (`run_e2e_tests.sh` pattern): wrapper gone, live grandchild, EXIT trap drains it and preserves rc + log."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            fail_log = logs / "collectstatic.log"
            fail_log.write_text("simulated collectstatic failure line\n", encoding="utf-8")
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=True, wrapper_exits_early=True
            )
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_install_traps
live_start_async setup_dev python3 "{wrapper}"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
# Wrapper has already exited, leaving a live renamed grandchild in setup_dev's PGID.
sleep 0.3
collectstatic_rc=42
if [ "$collectstatic_rc" -ne 0 ]; then
    echo "run_e2e_tests.sh: collectstatic failed ($collectstatic_rc)" >&2
    tail -n 60 "{fail_log}" >&2 || true
    exit "$collectstatic_rc"
fi
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 42, f"stdout={res.stdout}\nstderr={res.stderr}")
            self.assertIn("simulated collectstatic failure line", res.stderr)
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            drained = False
            try:
                self.assertFalse(_pid_alive(worker_pid), f"grandchild {worker_pid} survived EXIT trap")
                self.assertEqual(_pgid_members(wpgid), [], f"PGID {wpgid} not empty after early failure exit")
                drained = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)

    def test_sigterm_and_sigint_traps_clean_renamed_worker_groups(self) -> None:
        """Test 2: SIGTERM (including duplicate/group signal like enact cancellation) and SIGINT tear down child groups."""
        for sig, expected_rc, send_group in (
            (signal.SIGTERM, 143, False),
            (signal.SIGTERM, 143, True),
            (signal.SIGINT, 130, False),
        ):
            with self.subTest(sig=sig.name, send_group=send_group), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                logs = tmp / "logs"
                logs.mkdir()
                wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                    tmp, ignore_term=True
                )
                ready_file = tmp / "ready"
                script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_install_traps
live_start_async server python3 "{wrapper}"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
echo ready > "{ready_file}"
while :; do sleep 0.1; done
"""
                launcher = subprocess.Popen(
                    ["bash", "-c", script],
                    env=_base_env(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                wpid = 0
                wpgid = 0
                worker_pid = 0
                drained = False
                try:
                    _wait_for_file(ready_file)
                    wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
                    worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
                    self.assertTrue(_pid_alive(wpid))
                    self.assertTrue(_pid_alive(worker_pid))

                    if send_group:
                        os.killpg(launcher.pid, sig)
                        time.sleep(0.15)
                        try:
                            os.killpg(launcher.pid, sig)
                        except ProcessLookupError:
                            pass
                    else:
                        launcher.send_signal(sig)

                    stdout, stderr = launcher.communicate(timeout=15)
                    self.assertEqual(
                        launcher.returncode,
                        expected_rc,
                        f"expected rc={expected_rc}, got {launcher.returncode}; stdout={stdout}; stderr={stderr}",
                    )
                    self.assertFalse(_pid_alive(wpid), f"wrapper {wpid} survived {sig.name}")
                    self.assertFalse(_pid_alive(worker_pid), f"renamed worker {worker_pid} survived {sig.name}")
                    self.assertEqual(_pgid_members(wpgid), [], f"PGID {wpgid} not empty after {sig.name}")
                    drained = True
                finally:
                    if launcher.poll() is None:
                        _cleanup_pgid_if_ours(launcher.pid, {launcher.pid}, drained=False)
                        launcher.wait(timeout=5)
                    _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)

    def test_live_forget_pid_prevents_later_signal_and_keeps_arrays_aligned(self) -> None:
        """Test 4: live_forget_pid drops PID/name/PGID cleanly so forgotten jobs are never signalled."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            pid_a_file = tmp / "a.pid"
            pid_b_file = tmp / "b.pid"
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async svc_a python3 -c 'import os, time; open("{pid_a_file}", "w").write(str(os.getpid())); time.sleep(30)'
pid_a="$LIVE_LAST_PID"
live_start_async svc_b python3 -c 'import os, time; open("{pid_b_file}", "w").write(str(os.getpid())); time.sleep(30)'
pid_b="$LIVE_LAST_PID"
while [ ! -s "{pid_a_file}" ] || [ ! -s "{pid_b_file}" ]; do sleep 0.05; done
sleep 0.1

live_forget_pid "$pid_a"
echo "LEN=${{#live_pids[@]}}:${{#live_pid_names[@]}}:${{#live_pgids[@]}}"
echo "REMAIN=${{live_pid_names[0]}}:${{live_pids[0]}}:${{live_pgids[0]}}"
live_stop

# svc_a was forgotten, so its live process must NOT have been signalled by live_stop.
kill -0 "$pid_a" 2>/dev/null || {{ echo "FAIL: forgotten pid_a was killed!" >&2; exit 1; }}
echo "A_SURVIVED=yes"
kill -KILL "$pid_a" 2>/dev/null || true
wait "$pid_a" 2>/dev/null || true

# Legacy unset live_pgids stays unset after live_forget_pid.
live_pids=("111" "222")
live_pid_names=("n1" "n2")
live_pgids=()
live_forget_pid "111"
echo "LEGACY=${{#live_pids[@]}}:${{#live_pid_names[@]}}:${{#live_pgids[@]}}"
"""
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
            self.assertIn("LEN=1:1:1", res.stdout)
            self.assertIn("A_SURVIVED=yes", res.stdout)
            self.assertIn("LEGACY=1:1:0", res.stdout)
            pid_b = int(pid_b_file.read_text(encoding="utf-8").strip())
            pid_a = int(pid_a_file.read_text(encoding="utf-8").strip())
            drained_a = False
            drained_b = False
            try:
                self.assertFalse(_pid_alive(pid_a))
                drained_a = True
                self.assertFalse(_pid_alive(pid_b), "tracked svc_b must be stopped by live_stop")
                self.assertEqual(_pgid_members(pid_b), [])
                drained_b = True
            finally:
                _cleanup_pgid_if_ours(pid_a, {pid_a}, drained=drained_a)
                _cleanup_pgid_if_ours(pid_b, {pid_b}, drained=drained_b)

    def test_fast_kill_ci_mode_kills_entire_process_group(self) -> None:
        """Test 5: ephemeral green non-recording CI fast-kill kills the dedicated PGID without waiting."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            logs = tmp / "logs"
            logs.mkdir()
            wrapper, wrapper_meta, worker_pid_file = self._spawn_renamed_worker_wrapper(
                tmp, ignore_term=True
            )
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_logs="{logs}"
live_recording=""
live_start_async server python3 "{wrapper}"
while [ ! -s "{worker_pid_file}" ]; do sleep 0.05; done
sleep 0.1
trap live_stop EXIT
exit 0
"""
            t0 = time.monotonic()
            res = subprocess.run(
                ["bash", "-c", script],
                env=_base_env(
                    {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
                ),
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=15,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(res.returncode, 0, res.stderr)
            wpid, wpgid = map(int, wrapper_meta.read_text(encoding="utf-8").split())
            worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
            drained = False
            try:
                self.assertLess(elapsed, 2.0, f"fast-kill should not wait full 3s drain: {elapsed:.2f}s")
                self.assertFalse(_pid_alive(wpid))
                self.assertFalse(_pid_alive(worker_pid))
                self.assertEqual(_pgid_members(wpgid), [])
                drained = True
            finally:
                _cleanup_pgid_if_ours(wpgid, {wpid, worker_pid}, drained=drained)


if __name__ == "__main__":
    unittest.main()

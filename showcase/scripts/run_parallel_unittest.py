#!/usr/bin/env python3
"""Run PostHog overlay unittest targets directly via the active Python interpreter.

- Single target (e.g., eBPF per-target reach recording): runs `unittest` in-process
  with zero subprocess or `uv run` overhead so eBPF attribution stays exact.
- Multiple targets (bulk PR/local runs): runs test files in parallel across worker
  processes (bounded by CPU count) and reports failures deterministically.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import subprocess
import sys
import unittest

_RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
_SKIPPED_RE = re.compile(r"^OK\s*\([^)]*skipped=(\d+)", re.MULTILINE)
_OK_RE = re.compile(r"^OK(?:\s|\(|$)", re.MULTILINE)


def _expand_targets(raw: list[str]) -> list[str]:
    if not raw or raw[0] == "discover":
        root = os.path.join("showcase", "scripts", "tests")
        if os.path.isdir(root):
            return sorted(
                os.path.join(root, name)
                for name in os.listdir(root)
                if name.startswith("test_") and name.endswith(".py")
            )
    return raw


def _verdict_from_unittest_output(rc: int, stderr: str) -> str | None:
    """Return 'PASSED', 'SKIPPED', 'FAILED', or None (zero tests / unconfirmed)."""
    if rc != 0:
        return "FAILED"
    ran_m = _RAN_RE.search(stderr)
    if not ran_m or not _OK_RE.search(stderr):
        return None
    ran = int(ran_m.group(1))
    if ran <= 0:
        return None
    skip_m = _SKIPPED_RE.search(stderr)
    skipped = int(skip_m.group(1)) if skip_m else 0
    if skipped >= ran:
        return "SKIPPED"
    return "PASSED"


def _run_one(target: str) -> tuple[str, int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", target],
        capture_output=True,
        text=True,
    )
    return target, proc.returncode, proc.stdout, proc.stderr


def _run_single_in_process(target: str) -> int:
    """Run a single unittest target in-process (exact eBPF attribution) and emit its verdict."""
    if "" not in sys.path:
        sys.path.insert(0, "")
    program = unittest.main(
        module=None,
        argv=["unittest", target],
        exit=False,
    )
    result = program.result
    if not result.wasSuccessful():
        sys.stdout.write(f"FAILED {target}::unittest\n")
        return 1
    ran = result.testsRun
    skipped = len(result.skipped)
    if ran > 0:
        if skipped >= ran:
            sys.stdout.write(f"SKIPPED {target}::unittest\n")
        else:
            sys.stdout.write(f"PASSED {target}::unittest\n")
    return 0


def _effective_cpus() -> int:
    """Return the effective CPU budget, respecting Linux cgroup v2 cpu.max."""
    host = os.cpu_count() or 2
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="utf-8") as fh:
            parts = fh.read().strip().split()
        if len(parts) == 2 and parts[0] != "max":
            quota, period = int(parts[0]), int(parts[1])
            if quota > 0 and period > 0:
                return max(1, min(host, quota // period or 1))
    except OSError:
        pass
    return max(1, host)


def main(argv: list[str]) -> int:
    targets = _expand_targets(argv)
    if len(targets) == 1:
        # In-process single-target execution for fast, exact eBPF recording.
        return _run_single_in_process(targets[0])
    if not targets:
        return 0

    workers = max(1, min(len(targets), _effective_cpus()))
    failed: list[tuple[str, int, str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for target, rc, stdout, stderr in pool.map(_run_one, targets):
            verdict = _verdict_from_unittest_output(rc, stderr)
            if rc != 0:
                failed.append((target, rc, stdout, stderr))
                sys.stdout.write(f"FAILED {target}::unittest\n")
            elif verdict in ("PASSED", "SKIPPED"):
                sys.stdout.write(f"{verdict} {target}::unittest\n")
    sys.stdout.flush()
    if failed:
        for target, rc, stdout, stderr in failed:
            sys.stderr.write(f"\n=== FAILED ({rc}): {target} ===\n")
            if stdout:
                sys.stderr.write(stdout)
            if stderr:
                sys.stderr.write(stderr)
        sys.stderr.write(
            f"\nhelper_tests: {len(targets) - len(failed)}/{len(targets)} passed, {len(failed)} failed\n"
        )
        return 1
    sys.stderr.write(f"helper_tests: {len(targets)}/{len(targets)} passed ({workers} workers)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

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
import subprocess
import sys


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


def _run_one(target: str) -> tuple[str, int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", target],
        capture_output=True,
        text=True,
    )
    return target, proc.returncode, proc.stdout, proc.stderr


def main(argv: list[str]) -> int:
    targets = _expand_targets(argv)
    if len(targets) <= 1:
        # In-process single-target execution for fast, exact eBPF recording.
        cmd = [sys.executable, "-m", "unittest", *targets]
        os.execv(sys.executable, cmd)

    workers = max(1, min(len(targets), os.cpu_count() or 2))
    failed: list[tuple[str, int, str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for target, rc, stdout, stderr in pool.map(_run_one, targets):
            if rc != 0:
                failed.append((target, rc, stdout, stderr))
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

#!/usr/bin/env python3
"""Run the tests of the repository's own Python tools, one pytest process per tool.

Upstream's ci-python.yml and ci-hoglang.yml give each tool its own step, and together they
collide: two have a `test_gateway.py`, and hogli's settings put its scripts on the path. No
step retries. The plan lives here and not in `product_pytest.py`, whose edits rerun every
Django suite; execution, recording and reports are `run_sharded_pytest.py`'s. It isn't in
`showcase/scripts` because hundreds of product tests list that folder.

    tool_pytest.py [--default-targets '<glob> ...'] @<targets file> | <target>...

A run of the whole suite gets no targets file (a bare `@`): it runs what the globs match.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import run_sharded_pytest as shared  # noqa: E402

# Settings pytest finds by itself when run on that tool alone; the root stays the repository,
# so a test keeps the path the recorder and the exclusions know.
# `--flag=value`, or the failure report takes the values for test files.
HOGLI_FLAGS = ["--config-file=tools/hogli/pyproject.toml", "--rootdir=."]
OWNERS_FLAGS = ["--config-file=packages/owners-yaml/pyproject.toml", "--rootdir=."]

TOOLS: list[tuple[str, str, list[str]]] = [
    ("tools/hogli/", "tool_hogli", HOGLI_FLAGS),
    ("tools/hogli-commands/", "tool_hogli_commands", []),
    ("tools/query-performance-ai/", "tool_query_performance_ai", []),
    ("packages/owners-yaml/", "tool_owners_yaml", OWNERS_FLAGS),
    ("products/stamphog/packages/pr-approval-agent/", "tool_pr_approval_agent", []),
    ("common/hogvm/", "tool_hogvm", []),
    ("bin/test/", "tool_bin", []),
]


def plan(targets: Sequence[str]) -> list[shared.PlannedRun]:
    """One run per tool, in `TOOLS` order. A target of no tool is an error, not a silent skip."""
    unknown = [t for t in targets if not any(t.startswith(prefix) for prefix, _, _ in TOOLS)]
    if unknown:
        raise ValueError(f"no developer tool owns {', '.join(unknown)}")
    runs = []
    for prefix, group, flags in TOOLS:
        own = sorted(t for t in targets if t.startswith(prefix))
        if own:
            runs.append(shared.PlannedRun(group=group, directory=".", args=("-v", *flags, *own)))
    return runs


def with_default(argv: Sequence[str], root: Path, env: Mapping[str, str]) -> list[str]:
    """`argv` without `--default-targets`, whose matches replace a bare `@` that no
    `ENACT_TARGETS_FILE` stands for: a shard given a list never runs the whole suite."""
    if not argv or argv[0] != "--default-targets":
        return list(argv)
    globs, rest = argv[1].split(), list(argv[2:])
    if rest not in ([], [""], ["@"]) or env.get("ENACT_TARGETS_FILE"):
        return rest
    found: set[str] = set()
    for glob in globs:
        matches = {p.relative_to(root).as_posix() for p in root.glob(glob)}
        if not matches:
            raise ValueError(f"no test matches {glob}")
        found |= matches
    return sorted(found)


def system_cp_dir(root: Path) -> Path:
    """A folder holding only macOS's own `cp`: hogli's tests clone files with `cp -c`, which
    the GNU `cp` of our environment lacks."""
    folder = root / ".enact" / "state" / "macos-bin"
    folder.mkdir(parents=True, exist_ok=True)
    link = folder / "cp"
    if not link.is_symlink():
        link.symlink_to("/bin/cp")
    return folder


def plugins(env: dict[str, str]) -> list[str]:
    """The shared plugins, with the tools' own exclusion list."""
    return ["tool_exclusions" if p == "pytest_attested_exclusions" else p for p in shared.build_plugins(env)]


def main(argv: Sequence[str] | None = None) -> int:
    root = Path.cwd()
    env = dict(os.environ)
    env.pop("LD_PRELOAD", None)
    env["PATH"] = f"{root / 'bin'}:{env.get('PATH', '')}"
    if sys.platform == "darwin":
        env["PATH"] = f"{system_cp_dir(root)}:{env['PATH']}"
    env["PYTHONPATH"] = f"{shared.build_pythonpath(root, env)}:{root / 'showcase' / 'tools'}"
    env["POSTHOG_REPO_ROOT"] = str(root)
    env.setdefault("ENACT_REPLAY_RESULTS", str(root / ".enact" / "state" / "pytest"))
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    tzdir = shared.resolve_tzdir(root, env)
    if tzdir:
        env["TZDIR"] = tzdir
    try:
        args = with_default(sys.argv[1:] if argv is None else argv, root, env)
        targets = shared.resolve_targets(args, env, env.get("ENACT_SHARD_INDEX") or "1")
        runs = plan(targets)
    except (shared.TargetResolutionError, ValueError) as exc:
        print(f"✗ tool_pytest.py: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    shared.clamp_stack_rlimit()
    return shared.execute_planned_runs(
        runs,
        root=root,
        base_env=env,
        plugins=plugins(env),
        left_out=[],
        reuse_db_arg=[],
        services_active=False,
        tz_ld_preload=shared.maybe_build_tz_shim(root, env, shared.detect_os_name(env)),
        product_endpoint="",
        xdist_workers=0,
    )


if __name__ == "__main__":
    raise SystemExit(main())

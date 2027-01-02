"""Machine-dependent pytest timings; deliberately separate from replay snapshots.

Each pytest process writes, into $ENACT_REPLAY_RESULTS (.enact/state/pytest):
  timings-shard-<n>[-<group>][-<run_id>].json  its phases and each test's, for reading
                                                (scoped by ENACT_TIMINGS_RUN_ID when set)
  durations-shard-<n>[-<group>].json  what each test cost the shard, for enact's shard
                                      balancing (analysis.durations): setup, call and
                                      teardown, plus an even share of the process's start-up
                                      and collection, so a product run's ~15s of its own is
                                      counted where its tests go. The host's load per CPU
                                      while it ran is the entries' `contention`.
<group> is the product run_sharded_pytest.sh runs (ENACT_PYTEST_GROUP), one process each.

A durations file is the history of every test its shard and group ever ran: a run updates
the tests it ran and keeps the others (a selected run runs a few), under a lock, and
replaces the file whole, so a plan reading it meanwhile reads the old rows or the new ones.
Rewriting it with the run's tests alone left the next plan without the rest's seconds, and
a plan reading it mid-write lost the file: forecasts flipped between runs.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path
import tempfile
import time

_loaded = time.perf_counter()
_started_ns = int(os.environ.get("ENACT_PYTEST_STARTED_NS", time.time_ns()))
_report = {"schema": 1, "shard": int(os.environ.get("ENACT_SHARD_INDEX", "1")), "tests": {}}
_group = os.environ.get("ENACT_PYTEST_GROUP", "")


def _load_per_cpu() -> float | None:
    try:
        return os.getloadavg()[0] / (os.cpu_count() or 1)
    except OSError:
        return None


_load_start = _load_per_cpu()


def pytest_sessionstart(session):
    global _group, _started_ns, _load_start
    _started_ns = int(os.environ.get("ENACT_PYTEST_STARTED_NS", time.time_ns()))
    _group = os.environ.get("ENACT_PYTEST_GROUP", "")
    _load_start = _load_per_cpu()
    _report.clear()
    _report.update(
        {
            "schema": 1,
            "shard": int(os.environ.get("ENACT_SHARD_INDEX", "1")),
            "pid": os.getpid(),
            "tests": {},
            "startup_seconds": (time.time_ns() - _started_ns) / 1e9,
            "collection_started": time.perf_counter(),
        }
    )
    run_id = os.environ.get("ENACT_TIMINGS_RUN_ID", "")
    if run_id:
        _report["run_id"] = run_id


def pytest_collection_finish(session):
    _report["collection_seconds"] = time.perf_counter() - _report.pop("collection_started", _loaded)
    _report["collected"] = len(session.items)


_MAX_FAILURE_EXCERPT_CHARS = 512
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _extract_failure_excerpt(report) -> str:
    text = getattr(report, "longreprtext", None)
    if not isinstance(text, str) or not text.strip():
        raw = getattr(report, "longrepr", None)
        text = str(raw) if raw is not None else ""
    text = _ANSI_ESCAPE_RE.sub("", text).replace("\x00", "").strip()
    if not text:
        return ""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    e_lines = [line for line in lines if line.lstrip().startswith("E ")]
    chosen = e_lines if e_lines else lines[-6:]
    snippet = "\n".join(chosen)
    if len(snippet) > _MAX_FAILURE_EXCERPT_CHARS:
        snippet = snippet[: _MAX_FAILURE_EXCERPT_CHARS - 3].rstrip() + "..."
    return snippet


def pytest_runtest_logreport(report):
    test = _report["tests"].setdefault(report.nodeid, {})
    prev = test.get(report.when)
    prev_is_dict = isinstance(prev, dict)
    prev_outcome = prev.get("outcome") if prev_is_dict else None
    prev_seconds = float(prev.get("seconds", 0.0)) if prev_is_dict else 0.0
    prev_attempts = int(prev.get("attempts", 1)) if prev_is_dict else 0
    prev_had_rerun = bool(prev.get("had_rerun")) if prev_is_dict else False
    prev_had_non_passing = bool(prev.get("had_non_passing")) if prev_is_dict else False
    prev_had_wasxfail = bool(prev.get("had_wasxfail")) if prev_is_dict else False

    outcome = report.outcome
    wasxfail = getattr(report, "wasxfail", None) is not None
    had_rerun = prev_had_rerun or outcome == "rerun" or prev_outcome == "rerun"
    had_non_passing = (
        prev_had_non_passing
        or outcome != "passed"
        or (prev_outcome is not None and prev_outcome != "passed")
    )
    had_wasxfail = prev_had_wasxfail or wasxfail
    attempts = prev_attempts + 1

    # Retain sticky non-passing outcome so a passing retry never erases an
    # earlier rerun/failed/skipped phase outcome.
    if had_rerun:
        sticky_outcome = "rerun"
    elif prev_outcome is not None and prev_outcome != "passed":
        sticky_outcome = prev_outcome
    else:
        sticky_outcome = outcome

    entry = {
        "seconds": prev_seconds + report.duration,
        "outcome": sticky_outcome,
    }
    if attempts > 1:
        entry["attempts"] = attempts
    if had_rerun:
        entry["had_rerun"] = True
    if had_non_passing:
        entry["had_non_passing"] = True
    if had_wasxfail:
        entry["had_wasxfail"] = True
    if outcome != sticky_outcome:
        entry["final_outcome"] = outcome
    if outcome == "failed":
        excerpt = _extract_failure_excerpt(report)
        if excerpt:
            entry["error"] = excerpt
    test[report.when] = entry


def durations(report: dict, contention: float | None) -> dict:
    """Each test's cost to its shard: its phases plus its share of the process's own time."""
    tests = report["tests"]
    if not tests:
        return {}
    overhead = report.get("startup_seconds", 0.0) + report.get("collection_seconds", 0.0)
    share = overhead / len(tests)
    out = {}
    for node, phases in sorted(tests.items()):
        entry = {"seconds": round(sum(p["seconds"] for p in phases.values()) + share, 6)}
        if contention is not None:
            entry["contention"] = round(contention, 3)
        out[node] = entry
    return out


def _timings_filename(shard: int | str, group: str = "", run_id: str = "") -> str:
    """Return the timings JSON filename, scoped by `run_id` when present to avoid concurrent clobbering."""
    name = f"shard-{shard}" + (f"-{group}" if group else "")
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]+", "_", run_id).strip("_-") if run_id else ""
    if safe_run_id:
        return f"timings-{name}-{safe_run_id}.json"
    return f"timings-{name}.json"


def _atomic_write_json(path: Path, payload: dict) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(json.dumps(payload, sort_keys=True) + "\n")
    os.replace(temp, path)


def pytest_sessionfinish(session, exitstatus):
    if hasattr(getattr(session, "config", None), "workerinput"):
        return
    _report.pop("collection_started", None)
    _report["pid"] = os.getpid()
    run_id = os.environ.get("ENACT_TIMINGS_RUN_ID", "")
    if run_id:
        _report["run_id"] = run_id
    _report["total_seconds"] = (time.time_ns() - _started_ns) / 1e9
    _report["exit_code"] = int(exitstatus)
    destination = Path(os.environ.get("ENACT_REPLAY_RESULTS", ".enact/state/pytest"))
    destination.mkdir(parents=True, exist_ok=True)
    name = f"shard-{_report['shard']}" + (f"-{_group}" if _group else "")
    _atomic_write_json(destination / _timings_filename(_report["shard"], _group, run_id), _report)
    loads = [x for x in (_load_start, _load_per_cpu()) if x is not None]
    contention = sum(loads) / len(loads) if loads else None
    rows = durations(_report, contention)
    if rows:
        record(destination / f"durations-{name}.json", rows)


def record(path: Path, rows: dict) -> None:
    """Lays `rows` over the durations `path` holds, under a lock, and replaces it whole."""
    with open(path.parent / f".{path.stem}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            merged = json.loads(path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            merged = {}
        if not isinstance(merged, dict):
            merged = {}
        merged.update(rows)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps(merged, sort_keys=True) + "\n")
        os.replace(temp, path)

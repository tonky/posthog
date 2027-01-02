"""Dedicated pytest witness plugin for `.enact/session_replay/run_session_replay_pytest.py`.

Loaded ONLY by the scoped `py_session_replay` wrapper (never placed under
`showcase/pytest_plugins/` so no other Python suite's recordings age).

Writes `$ENACT_SR_WITNESS_DIR/witness-<worker>.json` atomically at session finish
recording `collected`, `selected`, `deselected_split_class_0`, `deselected_attested`,
`deselected_unexplained`, `finished_clean`, `failed`, `testsfailed`, `exit_code`, and
`collection_identity` (computed iff attested exclusions were used, matching
`collection_identity.py` / `pytest_footprint.py` `schema: 2`).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

try:
    import pytest
except ImportError:  # pragma: no cover - pure unit tests without pytest installed
    pytest = None  # type: ignore[assignment]

WITNESS_DIR_ENV = "ENACT_SR_WITNESS_DIR"
TARGET_FILE_ENV = "ENACT_SR_TARGET_FILE"
CLASS_0_ENV = "ENACT_SR_CLASS_0"

DEFAULT_TARGET_FILE = (
    "products/session_replay/backend/queries/test/listing_recordings/"
    "test_session_recording_list_from_query.py"
)
DEFAULT_CLASS_0 = f"{DEFAULT_TARGET_FILE}::TestSessionRecordingsListFromQuery_0"


def _tryfirst(fn):
    return pytest.hookimpl(tryfirst=True)(fn) if pytest is not None else fn


def _digest_json(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


_HEX_CHARS = frozenset("0123456789abcdef")


def _is_ci() -> bool:
    """Mirror `posthog.cloud_utils.is_ci()` exactly (`GITHUB_ACTIONS is not None`)."""
    return os.environ.get("GITHUB_ACTIONS") is not None


def _is_valid_sha256_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 71
        and value.startswith("sha256:")
        and all(ch in _HEX_CHARS for ch in value[7:])
    )


def _state(config) -> dict:
    st = getattr(config, "_enact_sr_witness", None)
    if st is None:
        tf = os.environ.get(TARGET_FILE_ENV, "").strip() or DEFAULT_TARGET_FILE
        c0 = os.environ.get(CLASS_0_ENV, "").strip() or DEFAULT_CLASS_0
        st = {
            "target_file": tf,
            "class_0": c0,
            "deselect_prefix": f"{c0}::",
            "collected": set(),
            "selected": set(),
            "deselected_split_class_0": set(),
            "deselected_attested": {},
            "deselected_unexplained": set(),
            "call_passed": set(),
            "skipped": set(),
            "teardown_done": set(),
            "failed": set(),
        }
        config._enact_sr_witness = st
    return st


def _is_target(nodeid: str, target_file: str) -> bool:
    return nodeid.startswith(f"{target_file}::")


def pytest_configure(config) -> None:
    _state(config)


@_tryfirst
def pytest_collection_modifyitems(session, config, items) -> None:
    del session
    st = _state(config)
    tf = st["target_file"]
    for item in items:
        if _is_target(item.nodeid, tf):
            st["collected"].add(item.nodeid)


def pytest_deselected(items) -> None:
    if not items:
        return
    config = items[0].config
    st = _state(config)
    tf = st["target_file"]
    dprefix = st["deselect_prefix"]
    deselect_opts = tuple(config.getoption("deselect") or ())
    split_deselect_active = any(p == dprefix for p in deselect_opts)
    attested = getattr(config, "_enact_attested_deselections", None)
    if not isinstance(attested, dict):
        attested = {}

    for item in items:
        nid = item.nodeid
        if not _is_target(nid, tf):
            continue
        st["collected"].add(nid)
        if split_deselect_active and nid.startswith(dprefix):
            st["deselected_split_class_0"].add(nid)
        elif nid in attested:
            val = attested[nid]
            if isinstance(val, (tuple, list)) and len(val) == 2:
                st["deselected_attested"][nid] = [str(val[0]), str(val[1])]
            else:
                st["deselected_unexplained"].add(nid)
        else:
            st["deselected_unexplained"].add(nid)


def pytest_collection_finish(session) -> None:
    config = session.config
    st = _state(config)
    tf = st["target_file"]
    st["selected"].update(item.nodeid for item in session.items if _is_target(item.nodeid, tf))


def pytest_runtest_logreport(report) -> None:
    config = getattr(report, "config", None)
    # pytest's logreport hook only receives `report`; find config from session store fallback.
    if config is None:
        global _LAST_CONFIG
        config = _LAST_CONFIG
    if config is None:
        return
    st = _state(config)
    nid = report.nodeid
    if not _is_target(nid, st["target_file"]):
        return
    if report.outcome in ("failed", "error"):
        st["failed"].add(nid)
    if report.when == "call" and report.outcome == "passed":
        st["call_passed"].add(nid)
    if report.outcome == "skipped":
        st["skipped"].add(nid)
    if report.when == "teardown":
        st["teardown_done"].add(nid)


_LAST_CONFIG = None


def pytest_sessionstart(session) -> None:
    global _LAST_CONFIG
    _LAST_CONFIG = session.config
    _state(session.config)


def _compute_collection_identity(config, attested_map: dict[str, list[str]]) -> str | None:
    """Compute the per-target `schema: 2` collection identity digest matching
    `collection_identity.py` and `pytest_footprint.py`."""
    if not attested_map:
        return None
    inputs_digest = getattr(config, "_enact_collection_inputs_digest", None)
    if not _is_valid_sha256_digest(inputs_digest):
        return None
    policies: dict[str, str] = {}
    for entry in attested_map.values():
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            return None
        pid, pdig = entry
        if not isinstance(pid, str) or not pid or not isinstance(pdig, str) or not pdig:
            return None
        policies[pid] = pdig
    option = getattr(config, "option", None)
    markexpr = (getattr(option, "markexpr", None) or "").strip()
    if markexpr and not getattr(option, "keyword", None) and not getattr(option, "deselect", None):
        policies[f"markexpr:{markexpr}"] = _digest_json(
            {"kind": "markexpr", "markexpr": markexpr, "ci": _is_ci()}
        )
    raw_mode_indep = getattr(config, "_enact_mode_independent_policies", None)
    mode_independent = (
        {p for p in raw_mode_indep if isinstance(p, str) and p}
        if isinstance(raw_mode_indep, (set, frozenset))
        else set()
    )
    payload: dict[str, object] = {
        "schema": 2,
        "markexpr": markexpr,
        "collection_inputs": inputs_digest,
        "policies": sorted([pid, pdig] for pid, pdig in policies.items()),
    }
    if not all(pid in mode_independent for pid in policies):
        payload["ci"] = _is_ci()
    return _digest_json(payload)


def pytest_sessionfinish(session, exitstatus) -> None:
    out_dir_raw = os.environ.get(WITNESS_DIR_ENV, "").strip()
    if not out_dir_raw:
        return
    config = session.config
    st = _state(config)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip() or "solo"
    finished_clean = sorted(
        nid
        for nid in st["teardown_done"]
        if nid not in st["failed"] and (nid in st["call_passed"] or nid in st["skipped"])
    )
    payload = {
        "schema": 1,
        "worker": worker,
        "target_file": st["target_file"],
        "class_0": st["class_0"],
        "exit_code": int(exitstatus),
        "testsfailed": int(getattr(session, "testsfailed", 0)),
        "collected": sorted(st["collected"]),
        "selected": sorted(st["selected"]),
        "deselected_split_class_0": sorted(st["deselected_split_class_0"]),
        "deselected_attested": dict(sorted(st["deselected_attested"].items())),
        "deselected_unexplained": sorted(st["deselected_unexplained"]),
        "finished_clean": finished_clean,
        "failed": sorted(st["failed"]),
        "collection_identity": _compute_collection_identity(config, st["deselected_attested"]),
    }
    out_dir = Path(out_dir_raw)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"witness-{worker}.json"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(out_dir))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, sort_keys=True) + "\n")
    os.replace(tmp_name, dest)

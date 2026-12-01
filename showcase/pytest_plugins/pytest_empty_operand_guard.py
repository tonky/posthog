"""pytest plugin: fail closed when any planned `file::Class` or `file::case` operand
collects 0 test items.

When a shard mixes an empty `file::Class` operand (e.g. a class decorated with
`@parameterized_class` whose bare class name loses its `test_*` methods, or a renamed
class) with passing siblings, pytest runs the siblings and exits 0 — silently dropping
the empty operand's coverage.

This plugin records every item nodeid collected before `-m`/`-k`/`--deselect` filtering
(and any item passed to `pytest_deselected`), then verifies in `pytest_collection_finish`
that every `::`-qualified operand in `config.args` matched at least one collected item.
File-level operands (no `::`) and classes whose items were legitimately deselected by
`-m`/`-k`/`--deselect` pass without false positives; collection errors (`testsfailed > 0`)
are left to pytest so real import/syntax tracebacks are never masked.

Repository-neutral: reads only `config.args`, `config.rootpath`,
`config.invocation_params.dir`, and collected item nodeids.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from pathlib import Path

try:
    import pytest
except ImportError:  # pragma: no cover - pure unit tests without pytest installed
    pytest = None  # type: ignore[assignment]


def _tryfirst(fn):
    return pytest.hookimpl(tryfirst=True)(fn) if pytest is not None else fn


def normalize_operand(
    operand: str,
    *,
    rootpath: Path | str,
    invocation_dir: Path | str,
) -> str | None:
    """Normalize a `file::Class` or `file::case` CLI operand to a rootpath-relative POSIX
    prefix matching pytest `item.nodeid`. Returns `None` for file/dir operands without `::`.
    """
    if "::" not in operand:
        return None
    raw_path, selector = operand.split("::", 1)
    if not raw_path or not selector:
        return None

    norm_root = os.path.normpath(str(rootpath))
    if os.path.isabs(raw_path):
        full = os.path.normpath(raw_path)
    else:
        full = os.path.normpath(os.path.join(str(invocation_dir), raw_path))

    rel = os.path.relpath(full, norm_root).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        rel = raw_path.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
    return f"{rel}::{selector}"


def nodeid_matches_operand(nodeid: str, normalized_operand: str) -> bool:
    """Return True if `nodeid` belongs to `normalized_operand` on a pytest boundary.

    Uses exact match, `::` child boundary, or `[` parametrize boundary so `TestFoo`
    never falsely matches generated variants like `TestFoo_0` or `TestFooBar`.
    """
    return (
        nodeid == normalized_operand
        or nodeid.startswith(f"{normalized_operand}::")
        or nodeid.startswith(f"{normalized_operand}[")
    )


def find_empty_operands(
    args: Sequence[str],
    collected_nodeids: Iterable[str],
    *,
    rootpath: Path | str,
    invocation_dir: Path | str,
) -> list[str]:
    """Return normalized `::` operands from `args` that matched 0 items in `collected_nodeids`."""
    nodeids = tuple(collected_nodeids)
    empty: list[str] = []
    seen_operands: set[str] = set()
    for arg in args:
        normalized = normalize_operand(
            arg,
            rootpath=rootpath,
            invocation_dir=invocation_dir,
        )
        if normalized is None or normalized in seen_operands:
            continue
        seen_operands.add(normalized)
        if not any(nodeid_matches_operand(nid, normalized) for nid in nodeids):
            empty.append(normalized)
    return empty


def is_xdist_controller(config) -> bool:
    """Return True on a pytest-xdist controller process, where collection happens on
    workers and the controller's own `session.items` is empty.
    """
    if hasattr(config, "workerinput"):
        return False
    pm = getattr(config, "pluginmanager", None)
    if pm is not None and pm.hasplugin("dsession"):
        return True
    option = getattr(config, "option", None)
    return bool(getattr(option, "numprocesses", None))


def pytest_configure(config) -> None:
    config._enact_empty_operand_seen = set()


@_tryfirst
def pytest_collection_modifyitems(session, config, items) -> None:
    seen = getattr(config, "_enact_empty_operand_seen", None)
    if seen is not None:
        seen.update(item.nodeid for item in items)


def pytest_deselected(items) -> None:
    if not items:
        return
    seen = getattr(items[0].config, "_enact_empty_operand_seen", None)
    if seen is not None:
        seen.update(item.nodeid for item in items)


def pytest_collection_finish(session) -> None:
    if getattr(session, "testsfailed", 0) > 0:
        return
    config = session.config
    if is_xdist_controller(config):
        return
    seen = set(getattr(config, "_enact_empty_operand_seen", ()))
    seen.update(item.nodeid for item in session.items)
    empty = find_empty_operands(
        args=config.args,
        collected_nodeids=seen,
        rootpath=config.rootpath,
        invocation_dir=config.invocation_params.dir,
    )
    if empty:
        listed = ", ".join(empty)
        raise pytest.UsageError(
            f"pytest_empty_operand_guard [planning defect]: {len(empty)} planned operand(s) "
            f"collected 0 tests (e.g. @parameterized_class or renamed class); "
            f"fall back to whole-file selection: {listed}"
        )

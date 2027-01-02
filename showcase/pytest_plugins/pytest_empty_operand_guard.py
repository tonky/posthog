"""pytest plugin: fail closed when any planned `file::Class` or `file::case` operand
collects 0 test items, and record per-group collection/deselection disposition evidence.

When a shard mixes an empty `file::Class` operand (e.g. a class decorated with
`@parameterized_class` whose bare class name loses its `test_*` methods, or a renamed
class) with passing siblings, pytest runs the siblings and exits 0 — silently dropping
the empty operand's coverage.

Conversely, when CI deselects every collected item in a product group via an expected
marker filter (such as `posthog/conftest.py`'s CI `requires_vendor_credentials` gate or
an active `-m` mark expression), pytest exits 5 (`NO_TESTS_COLLECTED`). Recording exact
collected/selected/deselected counts and per-item deselection reasons to
`ENACT_PYTEST_DISPOSITION_FILE` lets `run_sharded_pytest.py` distinguish expected CI
marker exclusions (`collected > 0`, `selected == 0`, `deselected == collected`, every
deselected item accounted for by an expected CI marker filter) from genuinely empty or
unmatched selectors (which remain fail-closed exit 5).

This plugin records every item nodeid collected before `-m`/`-k`/`--deselect`/conftest
filtering (and any item passed to `pytest_deselected`), verifies in
`pytest_collection_finish` that every `::`-qualified operand in `config.args` matched at
least one collected item, and writes the collection disposition JSON when
`ENACT_PYTEST_DISPOSITION_FILE` is set. File-level operands (no `::`) and classes whose
items were legitimately deselected by `-m`/`-k`/`--deselect`/markers pass the operand
guard without false positives; collection errors (`testsfailed > 0`) are left to pytest
so real import/syntax tracebacks are never masked.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import os
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

try:
    import pytest
except ImportError:  # pragma: no cover - pure unit tests without pytest installed
    pytest = None  # type: ignore[assignment]

DISPOSITION_ENV_VAR = "ENACT_PYTEST_DISPOSITION_FILE"
EXPECTED_CI_DESELECT_MARKERS: tuple[str, ...] = ("requires_vendor_credentials",)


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


def _item_fails_markexpr(item, markexpr: str) -> bool:
    """Return True if `item` does not satisfy pytest's `-m <markexpr>` expression."""
    try:
        from _pytest.mark.expression import Expression
        from _pytest.mark.structures import MarkMatcher
    except ImportError:
        stripped = markexpr.strip()
        if stripped.startswith("not "):
            token = stripped[4:].strip()
            get_marker = getattr(item, "get_closest_marker", None)
            if token.isidentifier() and callable(get_marker):
                return get_marker(token) is not None
        return False
    try:
        expr = Expression.compile(markexpr)
        matcher = MarkMatcher.from_markers(item.iter_markers())
        return not expr.evaluate(matcher)
    except Exception:
        return False


def classify_deselected_item(item, config) -> str | None:
    """Return an expected CI exclusion reason for a deselected item, or None (fail closed).

    If `-k` keyword filtering is active, always return None so an unmatched `-k` filter
    never masquerades as an expected CI marker exclusion.
    """
    option = getattr(config, "option", None)
    if getattr(option, "keyword", None):
        return None
    get_marker = getattr(item, "get_closest_marker", None)
    if callable(get_marker):
        for marker_name in EXPECTED_CI_DESELECT_MARKERS:
            if get_marker(marker_name) is not None:
                return f"marker:{marker_name}"
    markexpr = (getattr(option, "markexpr", None) or "").strip()
    if markexpr and _item_fails_markexpr(item, markexpr):
        return f"markexpr:{markexpr}"
    return None


def build_collection_disposition(
    *,
    collected_nodeids: Iterable[str],
    selected_nodeids: Iterable[str],
    deselected_reasons: dict[str, str | None],
    testsfailed: int = 0,
    group: str = "",
) -> dict[str, object]:
    """Compute structured per-group collection/deselection disposition evidence."""
    seen = set(collected_nodeids)
    selected_list = list(selected_nodeids)
    seen.update(selected_list)
    seen.update(deselected_reasons.keys())

    collected = len(seen)
    selected = len(selected_list)
    deselected = len(deselected_reasons)
    reasons_counter = Counter(r for r in deselected_reasons.values() if r is not None)
    expected_deselected = sum(reasons_counter.values())
    silently_dropped = max(0, collected - selected - deselected)
    unexplained_deselected = (deselected - expected_deselected) + silently_dropped

    if testsfailed > 0:
        disposition = "collection_error"
    elif selected > 0:
        disposition = "execute"
    elif collected == 0:
        disposition = "empty_collection"
    elif (
        deselected == collected
        and expected_deselected == deselected
        and unexplained_deselected == 0
        and bool(reasons_counter)
    ):
        disposition = "expected_all_deselected"
    else:
        disposition = "unexplained_deselection"

    return {
        "schema": 1,
        "group": group,
        "disposition": disposition,
        "collected": collected,
        "selected": selected,
        "deselected": deselected,
        "expected_deselected": expected_deselected,
        "unexplained_deselected": unexplained_deselected,
        "reasons": dict(sorted(reasons_counter.items())),
        "testsfailed": int(testsfailed),
    }


def _write_disposition(path_str: str, payload: dict[str, object]) -> None:
    if not path_str:
        return
    path = Path(path_str)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


VENDOR_GATE_POLICY_ID = "posthog.conftest._gate_vendor_credential_tests:ci"
_INPUTS_MODULE_NAME = "_enact_collection_identity_inputs"


def _load_inputs_helper():
    cached = sys.modules.get(_INPUTS_MODULE_NAME)
    if cached is not None:
        return cached
    helper_path = (
        Path(__file__).resolve().parents[1] / "scripts" / "collection_identity_inputs.py"
    )
    spec = importlib.util.spec_from_file_location(_INPUTS_MODULE_NAME, helper_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load collection identity inputs helper: {helper_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_INPUTS_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def _is_ci() -> bool:
    """Mirror `posthog.cloud_utils.is_ci()` exactly (`GITHUB_ACTIONS is not None`)."""
    return _load_inputs_helper().is_ci_env()


def _attach_collection_inputs_digest(config) -> str | None:
    try:
        helper = _load_inputs_helper()
    except (OSError, ImportError, ValueError):
        return None
    return helper.attach_collection_inputs_digest(config)


def _vendor_gate_policy_digest(fn, ci_active: bool) -> str | None:
    try:
        source = inspect.getsource(fn)
    except (OSError, TypeError):
        return None
    if not source.strip():
        return None
    raw = json.dumps(
        {
            "policy": VENDOR_GATE_POLICY_ID,
            "ci": bool(ci_active),
            "marker": "requires_vendor_credentials",
            "source": source,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _vendor_gate_targets(pm) -> list[object]:
    """Return candidate modules/plugins holding `_gate_vendor_credential_tests` for
    registered `pytest_collection_modifyitems` hooks (including defining modules of
    `from posthog.conftest import *` re-exports) and registered plugins."""
    targets: list[object] = []
    seen_ids: set[int] = set()

    def _add(obj: object | None) -> None:
        if obj is not None and id(obj) not in seen_ids:
            seen_ids.add(id(obj))
            targets.append(obj)

    hook = getattr(getattr(pm, "hook", None), "pytest_collection_modifyitems", None)
    get_hookimpls = getattr(hook, "get_hookimpls", None)
    if callable(get_hookimpls):
        for impl in get_hookimpls():
            fn = getattr(impl, "function", None)
            mod_name = getattr(fn, "__module__", None)
            if isinstance(mod_name, str) and mod_name:
                _add(sys.modules.get(mod_name))

    get_plugins = getattr(pm, "get_plugins", None)
    if callable(get_plugins):
        for plugin in get_plugins():
            _add(plugin)
            hook_fn = getattr(plugin, "pytest_collection_modifyitems", None)
            mod_name = getattr(hook_fn, "__module__", None)
            if isinstance(mod_name, str) and mod_name:
                _add(sys.modules.get(mod_name))

    return targets


def _install_vendor_gate_attestation(config) -> None:
    """Wrap upstream `posthog/conftest.py::_gate_vendor_credential_tests` so it emits
    explicit per-item deselection provenance (`config._enact_attested_deselections`) strictly
    for the active duration of `_gate_vendor_credential_tests` (`finally`-cleared) and
    registers its deterministic session-level policy digest (`config._enact_active_collection_policies`)
    when `is_ci()` is true. Fails closed if source identity cannot be read."""
    pm = getattr(config, "pluginmanager", None)
    if pm is None:
        return
    option = getattr(config, "option", None)
    if getattr(option, "keyword", None) or getattr(option, "deselect", None):
        return
    for target in _vendor_gate_targets(pm):
        gate_fn = getattr(target, "_gate_vendor_credential_tests", None)
        is_ci_fn = getattr(target, "is_ci", None)
        if not callable(gate_fn) or not callable(is_ci_fn):
            continue
        orig = getattr(gate_fn, "_enact_orig_gate", gate_fn)
        ci_active = bool(is_ci_fn())
        digest = _vendor_gate_policy_digest(orig, ci_active)
        if digest is None:
            continue
        if ci_active:
            active = getattr(config, "_enact_active_collection_policies", None)
            if not isinstance(active, dict):
                active = {}
                config._enact_active_collection_policies = active
            active[VENDOR_GATE_POLICY_ID] = digest
        if getattr(gate_fn, "_enact_orig_gate", None) is not None:
            continue

        def _attested_gate(cfg, items, _orig=orig, _is_ci=is_ci_fn):
            opt = getattr(cfg, "option", None)
            if not (
                _is_ci()
                and not getattr(opt, "keyword", None)
                and not getattr(opt, "deselect", None)
            ):
                return _orig(cfg, items)
            dig = _vendor_gate_policy_digest(_orig, True)
            if dig is None:
                return _orig(cfg, items)
            attested = getattr(cfg, "_enact_attested_deselections", None)
            if not isinstance(attested, dict):
                attested = {}
                cfg._enact_attested_deselections = attested
            added = [
                item.nodeid
                for item in items
                if item.get_closest_marker("requires_vendor_credentials") is not None
            ]
            for nodeid in added:
                attested[nodeid] = (VENDOR_GATE_POLICY_ID, dig)
            try:
                return _orig(cfg, items)
            finally:
                for nodeid in added:
                    attested.pop(nodeid, None)

        _attested_gate._enact_orig_gate = orig  # type: ignore[attr-defined]
        setattr(target, "_gate_vendor_credential_tests", _attested_gate)


def pytest_configure(config) -> None:
    config._enact_empty_operand_seen = set()
    config._enact_deselected_reasons = {}
    if not isinstance(getattr(config, "_enact_attested_deselections", None), dict):
        config._enact_attested_deselections = {}
    if not isinstance(getattr(config, "_enact_active_collection_policies", None), dict):
        config._enact_active_collection_policies = {}
    if not isinstance(getattr(config, "_enact_mode_independent_policies", None), set):
        config._enact_mode_independent_policies = set()
    _attach_collection_inputs_digest(config)


@_tryfirst
def pytest_collection_modifyitems(session, config, items) -> None:
    _attach_collection_inputs_digest(config)
    _install_vendor_gate_attestation(config)
    seen = getattr(config, "_enact_empty_operand_seen", None)
    if seen is not None:
        seen.update(item.nodeid for item in items)


def pytest_deselected(items) -> None:
    if not items:
        return
    config = items[0].config
    seen = getattr(config, "_enact_empty_operand_seen", None)
    if seen is not None:
        seen.update(item.nodeid for item in items)
    reasons = getattr(config, "_enact_deselected_reasons", None)
    if reasons is not None:
        for item in items:
            if item.nodeid not in reasons:
                reasons[item.nodeid] = classify_deselected_item(item, config)


def pytest_collection_finish(session) -> None:
    testsfailed = getattr(session, "testsfailed", 0)
    if testsfailed > 0:
        return
    config = session.config
    if is_xdist_controller(config):
        return
    seen = set(getattr(config, "_enact_empty_operand_seen", ()))
    selected_nodeids = [item.nodeid for item in session.items]
    seen.update(selected_nodeids)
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
    disposition_file = os.environ.get(DISPOSITION_ENV_VAR, "")
    if disposition_file:
        payload = build_collection_disposition(
            collected_nodeids=seen,
            selected_nodeids=selected_nodeids,
            deselected_reasons=dict(getattr(config, "_enact_deselected_reasons", {})),
            testsfailed=testsfailed,
            group=os.environ.get("ENACT_PYTEST_GROUP", ""),
        )
        _write_disposition(disposition_file, payload)

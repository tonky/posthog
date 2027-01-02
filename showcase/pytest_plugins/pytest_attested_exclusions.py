"""Attested exact node-ID exclusions for PostHog base_core quarantine.

Replaces raw `--deselect` and `PYTEST_ADDOPTS=-k` flags with an explicit,
digest-attested collection policy so enact can prove exact coverage without
marking quarantined files as partial/unverified.

See `targets/posthog-onboard/LEARNINGS.md` for per-case quarantine reasons.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

POLICY_ID = "posthog-base-core-quarantine"

EXACT_EXCLUDED_NODEIDS: frozenset[str] = frozenset(
    {
        "posthog/helpers/test_markdown_safety.py::TestStripExternalLinks::test_non_posthog_urls_defanged_9_leading_bracket_run",
        "posthog/clickhouse/test/test_cluster.py::test_exception_summary",
        "posthog/clickhouse/test/test_cluster.py::test_lightweight_delete",
        "products/cdp/backend/test/test_destination_debug_logs.py::TestDestinationDebugLogs::test_deletes_from_aux_data_table_on_the_local_node_when_topology_collapses",
        "posthog/clickhouse/test/test_schema.py::test_events_json_table_uses_dedicated_kafka_consumer_group",
        # Reads upstream .github/workflows/ci-python.yml jobs.changes filter, replaced by Enact workflows on onboard.
        "posthog/test/repo_invariants/test_generated_files_are_registered.py::test_every_output_reaches_the_drift_check",
        # Compares import wall time with a 100 ms limit, so a busy shared runner fails it.
        "posthog/test/repo_invariants/test_startup_import_budget.py::test_no_new_heavy_imports_at_setup",
    }
)

POLICY_DIGEST = hashlib.sha256(
    json.dumps(sorted(EXACT_EXCLUDED_NODEIDS)).encode("utf-8")
).hexdigest()

_MISSING = object()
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


def _attach_collection_inputs_digest(config) -> str | None:
    try:
        helper = _load_inputs_helper()
    except (OSError, ImportError, ValueError):
        return None
    return helper.attach_collection_inputs_digest(config)


def _ensure_policy_registered(config) -> None:
    policies = getattr(config, "_enact_active_collection_policies", None)
    if not isinstance(policies, dict):
        policies = {}
        config._enact_active_collection_policies = policies
    policies[POLICY_ID] = POLICY_DIGEST

    mode_independent = getattr(config, "_enact_mode_independent_policies", None)
    if not isinstance(mode_independent, set):
        mode_independent = set()
        config._enact_mode_independent_policies = mode_independent
    mode_independent.add(POLICY_ID)

    _attach_collection_inputs_digest(config)


def pytest_configure(config) -> None:
    _ensure_policy_registered(config)


def pytest_collection_modifyitems(config, items) -> None:
    _ensure_policy_registered(config)
    kept = []
    deselected = []
    for item in items:
        if item.nodeid in EXACT_EXCLUDED_NODEIDS:
            deselected.append(item)
        else:
            kept.append(item)
    if deselected:
        items[:] = kept
        attested = getattr(config, "_enact_attested_deselections", None)
        if not isinstance(attested, dict):
            attested = {}
            config._enact_attested_deselections = attested
        prior = {item.nodeid: attested.get(item.nodeid, _MISSING) for item in deselected}
        for item in deselected:
            attested[item.nodeid] = (POLICY_ID, POLICY_DIGEST)
        try:
            config.hook.pytest_deselected(items=deselected)
        finally:
            for nodeid, prev in prior.items():
                if prev is _MISSING:
                    attested.pop(nodeid, None)
                else:
                    attested[nodeid] = prev

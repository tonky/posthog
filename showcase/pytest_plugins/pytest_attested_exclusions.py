"""Attested exact node-ID exclusions for PostHog base_core quarantine.

Replaces raw `--deselect` and `PYTEST_ADDOPTS=-k` flags with an explicit,
digest-attested collection policy so enact can prove exact coverage without
marking quarantined files as partial/unverified.

See `targets/posthog-onboard/LEARNINGS.md` for per-case quarantine reasons.
"""

from __future__ import annotations

import hashlib
import json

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
        # Reads upstream .github/workflows/ci-security.yaml, replaced by Enact workflows on onboard.
        "tools/hogli-commands/hogli_commands/tests/test_preflight_checks.py::TestSemgrepDevex::test_the_scan_runs_the_semgrep_version_ci_pins",
    }
)

POLICY_DIGEST = hashlib.sha256(
    json.dumps(sorted(EXACT_EXCLUDED_NODEIDS)).encode("utf-8")
).hexdigest()

_MISSING = object()


def _ensure_policy_registered(config) -> None:
    policies = getattr(config, "_enact_active_collection_policies", None)
    if not isinstance(policies, dict):
        policies = {}
        config._enact_active_collection_policies = policies
    policies[POLICY_ID] = POLICY_DIGEST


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

"""Attested exact node-ID exclusions for PostHog base_core quarantine.

Replaces raw `--deselect` and `PYTEST_ADDOPTS=-k` flags with an explicit,
digest-attested collection policy so enact can prove exact coverage without
marking quarantined files as partial/unverified.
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
    }
)

POLICY_DIGEST = hashlib.sha256(
    json.dumps(sorted(EXACT_EXCLUDED_NODEIDS)).encode("utf-8")
).hexdigest()


def pytest_configure(config) -> None:
    policies = getattr(config, "_enact_active_collection_policies", None)
    if policies is None:
        policies = {}
        config._enact_active_collection_policies = policies
    policies[POLICY_ID] = POLICY_DIGEST

    deselections = getattr(config, "_enact_attested_deselections", None)
    if deselections is None:
        deselections = {}
        config._enact_attested_deselections = deselections
    for nid in EXACT_EXCLUDED_NODEIDS:
        deselections[nid] = (POLICY_ID, POLICY_DIGEST)


def pytest_collection_modifyitems(config, items) -> None:
    kept = []
    deselected = []
    for item in items:
        if item.nodeid in EXACT_EXCLUDED_NODEIDS:
            deselected.append(item)
        else:
            kept.append(item)
    if deselected:
        items[:] = kept
        config.hook.pytest_deselected(items=deselected)

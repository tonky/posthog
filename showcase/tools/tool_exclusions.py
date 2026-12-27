"""`pytest_attested_exclusions` with the developer tools' own list.

Every Django test loads that plugin, so an entry there outdates all their recordings.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

POLICY_ID = "posthog-developer-tools"

EXACT_EXCLUDED_NODEIDS: frozenset[str] = frozenset(
    {
        # Reads upstream .github/workflows/ci-security.yaml, replaced by Enact workflows on onboard.
        "tools/hogli-commands/hogli_commands/tests/test_preflight_checks.py::TestSemgrepDevex::test_the_scan_runs_the_semgrep_version_ci_pins",
    }
)

POLICY_DIGEST = hashlib.sha256(json.dumps(sorted(EXACT_EXCLUDED_NODEIDS)).encode("utf-8")).hexdigest()

_spec = importlib.util.spec_from_file_location(
    "_tool_attested_exclusions",
    Path(__file__).resolve().parents[1] / "pytest_plugins" / "pytest_attested_exclusions.py",
)
assert _spec is not None and _spec.loader is not None
_plugin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_plugin)
_plugin.POLICY_ID = POLICY_ID
_plugin.POLICY_DIGEST = POLICY_DIGEST
_plugin.EXACT_EXCLUDED_NODEIDS = EXACT_EXCLUDED_NODEIDS

pytest_configure = _plugin.pytest_configure
pytest_collection_modifyitems = _plugin.pytest_collection_modifyitems

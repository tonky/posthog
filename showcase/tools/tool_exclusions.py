"""`pytest_attested_exclusions` with the developer tools' own list.

Every Django test loads that plugin, so an entry there outdates all their recordings.

Run as a script it prints the suite's `schema: 2` collection identity, as `pytest_footprint.py`
records it. `collection_identity.py` can't: it adds the policy of `posthog/conftest.py`, which
these tests never load. Because this policy is static and mode-independent, local and CI runs
emit the same digest when `markexpr` is empty.
"""

from __future__ import annotations

import os
import sys
import json
import hashlib
import importlib.util
from pathlib import Path

POLICY_ID = "posthog-developer-tools"

EXACT_EXCLUDED_NODEIDS: frozenset[str] = frozenset(
    {
        # Reads upstream .github/workflows/ci-security.yaml, replaced by Enact workflows on onboard.
        "tools/hogli-commands/hogli_commands/tests/test_preflight_checks.py::TestSemgrepDevex::test_the_scan_runs_the_semgrep_version_ci_pins",
    }
)

POLICY_DIGEST = hashlib.sha256(json.dumps(sorted(EXACT_EXCLUDED_NODEIDS)).encode("utf-8")).hexdigest()

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
_COLLECTION_IDENTITY_MODULE_NAME = "_enact_collection_identity"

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


def _load_collection_identity():
    cached = sys.modules.get(_COLLECTION_IDENTITY_MODULE_NAME)
    if cached is not None:
        return cached
    module_path = _SCRIPTS_DIR / "collection_identity.py"
    spec = importlib.util.spec_from_file_location(_COLLECTION_IDENTITY_MODULE_NAME, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load collection identity module: {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_COLLECTION_IDENTITY_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def collection_identity(
    *,
    repo_root: Path | None = None,
    ci: bool | None = None,
    markexpr: str = "",
) -> str:
    inputs_helper = _plugin._load_inputs_helper()
    ci_helper = _load_collection_identity()
    inputs_digest = inputs_helper.compute_collection_inputs_digest(repo_root=repo_root)
    ci_active = inputs_helper.is_ci_env(os.environ) if ci is None else bool(ci)
    return ci_helper.format_collection_identity_digest(
        policies={POLICY_ID: POLICY_DIGEST},
        inputs_digest=inputs_digest,
        mode_independent_policies=frozenset({POLICY_ID}),
        ci=ci_active,
        markexpr=markexpr,
    )


if __name__ == "__main__":
    try:
        print(collection_identity())  # noqa: T201
    except (OSError, ValueError) as exc:
        sys.exit(f"tool_exclusions: {exc}")

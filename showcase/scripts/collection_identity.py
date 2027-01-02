#!/usr/bin/env python3
"""Stdlib-only `schema: 2` collection identity producer for PostHog `posthog-onboard`.

Computes the exact `sha256:<64-lowercase-hex>` collection identity digest(s) that
`pytest_empty_operand_guard.py`, `pytest_attested_exclusions.py`, and `pytest_footprint.py`
emit at runtime (one digest per line, no JSON array):
1. When `GITHUB_ACTIONS` is set (`is_ci_env()`): emits all 3 digests:
   quarantine-only, vendor-only, quarantine+vendor.
2. When `GITHUB_ACTIONS` is unset AND `POSTHOG_VENDOR_CREDENTIAL_TESTS` is unset:
   emits ONLY 1 digest: quarantine-only (mode-independent, `"ci"` omitted).
3. When `POSTHOG_VENDOR_CREDENTIAL_TESTS` is set while `GITHUB_ACTIONS` is unset,
   or on any AST/file drift: exits non-zero (fail-closed, empty stdout).

`posthog/conftest.py` activates `_gate_vendor_credential_tests` via `posthog.cloud_utils.is_ci()`,
which checks `os.environ.get("GITHUB_ACTIONS") is not None`. This script verifies that exact
predicate in `posthog/cloud_utils.py` via AST and mirrors it strictly against `os.environ`.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import inspect
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import AbstractSet

_INPUTS_MODULE_NAME = "_enact_collection_identity_inputs"


def _load_inputs_helper():
    cached = sys.modules.get(_INPUTS_MODULE_NAME)
    if cached is not None:
        return cached
    helper_path = Path(__file__).resolve().parent / "collection_identity_inputs.py"
    spec = importlib.util.spec_from_file_location(_INPUTS_MODULE_NAME, helper_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load collection identity inputs helper: {helper_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_INPUTS_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


_inputs = _load_inputs_helper()

CI_ENV_VAR = _inputs.CI_ENV_VAR
VENDOR_CREDENTIAL_TESTS_ENV = _inputs.VENDOR_CREDENTIAL_TESTS_ENV
COLLECTION_INPUTS = _inputs.COLLECTION_INPUTS
_digest_json = _inputs.digest_json
is_ci_env = _inputs.is_ci_env
compute_collection_inputs_digest = _inputs.compute_collection_inputs_digest

VENDOR_GATE_POLICY_ID = "posthog.conftest._gate_vendor_credential_tests:ci"
VENDOR_GATE_FUNCTION_NAME = "_gate_vendor_credential_tests"
VENDOR_GATE_MARKER = "requires_vendor_credentials"
DEFAULT_CONFTEST_PATH = Path("posthog/conftest.py")
DEFAULT_CLOUD_UTILS_PATH = Path("posthog/cloud_utils.py")
DEFAULT_EXCLUSIONS_PATH = Path("showcase/pytest_plugins/pytest_attested_exclusions.py")
_UNSET = object()


def extract_function_source(
    conftest_path: Path,
    func_name: str = VENDOR_GATE_FUNCTION_NAME,
) -> str:
    """Extract the exact `inspect.getsource`-equivalent source block of a top-level function
    from `conftest_path` using only stdlib `ast` + `inspect.getblock` (no module import)."""
    if not conftest_path.is_file():
        raise FileNotFoundError(f"conftest file not found: {conftest_path}")
    text = conftest_path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(conftest_path))

    target_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            target_node = node
    if target_node is None:
        raise ValueError(f"function `{func_name}` not found in {conftest_path}")

    lines = text.splitlines(keepends=True)
    start_lineno = (
        target_node.decorator_list[0].lineno
        if target_node.decorator_list
        else target_node.lineno
    )
    source = "".join(inspect.getblock(lines[start_lineno - 1 :]))
    if not source.strip():
        raise ValueError(f"extracted empty source for `{func_name}` in {conftest_path}")
    return source


def _is_github_actions_env_check(expr: ast.AST | None) -> bool:
    """Return True iff `expr` is `os.environ.get("GITHUB_ACTIONS") is not None`."""
    if not isinstance(expr, ast.Compare):
        return False
    if len(expr.ops) != 1 or not isinstance(expr.ops[0], ast.IsNot):
        return False
    if len(expr.comparators) != 1:
        return False
    comp = expr.comparators[0]
    if not (isinstance(comp, ast.Constant) and comp.value is None):
        return False

    call = expr.left
    if not isinstance(call, ast.Call) or call.keywords or len(call.args) != 1:
        return False
    arg0 = call.args[0]
    if not (isinstance(arg0, ast.Constant) and arg0.value == CI_ENV_VAR):
        return False
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "get"):
        return False
    environ_attr = func.value
    if not (isinstance(environ_attr, ast.Attribute) and environ_attr.attr == "environ"):
        return False
    return isinstance(environ_attr.value, ast.Name) and environ_attr.value.id == "os"


def verify_cloud_utils_is_ci(cloud_utils_path: Path = DEFAULT_CLOUD_UTILS_PATH) -> None:
    """Verify via AST that `posthog/cloud_utils.py::is_ci()` still checks
    `os.environ.get("GITHUB_ACTIONS") is not None`; fail closed on any drift."""
    if not cloud_utils_path.is_file():
        raise FileNotFoundError(f"cloud_utils file not found: {cloud_utils_path}")
    text = cloud_utils_path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(cloud_utils_path))

    is_ci_node: ast.FunctionDef | None = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "is_ci":
            is_ci_node = node
    if is_ci_node is None:
        raise ValueError(f"function `is_ci` not found in {cloud_utils_path}")

    body = list(is_ci_node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        raise ValueError(
            f"`is_ci` in {cloud_utils_path} must be a single `return` checking `{CI_ENV_VAR}`"
        )
    if not _is_github_actions_env_check(body[0].value):
        raise ValueError(
            f"`is_ci` in {cloud_utils_path} no longer matches "
            f"`os.environ.get({CI_ENV_VAR!r}) is not None`"
        )


def load_attested_exclusions_policy(
    exclusions_path: Path = DEFAULT_EXCLUSIONS_PATH,
) -> tuple[str, str]:
    """Load `(POLICY_ID, POLICY_DIGEST)` from `pytest_attested_exclusions.py` (stdlib-only)."""
    if not exclusions_path.is_file():
        raise FileNotFoundError(f"exclusions plugin file not found: {exclusions_path}")
    spec = importlib.util.spec_from_file_location(
        "_enact_posthog_attested_exclusions", exclusions_path
    )
    if spec is None or spec.loader is None:
        raise ValueError(f"could not load module spec for {exclusions_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    policy_id = getattr(module, "POLICY_ID", None)
    policy_digest = getattr(module, "POLICY_DIGEST", None)
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise ValueError(f"`POLICY_ID` missing or empty in {exclusions_path}")
    if not isinstance(policy_digest, str) or not policy_digest.strip():
        raise ValueError(f"`POLICY_DIGEST` missing or empty in {exclusions_path}")
    return policy_id, policy_digest


def vendor_gate_policy_digest(source: str, *, ci: bool = True) -> str:
    """Compute the per-policy digest matching `pytest_empty_operand_guard._vendor_gate_policy_digest`."""
    if not source.strip():
        raise ValueError("vendor gate function source is empty")
    return _digest_json(
        {
            "policy": VENDOR_GATE_POLICY_ID,
            "ci": bool(ci),
            "marker": VENDOR_GATE_MARKER,
            "source": source,
        }
    )


def format_collection_identity_digest(
    *,
    policies: Mapping[str, str],
    inputs_digest: str,
    mode_independent_policies: AbstractSet[str],
    ci: bool,
    markexpr: str = "",
) -> str:
    """Format a `schema: 2` collection identity digest matching `pytest_footprint.py`.

    Omits `"ci"` iff every effective policy (including any `markexpr:*` entry) is in
    `mode_independent_policies`.
    """
    clean_markexpr = markexpr.strip()
    effective: dict[str, str] = dict(policies)
    if clean_markexpr:
        effective[f"markexpr:{clean_markexpr}"] = _digest_json(
            {"kind": "markexpr", "markexpr": clean_markexpr, "ci": bool(ci)}
        )
    payload: dict[str, object] = {
        "schema": 2,
        "markexpr": clean_markexpr,
        "collection_inputs": inputs_digest,
        "policies": sorted([pid, pdig] for pid, pdig in effective.items()),
    }
    if not all(pid in mode_independent_policies for pid in effective):
        payload["ci"] = bool(ci)
    return _digest_json(payload)


def compute_collection_identities(
    conftest_path: Path = DEFAULT_CONFTEST_PATH,
    *,
    cloud_utils_path: Path | None = None,
    exclusions_path: Path = DEFAULT_EXCLUSIONS_PATH,
    repo_root: Path | None = None,
    ci: bool | None = None,
    vendor_credential_tests: str | None | object = _UNSET,
    markexpr: str = "",
) -> list[str]:
    """Compute the allowed `schema: 2` `collection_identity` digest(s) for the current env.

    - `ci=True`: `[quarantine_only, vendor_only, quarantine_and_vendor]`
    - `ci=False` and `POSTHOG_VENDOR_CREDENTIAL_TESTS` unset: `[quarantine_only]`
    - `ci=False` and `POSTHOG_VENDOR_CREDENTIAL_TESTS` set: raises `ValueError`
    """
    ci_active = is_ci_env(os.environ) if ci is None else bool(ci)
    vendor_env = (
        os.environ.get(VENDOR_CREDENTIAL_TESTS_ENV)
        if vendor_credential_tests is _UNSET
        else vendor_credential_tests
    )
    if not ci_active and vendor_env is not None:
        raise ValueError(
            f"{VENDOR_CREDENTIAL_TESTS_ENV} is set while {CI_ENV_VAR} is unset; "
            "refusing to emit collection identity"
        )

    resolved_cloud_utils = (
        cloud_utils_path
        if cloud_utils_path is not None
        else conftest_path.parent / "cloud_utils.py"
    )
    verify_cloud_utils_is_ci(resolved_cloud_utils)
    source = extract_function_source(conftest_path, VENDOR_GATE_FUNCTION_NAME)
    excl_id, excl_digest = load_attested_exclusions_policy(exclusions_path)

    file_overrides: dict[str, Path] = {}
    if conftest_path != DEFAULT_CONFTEST_PATH:
        file_overrides["posthog/conftest.py"] = conftest_path
    if resolved_cloud_utils != DEFAULT_CLOUD_UTILS_PATH:
        file_overrides["posthog/cloud_utils.py"] = resolved_cloud_utils
    if exclusions_path != DEFAULT_EXCLUSIONS_PATH:
        file_overrides["showcase/pytest_plugins/pytest_attested_exclusions.py"] = (
            exclusions_path
        )
    inputs_digest = compute_collection_inputs_digest(
        repo_root=repo_root,
        file_overrides=file_overrides,
    )

    mode_independent = frozenset({excl_id})
    quarantine_digest = format_collection_identity_digest(
        policies={excl_id: excl_digest},
        inputs_digest=inputs_digest,
        mode_independent_policies=mode_independent,
        ci=ci_active,
        markexpr=markexpr,
    )
    if not ci_active:
        return [quarantine_digest]

    vendor_digest = vendor_gate_policy_digest(source, ci=True)
    vendor_only_digest = format_collection_identity_digest(
        policies={VENDOR_GATE_POLICY_ID: vendor_digest},
        inputs_digest=inputs_digest,
        mode_independent_policies=mode_independent,
        ci=True,
        markexpr=markexpr,
    )
    both_digest = format_collection_identity_digest(
        policies={
            excl_id: excl_digest,
            VENDOR_GATE_POLICY_ID: vendor_digest,
        },
        inputs_digest=inputs_digest,
        mode_independent_policies=mode_independent,
        ci=True,
        markexpr=markexpr,
    )
    return [quarantine_digest, vendor_only_digest, both_digest]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compute PostHog posthog-onboard Python schema-2 collection_identity digest(s)."
    )
    parser.add_argument(
        "--conftest",
        type=Path,
        default=DEFAULT_CONFTEST_PATH,
        help="Path to posthog/conftest.py (default: posthog/conftest.py)",
    )
    parser.add_argument(
        "--cloud-utils",
        type=Path,
        default=None,
        help="Path to posthog/cloud_utils.py (default: sibling of --conftest)",
    )
    parser.add_argument(
        "--exclusions",
        type=Path,
        default=DEFAULT_EXCLUSIONS_PATH,
        help="Path to pytest_attested_exclusions.py",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root for canonical collection inputs (default: inferred from script path)",
    )
    parser.add_argument(
        "--markexpr",
        default="",
        help="Active pytest -m mark expression for the suite (default: empty)",
    )
    args = parser.parse_args(argv)

    try:
        digests = compute_collection_identities(
            args.conftest,
            cloud_utils_path=args.cloud_utils,
            exclusions_path=args.exclusions,
            repo_root=args.repo_root,
            ci=is_ci_env(os.environ),
            vendor_credential_tests=os.environ.get(VENDOR_CREDENTIAL_TESTS_ENV),
            markexpr=args.markexpr,
        )
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"collection_identity: {exc}", file=sys.stderr)
        return 1

    for digest in digests:
        print(digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Canonical collection-identity input set and shared stdlib-only digest helper.

Imported by both `showcase/scripts/collection_identity.py` and the pytest plugins
(`pytest_attested_exclusions.py`, `pytest_empty_operand_guard.py`) so producer and
runtime agree on the exact same `collection_inputs` digest and `is_ci()` predicate.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

CI_ENV_VAR = "GITHUB_ACTIONS"
VENDOR_CREDENTIAL_TESTS_ENV = "POSTHOG_VENDOR_CREDENTIAL_TESTS"

# Canonical list of files that determine pytest collection identity.
# Must match `_pyCollectionIdentity.inputs` in `.enact/ci.cue` identically.
# `pyproject.toml` is omitted because it contains no `[tool.pytest...]` section.
COLLECTION_INPUTS: tuple[str, ...] = (
    "posthog/conftest.py",
    "posthog/cloud_utils.py",
    "pytest.ini",
    "showcase/scripts/collection_identity.py",
    "showcase/scripts/collection_identity_inputs.py",
    "showcase/pytest_plugins/pytest_attested_exclusions.py",
    "showcase/pytest_plugins/pytest_empty_operand_guard.py",
)

_HEX_CHARS = frozenset("0123456789abcdef")


def digest_json(obj: object) -> str:
    """Return `sha256:<64-lowercase-hex>` over canonical JSON."""
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def is_ci_env(env: Mapping[str, str] | None = None) -> bool:
    """Mirror `posthog.cloud_utils.is_ci()` exactly: `os.environ.get('GITHUB_ACTIONS') is not None`."""
    mapping = os.environ if env is None else env
    return mapping.get(CI_ENV_VAR) is not None


def _is_valid_sha256_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 71
        and value.startswith("sha256:")
        and all(ch in _HEX_CHARS for ch in value[7:])
    )


def compute_collection_inputs_digest(
    repo_root: Path | None = None,
    *,
    inputs: Sequence[str] = COLLECTION_INPUTS,
    file_overrides: Mapping[str, Path] | None = None,
) -> str:
    """Compute a deterministic `sha256:<64-hex>` digest over all canonical collection inputs.

    Fails closed (`FileNotFoundError` / `OSError` / `ValueError`) if any input is missing,
    invalid, or unreadable.
    """
    root = Path(__file__).resolve().parents[2] if repo_root is None else Path(repo_root)
    overrides = file_overrides or {}
    file_digests: dict[str, str] = {}
    for rel in sorted(inputs):
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError(f"invalid collection input path: {rel!r}")
        path = Path(overrides[rel]) if rel in overrides else root / rel
        if not path.is_file():
            raise FileNotFoundError(f"collection input not found: {rel} ({path})")
        data = path.read_bytes()
        file_digests[rel] = f"sha256:{hashlib.sha256(data).hexdigest()}"
    return digest_json({"schema": 1, "files": file_digests})


def attach_collection_inputs_digest(
    config,
    *,
    rootpath: Path | None = None,
    file_overrides: Mapping[str, Path] | None = None,
) -> str | None:
    """Attach `config._enact_collection_inputs_digest` if not already validly set.

    If any input cannot be resolved or read, leaves the attribute unset (or `None`)
    so the recorder fails closed.
    """
    existing = getattr(config, "_enact_collection_inputs_digest", None)
    if _is_valid_sha256_digest(existing):
        return existing
    if rootpath is not None:
        resolved_root = Path(rootpath)
    else:
        cfg_root = getattr(config, "rootpath", None)
        resolved_root = (
            Path(cfg_root) if cfg_root is not None else Path(__file__).resolve().parents[2]
        )
    try:
        digest = compute_collection_inputs_digest(
            resolved_root,
            file_overrides=file_overrides,
        )
    except (OSError, ValueError):
        return None
    config._enact_collection_inputs_digest = digest
    return digest

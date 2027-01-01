"""Overlay-only Django settings shim for pytest runs (`run_sharded_pytest.py`).

Redirects Django's ``frontend/dist`` template/static lookup and default
``posthog.stable_chunks._resolve_stable_chunks`` lookup to a private
placeholder directory (``ENACT_PYTEST_FRONTEND_DIST``, containing empty
``index.html``, ``layout.html``, and ``exporter.html`` with no
``stable-chunks-manifest.json``) so Python test shards never depend on or
mutate ``<repo_root>/frontend/dist``.

Matches ``.enact/e2e/e2e_staticfiles_settings.py``: kept strictly inside
``showcase/pytest_plugins/`` without editing ``posthog/settings/web.py`` or
``posthog/stable_chunks.py``.
"""

from __future__ import annotations

import copy
import os
from functools import lru_cache
from typing import Optional

from posthog.settings import *  # noqa: F401, F403


def _replace_frontend_dist(entries: list[object], real_dist: str, placeholder_dist: str) -> list[object]:
    real_norm = os.path.normpath(real_dist)
    return [
        placeholder_dist if isinstance(entry, (str, os.PathLike)) and os.path.normpath(os.fspath(entry)) == real_norm else entry
        for entry in entries
    ]


def _install_stable_chunks_wrapper(placeholder_dist: str, real_base_dir: str) -> None:
    from django.conf import settings as django_settings
    import posthog.stable_chunks as stable_chunks_mod

    orig_resolve = getattr(
        stable_chunks_mod._resolve_stable_chunks,
        "_enact_placeholder_dist_orig",
        stable_chunks_mod._resolve_stable_chunks,
    )
    orig_unwrapped = getattr(orig_resolve, "__wrapped__", orig_resolve)
    real_base_dir_real = os.path.realpath(real_base_dir)

    @lru_cache(maxsize=1)
    def _resolve_stable_chunks_with_placeholder() -> Optional[stable_chunks_mod.StableChunks]:
        if django_settings.DEBUG and not django_settings.TEST:
            return None
        current_base_dir = os.path.realpath(os.fspath(django_settings.BASE_DIR))
        if current_base_dir == real_base_dir_real:
            return stable_chunks_mod.read_stable_chunks_manifest(
                os.path.join(placeholder_dist, "stable-chunks-manifest.json")
            )
        return orig_unwrapped()

    _resolve_stable_chunks_with_placeholder._enact_placeholder_dist_orig = orig_resolve  # type: ignore[attr-defined]
    stable_chunks_mod._resolve_stable_chunks = _resolve_stable_chunks_with_placeholder


_placeholder_dist = os.environ.get("ENACT_PYTEST_FRONTEND_DIST", "").strip()
if _placeholder_dist:
    _real_dist = os.path.join(os.fspath(BASE_DIR), "frontend", "dist")  # noqa: F405

    TEMPLATES = [  # noqa: F405
        {
            **copy.deepcopy(tpl),
            "DIRS": _replace_frontend_dist(list(tpl.get("DIRS", [])), _real_dist, _placeholder_dist),
        }
        for tpl in TEMPLATES  # noqa: F405
    ]

    STATICFILES_DIRS = _replace_frontend_dist(list(STATICFILES_DIRS), _real_dist, _placeholder_dist)  # noqa: F405

    _install_stable_chunks_wrapper(_placeholder_dist, os.fspath(BASE_DIR))  # noqa: F405

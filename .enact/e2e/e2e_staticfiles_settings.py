"""Overlay-only Django settings shim for E2E runs (`run_e2e_tests.sh`).

Uses Django's plain ``StaticFilesStorage`` instead of WhiteNoise's
``ManifestStaticFilesStorage`` so ``manage.py collectstatic --link`` skips
hashing and CSS/JS URL-rewriting 10,800+ already esbuild-hashed frontend
assets on every ephemeral E2E shard.

Kept strictly inside ``.enact/e2e/`` (never modifying ``posthog/settings/web.py``)
so zero pytest recordings are invalidated.
"""

from posthog.settings import *  # noqa: F401, F403

STORAGES = {
    **STORAGES,  # noqa: F405
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

"""Overlay-only Django settings shim for E2E runs (`run_e2e_tests.sh`).

Uses Django's plain ``StaticFilesStorage`` instead of WhiteNoise's
``ManifestStaticFilesStorage`` so ``manage.py collectstatic --link`` skips
hashing and CSS/JS URL-rewriting 10,800+ already esbuild-hashed frontend
assets on every ephemeral E2E shard.

Also redirects the Python ``posthoganalytics`` SDK to a dead loopback port
before ``posthog.settings`` / ``posthog.apps`` initializes the default client
(Board 358), preventing E2E server processes (``collectstatic``, ``setup_dev``,
Granian, Celery, Temporal worker) from contacting ``us.i.posthog.com``.

Kept strictly inside ``.enact/e2e/`` (never modifying ``posthog/settings/web.py``)
so zero pytest recordings are invalidated.
"""

import posthoganalytics

# Must precede ``posthog.settings`` / ``posthog.apps``: the pinned SDK ignores
# POSTHOG_HOST and defaults unset host to us.i.posthog.com on first Client init.
E2E_BLOCKED_POSTHOG_HOST = "http://127.0.0.1:9"
posthoganalytics.host = E2E_BLOCKED_POSTHOG_HOST

from posthog.settings import *  # noqa: E402, F401, F403

STORAGES = {
    **STORAGES,  # noqa: F405
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

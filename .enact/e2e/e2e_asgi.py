"""E2E ASGI entrypoint delegating to ``posthog.asgi`` with ``StaticFilesStorage``.

``posthog/asgi.py`` unconditionally sets ``os.environ["DJANGO_SETTINGS_MODULE"] =
"posthog.settings"`` at import time. Configuring Django's ``LazySettings`` from
``e2e_staticfiles_settings`` before importing ``posthog.asgi`` ensures WhiteNoise
and Django's ``staticfiles`` storage use plain ``StaticFilesStorage`` while running
100% of upstream ``posthog.asgi`` verbatim (including ``gc.freeze()`` and
``materialize_all_lazy_urls()``) without editing any file under ``posthog/``.
"""

import os

from django.conf import settings as _dj_settings

os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_staticfiles_settings"
_ = _dj_settings.STORAGES

from posthog.asgi import application  # noqa: E402, F401

os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_staticfiles_settings"

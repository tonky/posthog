"""Enact pytest plugin for warehouse S3 & Redis dynamic-port compatibility.

- Keeps `test_credentials_are_bound_to_a_path_scoped_secret` pointed at `http://objectstorage:19000`
  (using a raw `override_settings` subclass that bypasses dynamic-port rewriting).
- Rewrites hardcoded `override_settings(DATA_WAREHOUSE_REDIS_PORT="6379")` and
  `override_settings(DATAWAREHOUSE_BUCKET_DOMAIN="objectstorage:19000")` to the active
  rootless `enve` service ports when running outside Docker.
"""

import os
from urllib.parse import urlparse

import django.test
from django.test import override_settings

_ORIG_OVERRIDE_INIT = override_settings.__init__
_PATCHED = False


class _RawOverrideSettings(override_settings):
    """Explicit override_settings that skips dynamic-port rewriting."""

    def __init__(self, **kwargs):
        _ORIG_OVERRIDE_INIT(self, **kwargs)


def _rewrite_hardcoded_ports(options: dict) -> None:
    redis_port = os.environ.get("REDIS_PORT", "").strip()
    if redis_port and redis_port != "6379" and "DATA_WAREHOUSE_REDIS_PORT" in options:
        val = options["DATA_WAREHOUSE_REDIS_PORT"]
        if val in ("6379", 6379):
            options["DATA_WAREHOUSE_REDIS_PORT"] = type(val)(redis_port)

    endpoint = os.environ.get("OBJECT_STORAGE_ENDPOINT", "").strip()
    if endpoint and "DATAWAREHOUSE_BUCKET_DOMAIN" in options:
        netloc = urlparse(endpoint).netloc
        if netloc and netloc != "objectstorage:19000" and options["DATAWAREHOUSE_BUCKET_DOMAIN"] == "objectstorage:19000":
            options["DATAWAREHOUSE_BUCKET_DOMAIN"] = netloc


def pytest_configure(config):
    global _PATCHED
    if _PATCHED:
        return
    _PATCHED = True

    def _wrapped_init(self, **kwargs):
        if type(self) is not _RawOverrideSettings:
            _rewrite_hardcoded_ports(kwargs)
        _ORIG_OVERRIDE_INIT(self, **kwargs)

    django.test.override_settings.__init__ = _wrapped_init


def pytest_runtest_setup(item):
    if item.name == "test_credentials_are_bound_to_a_path_scoped_secret":
        ctx = _RawOverrideSettings(
            OBJECT_STORAGE_ENDPOINT="http://objectstorage:19000",
            DATAWAREHOUSE_BUCKET_DOMAIN="objectstorage:19000",
        )
        ctx.enable()
        item._enact_s3_endpoint_ctx = ctx
        item._enact_prev_dw_domain = os.environ.get("DATAWAREHOUSE_BUCKET_DOMAIN")
        os.environ["DATAWAREHOUSE_BUCKET_DOMAIN"] = "objectstorage:19000"


def pytest_runtest_teardown(item):
    ctx = getattr(item, "_enact_s3_endpoint_ctx", None)
    if ctx is not None:
        ctx.disable()
    prev = getattr(item, "_enact_prev_dw_domain", None)
    if prev is not None:
        os.environ["DATAWAREHOUSE_BUCKET_DOMAIN"] = prev

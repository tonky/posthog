"""Override OBJECT_STORAGE_ENDPOINT and DATAWAREHOUSE_BUCKET_DOMAIN for pure-mock TestSelfManagedS3Secrets test."""

import os
from django.test import override_settings


def pytest_runtest_setup(item):
    if item.name == "test_credentials_are_bound_to_a_path_scoped_secret":
        ctx = override_settings(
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

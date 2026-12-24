"""Unit tests for showcase/scripts/pytest_warehouse_s3_endpoint.py dynamic-port rewriting."""

import importlib.util
import os
import sys
import types
from pathlib import Path
import unittest
from unittest import mock

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "pytest_warehouse_s3_endpoint.py"


def _load_plugin():
    class _FakeOverrideSettings:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.enabled = False

        def enable(self):
            self.enabled = True

        def disable(self):
            self.enabled = False

    fake_django = types.ModuleType("django")
    fake_django_test = types.ModuleType("django.test")
    fake_django_test.override_settings = _FakeOverrideSettings
    fake_django.test = fake_django_test

    spec = importlib.util.spec_from_file_location("pytest_warehouse_s3_endpoint_under_test", _SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"django": fake_django, "django.test": fake_django_test}):
        spec.loader.exec_module(mod)
    return mod, fake_django_test


class TestPytestWarehouseS3Endpoint(unittest.TestCase):
    def test_rewrites_hardcoded_redis_and_s3_under_dynamic_ports(self):
        mod, fake_django_test = _load_plugin()
        env = {
            "REDIS_PORT": "16379",
            "OBJECT_STORAGE_ENDPOINT": "http://localhost:29000",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            mod.pytest_configure(None)
            str_ctx = fake_django_test.override_settings(
                DATA_WAREHOUSE_REDIS_PORT="6379",
                DATAWAREHOUSE_BUCKET_DOMAIN="objectstorage:19000",
            )
            int_ctx = fake_django_test.override_settings(DATA_WAREHOUSE_REDIS_PORT=6379)
        self.assertEqual(str_ctx.options["DATA_WAREHOUSE_REDIS_PORT"], "16379")
        self.assertEqual(str_ctx.options["DATAWAREHOUSE_BUCKET_DOMAIN"], "localhost:29000")
        self.assertEqual(int_ctx.options["DATA_WAREHOUSE_REDIS_PORT"], 16379)

    def test_preserves_explicit_mock_endpoint_for_path_scoped_secret_test(self):
        mod, _ = _load_plugin()
        item = types.SimpleNamespace(name="test_credentials_are_bound_to_a_path_scoped_secret")
        env = {
            "REDIS_PORT": "16379",
            "OBJECT_STORAGE_ENDPOINT": "http://localhost:29000",
            "DATAWAREHOUSE_BUCKET_DOMAIN": "localhost:29000",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            mod.pytest_configure(None)
            mod.pytest_runtest_setup(item)
            try:
                self.assertEqual(item._enact_s3_endpoint_ctx.options["OBJECT_STORAGE_ENDPOINT"], "http://objectstorage:19000")
                self.assertEqual(item._enact_s3_endpoint_ctx.options["DATAWAREHOUSE_BUCKET_DOMAIN"], "objectstorage:19000")
                self.assertEqual(os.environ["DATAWAREHOUSE_BUCKET_DOMAIN"], "objectstorage:19000")
            finally:
                mod.pytest_runtest_teardown(item)
            self.assertEqual(os.environ["DATAWAREHOUSE_BUCKET_DOMAIN"], "localhost:29000")


if __name__ == "__main__":
    unittest.main()

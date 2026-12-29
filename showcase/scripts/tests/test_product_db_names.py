"""Product DB TEST.NAME normalization under pytest-xdist (pytest_snapshot_worker.py).

Needs neither Django nor PostHog.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

PLUGINS = Path(__file__).resolve().parents[2] / "pytest_plugins"
sys.path.insert(0, str(PLUGINS))

import pytest_snapshot_worker as plugin  # noqa: E402


class ProductDbNamesTest(unittest.TestCase):
    def test_normalize_product_test_db_names(self) -> None:
        cases = [
            (
                "4-worker xdist",
                {
                    "default": {"NAME": "posthog_p_s1", "TEST": {"NAME": "test_posthog_p_s1_gw0"}},
                    "ui_customization_db_writer": {
                        "NAME": "posthog_p_s1_ui_customization",
                        "TEST": {"NAME": "test_posthog_p_s1_ui_customization_gw0", "MIGRATE": False},
                    },
                    "ui_customization_db_reader": {
                        "NAME": "posthog_p_s1_ui_customization",
                        "TEST": {
                            "NAME": "test_posthog_p_s1_ui_customization_gw0",
                            "MIRROR": "ui_customization_db_writer",
                        },
                    },
                    "other_db": {"NAME": "other", "TEST": {"NAME": "test_other_gw0"}},
                    "unregistered_db_writer": {
                        "NAME": "posthog_p_s1_unregistered",
                        "TEST": {"NAME": "test_posthog_p_s1_unregistered_gw0"},
                    },
                },
                "test_posthog_p_s1_gw0_ui_customization",
                "test_other_gw0",
                "test_posthog_p_s1_unregistered_gw0",
            ),
            (
                "1-worker no xdist",
                {
                    "default": {"NAME": "posthog_p_s1", "TEST": {}},
                    "ui_customization_db_writer": {
                        "NAME": "posthog_p_s1_ui_customization",
                        "TEST": {"MIGRATE": False},
                    },
                    "ui_customization_db_reader": {
                        "NAME": "posthog_p_s1_ui_customization",
                        "TEST": {"MIRROR": "ui_customization_db_writer"},
                    },
                    "other_db": {"NAME": "other", "TEST": {"NAME": "test_other"}},
                    "unregistered_db_writer": {
                        "NAME": "posthog_p_s1_unregistered",
                        "TEST": {"NAME": "test_posthog_p_s1_unregistered"},
                    },
                },
                "test_posthog_p_s1_ui_customization",
                "test_other",
                "test_posthog_p_s1_unregistered",
            ),
            (
                "recording standalone PGDATABASE with gw suffix",
                {
                    "default": {"NAME": "posthog_p_s1_gw2"},
                    "ui_customization_db_writer": {
                        "NAME": "posthog_p_s1_gw2_ui_customization",
                        "TEST": {"MIGRATE": False},
                    },
                    "ui_customization_db_reader": {
                        "NAME": "posthog_p_s1_gw2_ui_customization",
                        "TEST": {"MIRROR": "ui_customization_db_writer"},
                    },
                    "other_db": {"NAME": "other"},
                    "unregistered_db_writer": {
                        "NAME": "posthog_p_s1_gw2_unregistered",
                        "TEST": {"NAME": "test_posthog_p_s1_gw2_unregistered"},
                    },
                },
                "test_posthog_p_s1_gw2_ui_customization",
                None,
                "test_posthog_p_s1_gw2_unregistered",
            ),
        ]
        for label, databases, expected_product, expected_other, expected_unregistered in cases:
            with self.subTest(label=label):
                updated_first = plugin.normalize_product_test_db_names(databases, ["ui_customization"])
                updated_second = plugin.normalize_product_test_db_names(databases, ["ui_customization"])
                self.assertEqual(["ui_customization_db_writer", "ui_customization_db_reader"], updated_first)
                self.assertEqual(updated_first, updated_second)
                self.assertEqual(expected_product, databases["ui_customization_db_writer"]["TEST"]["NAME"])
                self.assertEqual(expected_product, databases["ui_customization_db_reader"]["TEST"]["NAME"])
                self.assertEqual(
                    "ui_customization_db_writer",
                    databases["ui_customization_db_reader"]["TEST"]["MIRROR"],
                )
                self.assertEqual(False, databases["ui_customization_db_writer"]["TEST"]["MIGRATE"])
                self.assertEqual(expected_other, databases["other_db"].get("TEST", {}).get("NAME"))
                self.assertEqual(expected_unregistered, databases["unregistered_db_writer"]["TEST"]["NAME"])

    def test_django_db_modify_db_settings_hook_normalizes_product_db_names(self) -> None:
        databases = {
            "default": {"NAME": "posthog_p_s1", "TEST": {"NAME": "test_posthog_p_s1_gw1"}},
            "ui_customization_db_writer": {
                "NAME": "posthog_p_s1_ui_customization",
                "TEST": {"NAME": "test_posthog_p_s1_ui_customization_gw1", "MIGRATE": False},
            },
            "ui_customization_db_reader": {
                "NAME": "posthog_p_s1_ui_customization",
                "TEST": {
                    "NAME": "test_posthog_p_s1_ui_customization_gw1",
                    "MIRROR": "ui_customization_db_writer",
                },
            },
        }
        django_mod = ModuleType("django")
        conf_mod = ModuleType("django.conf")
        conf_mod.settings = SimpleNamespace(configured=True, DATABASES=databases, BASE_DIR="/repo")
        django_mod.conf = conf_mod
        route_mod = ModuleType("posthog.product_db_config")
        route_mod.load_product_db_routes = lambda _base_dir: (SimpleNamespace(database="ui_customization"),)
        posthog_mod = ModuleType("posthog")
        posthog_mod.product_db_config = route_mod

        fixturedef = SimpleNamespace(argname="django_db_modify_db_settings")
        outcome = SimpleNamespace(excinfo=None)
        with patch.dict(
            sys.modules,
            {
                "django": django_mod,
                "django.conf": conf_mod,
                "posthog": posthog_mod,
                "posthog.product_db_config": route_mod,
            },
        ):
            gen = plugin.pytest_fixture_setup(fixturedef, None)
            next(gen)
            with self.assertRaises(StopIteration):
                gen.send(outcome)

        expected = "test_posthog_p_s1_gw1_ui_customization"
        self.assertEqual(expected, databases["ui_customization_db_writer"]["TEST"]["NAME"])
        self.assertEqual(expected, databases["ui_customization_db_reader"]["TEST"]["NAME"])

    def test_returns_quietly_when_django_not_installed_or_unconfigured(self) -> None:
        with patch.dict(sys.modules, {"django": None, "django.conf": None}):
            plugin._normalize_product_test_db_names_via_django()

        django_mod = ModuleType("django")
        conf_mod = ModuleType("django.conf")
        conf_mod.settings = SimpleNamespace(configured=False)
        django_mod.conf = conf_mod
        with patch.dict(sys.modules, {"django": django_mod, "django.conf": conf_mod}):
            plugin._normalize_product_test_db_names_via_django()

    def test_raises_loudly_when_django_configured_and_routes_import_fails(self) -> None:
        django_mod = ModuleType("django")
        conf_mod = ModuleType("django.conf")
        conf_mod.settings = SimpleNamespace(configured=True, DATABASES={}, BASE_DIR="/repo")
        django_mod.conf = conf_mod
        with patch.dict(
            sys.modules,
            {
                "django": django_mod,
                "django.conf": conf_mod,
                "posthog": None,
                "posthog.product_db_config": None,
            },
        ):
            with self.assertRaises(ModuleNotFoundError):
                plugin._normalize_product_test_db_names_via_django()


if __name__ == "__main__":
    unittest.main()

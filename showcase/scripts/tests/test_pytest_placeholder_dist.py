"""Unit tests for private placeholder frontend/dist isolation in pytest runs."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = _REPO_ROOT / "showcase" / "scripts"
_PLUGINS_DIR = _REPO_ROOT / "showcase" / "pytest_plugins"

_RSP_SPEC = importlib.util.spec_from_file_location(
    "run_sharded_pytest_placeholder_dist_test",
    _SCRIPTS_DIR / "run_sharded_pytest.py",
)
assert _RSP_SPEC and _RSP_SPEC.loader
_RSP = importlib.util.module_from_spec(_RSP_SPEC)
sys.modules[_RSP_SPEC.name] = _RSP
_RSP_SPEC.loader.exec_module(_RSP)


class PlaceholderDistRunnerTests(unittest.TestCase):
    def test_ensure_needed_files_populates_private_dir_and_leaves_frontend_dist_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "share").mkdir()
            good = b"good-geoip"
            (root / "share" / "GeoLite2-City.mmdb").write_bytes(good)
            import hashlib

            sha = hashlib.sha256(good).hexdigest()
            placeholder = root / ".enact" / "state" / "pytest-frontend-dist"
            placeholder.mkdir(parents=True)
            (placeholder / "stable-chunks-manifest.json").write_text("{}")

            _RSP.ensure_needed_files(root, {"ENACT_GEOIP_SHA256": sha})

            self.assertFalse((root / "frontend" / "dist").exists())
            for page in ("index.html", "layout.html", "exporter.html"):
                self.assertEqual((placeholder / page).read_text(), "")
            self.assertFalse((placeholder / "stable-chunks-manifest.json").exists())

    def test_configure_placeholder_dist_env_respects_custom_settings_and_override(self) -> None:
        root = Path("/tmp/fake-posthog")

        env_default: dict[str, str] = {}
        dist = _RSP.configure_placeholder_dist_env(root, env_default)
        self.assertEqual(dist, root / ".enact" / "state" / "pytest-frontend-dist")
        self.assertEqual(env_default["ENACT_PYTEST_FRONTEND_DIST"], str(dist))
        self.assertEqual(env_default["DJANGO_SETTINGS_MODULE"], "pytest_placeholder_dist_settings")

        env_posthog = {"DJANGO_SETTINGS_MODULE": "posthog.settings"}
        _RSP.configure_placeholder_dist_env(root, env_posthog)
        self.assertEqual(env_posthog["DJANGO_SETTINGS_MODULE"], "pytest_placeholder_dist_settings")

        env_custom = {
            "DJANGO_SETTINGS_MODULE": "posthog.settings.connector_gateway",
            "ENACT_PYTEST_FRONTEND_DIST": "/tmp/custom-placeholder-dist",
        }
        dist_custom = _RSP.configure_placeholder_dist_env(root, env_custom)
        self.assertEqual(dist_custom, Path("/tmp/custom-placeholder-dist"))
        self.assertEqual(env_custom["ENACT_PYTEST_FRONTEND_DIST"], "/tmp/custom-placeholder-dist")
        self.assertEqual(env_custom["DJANGO_SETTINGS_MODULE"], "posthog.settings.connector_gateway")

    def test_provision_worker_databases_strips_placeholder_dist_settings_only(self) -> None:
        root = Path("/tmp/fake-posthog")
        seen_envs: list[dict[str, str]] = []

        def fake_runner(cmd: list[str], _cwd: Path, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
            seen_envs.append(dict(env))
            out_json = Path(cmd[cmd.index("--provision-db") + 1])
            out_json.write_text(json.dumps({"ENACT_WORKER_ID": "w1"}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        env_placeholder = {"DJANGO_SETTINGS_MODULE": _RSP.PYTEST_PLACEHOLDER_DIST_SETTINGS}
        worker_id = _RSP.provision_worker_databases(root, env_placeholder, "1", provision_runner=fake_runner)
        self.assertEqual(worker_id, "w1")
        self.assertNotIn("DJANGO_SETTINGS_MODULE", seen_envs[0])
        self.assertEqual(env_placeholder["DJANGO_SETTINGS_MODULE"], _RSP.PYTEST_PLACEHOLDER_DIST_SETTINGS)

        env_custom = {"DJANGO_SETTINGS_MODULE": "posthog.settings.connector_gateway"}
        _RSP.provision_worker_databases(root, env_custom, "1", provision_runner=fake_runner)
        self.assertEqual(seen_envs[1]["DJANGO_SETTINGS_MODULE"], "posthog.settings.connector_gateway")
        self.assertEqual(env_custom["DJANGO_SETTINGS_MODULE"], "posthog.settings.connector_gateway")

    def test_provision_xdist_databases_strips_placeholder_dist_settings_only(self) -> None:
        root = Path("/tmp/fake-posthog")
        seen_envs: list[dict[str, str]] = []

        def fake_runner(cmd: list[str], _cwd: Path, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
            seen_envs.append(dict(env))
            out_json = Path(cmd[cmd.index("--provision-xdist-db") + 1])
            out_json.write_text(json.dumps({"ENACT_WORKER_ID": "w2"}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        env_placeholder = {"DJANGO_SETTINGS_MODULE": _RSP.PYTEST_PLACEHOLDER_DIST_SETTINGS}
        worker_id = _RSP.provision_xdist_databases(root, env_placeholder, "1", 4, provision_runner=fake_runner)
        self.assertEqual(worker_id, "w2")
        self.assertNotIn("DJANGO_SETTINGS_MODULE", seen_envs[0])
        self.assertEqual(env_placeholder["DJANGO_SETTINGS_MODULE"], _RSP.PYTEST_PLACEHOLDER_DIST_SETTINGS)

        env_custom = {"DJANGO_SETTINGS_MODULE": "posthog.settings.connector_gateway"}
        _RSP.provision_xdist_databases(root, env_custom, "1", 4, provision_runner=fake_runner)
        self.assertEqual(seen_envs[1]["DJANGO_SETTINGS_MODULE"], "posthog.settings.connector_gateway")
        self.assertEqual(env_custom["DJANGO_SETTINGS_MODULE"], "posthog.settings.connector_gateway")


class PlaceholderDistSettingsShimTests(unittest.TestCase):
    def test_shim_redirects_dirs_and_stable_chunks_while_preserving_override_settings(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "repo"
            override_base = Path(d) / "override"
            placeholder = root / ".enact" / "state" / "pytest-frontend-dist"
            real_dist = root / "frontend" / "dist"
            override_dist = override_base / "frontend" / "dist"
            placeholder.mkdir(parents=True)
            real_dist.mkdir(parents=True)
            override_dist.mkdir(parents=True)

            (real_dist / "stable-chunks-manifest.json").write_text(json.dumps({"from": "repo"}))
            (override_dist / "stable-chunks-manifest.json").write_text(json.dumps({"from": "override"}))

            django_mod = types.ModuleType("django")
            django_conf = types.ModuleType("django.conf")
            fake_settings = types.SimpleNamespace(BASE_DIR=str(root), DEBUG=True, TEST=True)
            django_conf.settings = fake_settings  # type: ignore[attr-defined]

            posthog_mod = types.ModuleType("posthog")
            posthog_settings = types.ModuleType("posthog.settings")
            posthog_settings.BASE_DIR = str(root)  # type: ignore[attr-defined]
            posthog_settings.DEBUG = True  # type: ignore[attr-defined]
            posthog_settings.TEST = True  # type: ignore[attr-defined]
            posthog_settings.TEMPLATES = [  # type: ignore[attr-defined]
                {"DIRS": [os.path.join(str(root), "frontend/dist"), os.path.join(str(root), "posthog/templates")]}
            ]
            posthog_settings.STATICFILES_DIRS = [  # type: ignore[attr-defined]
                os.path.join(str(root), "frontend/dist"),
                os.path.join(str(root), "frontend/public"),
            ]

            stable_chunks_mod = types.ModuleType("posthog.stable_chunks")
            stable_chunks_mod.StableChunks = object  # type: ignore[attr-defined]

            def read_manifest(path: str) -> dict[str, str] | None:
                p = Path(path)
                if not p.is_file():
                    return None
                return json.loads(p.read_text())

            @lru_cache(maxsize=1)
            def orig_resolve() -> dict[str, str] | None:
                if fake_settings.DEBUG and not fake_settings.TEST:
                    return None
                return read_manifest(os.path.join(fake_settings.BASE_DIR, "frontend", "dist", "stable-chunks-manifest.json"))

            stable_chunks_mod.read_stable_chunks_manifest = read_manifest  # type: ignore[attr-defined]
            stable_chunks_mod._resolve_stable_chunks = orig_resolve  # type: ignore[attr-defined]

            mod_names = (
                "django",
                "django.conf",
                "posthog",
                "posthog.settings",
                "posthog.stable_chunks",
                "pytest_placeholder_dist_settings",
            )
            saved_modules = {name: sys.modules.get(name) for name in mod_names}
            saved_env = os.environ.get("ENACT_PYTEST_FRONTEND_DIST")
            added_path = str(_PLUGINS_DIR)
            sys.path.insert(0, added_path)
            try:
                sys.modules["django"] = django_mod
                sys.modules["django.conf"] = django_conf
                sys.modules["posthog"] = posthog_mod
                sys.modules["posthog.settings"] = posthog_settings
                sys.modules["posthog.stable_chunks"] = stable_chunks_mod
                sys.modules.pop("pytest_placeholder_dist_settings", None)
                os.environ["ENACT_PYTEST_FRONTEND_DIST"] = str(placeholder)

                shim = importlib.import_module("pytest_placeholder_dist_settings")

                self.assertEqual(
                    shim.TEMPLATES[0]["DIRS"],
                    [str(placeholder), os.path.join(str(root), "posthog/templates")],
                )
                self.assertEqual(
                    shim.STATICFILES_DIRS,
                    [str(placeholder), os.path.join(str(root), "frontend/public")],
                )
                # Source list must not be mutated.
                self.assertEqual(
                    posthog_settings.TEMPLATES[0]["DIRS"][0],
                    os.path.join(str(root), "frontend/dist"),
                )

                resolve_fn = stable_chunks_mod._resolve_stable_chunks
                self.assertTrue(callable(resolve_fn.cache_clear))
                resolve_fn.cache_clear()
                self.assertIsNone(resolve_fn())

                # override_settings(BASE_DIR=override_base) reads override/frontend/dist.
                fake_settings.BASE_DIR = str(override_base)
                resolve_fn.cache_clear()
                self.assertEqual(resolve_fn(), {"from": "override"})

                # Vite dev server semantics remain intact.
                fake_settings.DEBUG = True
                fake_settings.TEST = False
                resolve_fn.cache_clear()
                self.assertIsNone(resolve_fn())
            finally:
                if sys.path and sys.path[0] == added_path:
                    sys.path.pop(0)
                if saved_env is None:
                    os.environ.pop("ENACT_PYTEST_FRONTEND_DIST", None)
                else:
                    os.environ["ENACT_PYTEST_FRONTEND_DIST"] = saved_env
                for name, mod in saved_modules.items():
                    if mod is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = mod


if __name__ == "__main__":
    unittest.main()

"""Unit tests for Board 358 PostHog E2E overlay-only egress block."""

from __future__ import annotations

import hashlib
import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

OVERLAY_DIR = Path(__file__).resolve().parents[3]
E2E_DIR = OVERLAY_DIR / ".enact" / "e2e"
RUN_E2E_SH = OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh"
PW_CONFIG = OVERLAY_DIR / "showcase" / "playwright.enact.config.ts"

if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))
import live_posthog as lp  # noqa: E402


class TestE2EEgressBlock(unittest.TestCase):
    def _import_shim_with_mock_sdk(self) -> tuple[list[tuple[tuple, dict]], types.ModuleType]:
        """Import e2e_staticfiles_settings with mocked posthoganalytics.Client and posthog.settings."""
        client_calls: list[tuple[tuple, dict]] = []
        fake_sdk = types.ModuleType("posthoganalytics")
        fake_sdk.host = None  # type: ignore[attr-defined]
        fake_sdk.api_key = None  # type: ignore[attr-defined]
        fake_sdk.disabled = False  # type: ignore[attr-defined]

        def fake_client(*args, **kwargs):
            client_calls.append((args, kwargs))
            return mock.MagicMock()

        fake_sdk.Client = fake_client  # type: ignore[attr-defined]

        # Simulate Django/management command/worker initializing the SDK client inside posthog.settings import.
        fake_posthog = types.ModuleType("posthog")
        fake_posthog.__path__ = []  # type: ignore[attr-defined]
        fake_settings = types.ModuleType("posthog.settings")
        fake_settings.STORAGES = {"default": {"BACKEND": "dummy"}}  # type: ignore[attr-defined]
        fake_sdk.Client(api_key="precheck-ignored")  # ensure list resets below
        client_calls.clear()

        def _exec_settings(mod: types.ModuleType) -> None:
            mod.STORAGES = {"default": {"BACKEND": "dummy"}}  # type: ignore[attr-defined]
            # First Client() call observes whatever posthoganalytics.host the shim set before import.
            fake_sdk.Client(api_key="phc_test", host=fake_sdk.host)  # type: ignore[attr-defined]

        orig_exec = _exec_settings

        class _FakeSettingsLoader:
            @staticmethod
            def create_module(spec):
                return fake_settings

            @staticmethod
            def exec_module(mod):
                orig_exec(mod)

        saved_modules = {
            k: sys.modules.get(k)
            for k in ("posthoganalytics", "posthog", "posthog.settings", "e2e_staticfiles_settings")
        }
        e2e_path = str(E2E_DIR)
        added_path = e2e_path not in sys.path
        if added_path:
            sys.path.insert(0, e2e_path)
        try:
            sys.modules["posthoganalytics"] = fake_sdk
            sys.modules["posthog"] = fake_posthog
            sys.modules.pop("posthog.settings", None)
            sys.modules.pop("e2e_staticfiles_settings", None)

            # Intercept import of posthog.settings via MetaPathFinder so exec_module runs at exact import point.
            class _Finder:
                @staticmethod
                def find_spec(fullname, path, target=None):
                    if fullname == "posthog.settings":
                        return importlib.machinery.ModuleSpec(fullname, _FakeSettingsLoader())
                    return None

            finder = _Finder()
            sys.meta_path.insert(0, finder)
            try:
                shim = importlib.import_module("e2e_staticfiles_settings")
            finally:
                sys.meta_path.remove(finder)
            return client_calls, shim
        finally:
            if added_path and e2e_path in sys.path:
                sys.path.remove(e2e_path)
            for k, v in saved_modules.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_shim_sets_loopback_host_before_first_client_init_management_and_worker(self) -> None:
        # Both management-command and worker processes inherit DJANGO_SETTINGS_MODULE=e2e_staticfiles_settings.
        for _role in ("management_command", "worker"):
            calls, shim = self._import_shim_with_mock_sdk()
            self.assertGreaterEqual(len(calls), 1, f"expected at least one Client() call for {_role}")
            first_host = calls[0][1].get("host")
            self.assertEqual(first_host, "http://127.0.0.1:9")
            self.assertEqual(shim.STORAGES["staticfiles"]["BACKEND"], "django.contrib.staticfiles.storage.StaticFilesStorage")

    def test_run_e2e_blocks_smtp_and_proxy_without_touching_geoip(self) -> None:
        text = RUN_E2E_SH.read_text()
        self.assertNotIn("email.test.posthog.net", text)
        self.assertIn("EMAIL_HOST=127.0.0.1 EMAIL_PORT=9", text)
        self.assertIn("HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9", text)
        self.assertIn("NO_PROXY=127.0.0.1,localhost,::1", text)
        # Ensure live_ensure_geoip and live_ensure_tiktoken never receive live_run.
        self.assertIn('live_ensure_geoip "$root" &', text)
        self.assertIn('live_ensure_tiktoken "$root" &', text)
        self.assertIn('TIKTOKEN_CACHE_DIR="$root/.enact/state/tiktoken-cache"', text)
        self.assertIn("posthog/ph_client.py::get_client", text)
        # Ensure Node egress guard covers both Node services (ingestion_common_env) and Playwright.
        self.assertEqual(text.count("--require $root/.enact/vitest/node_egress_guard.cjs"), 2)

    def test_ensure_tiktoken_retries_transient_download_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            cache_dir = root / ".enact" / "state" / "tiktoken-cache"
            payload = b"ok-payload"
            blob = ("o200k_base", "https://example.invalid/o200k", "fb374d41", hashlib.sha256(payload).hexdigest())
            attempts = 0
            sleeps: list[float] = []

            def _flaky_fetch(_url: str) -> bytes:
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise TimeoutError("transient timeout")
                return payload

            with (
                mock.patch.object(lp, "PINNED_TIKTOKEN_BLOBS", (blob,)),
                mock.patch.object(Path, "home", return_value=Path(tmp) / "empty-home"),
            ):
                lp.ensure_tiktoken(
                    root,
                    env={"TIKTOKEN_CACHE_DIR": str(cache_dir), "CARGO_HOME": str(Path(tmp) / "no-cargo")},
                    opener=_flaky_fetch,
                    sleep_fn=sleeps.append,
                )
            self.assertEqual(attempts, 3)
            self.assertEqual(sleeps, [1.0, 2.0])
            self.assertEqual((cache_dir / blob[2]).read_bytes(), payload)

    def test_ensure_tiktoken_reuses_verified_local_cargo_assets_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            cache_dir = root / ".enact" / "state" / "tiktoken-cache"
            cargo_home = Path(tmp) / "cargo"
            assets_dir = cargo_home / "registry" / "src" / "index.crates.io-test" / "tiktoken-rs-0.7.0" / "assets"
            assets_dir.mkdir(parents=True)
            fake_blobs = {}
            for name, url, cache_key, _orig_sha in lp.PINNED_TIKTOKEN_BLOBS:
                payload = f"payload-{name}".encode()
                (assets_dir / f"{name}.tiktoken").write_bytes(payload)
                fake_blobs[name] = (name, url, cache_key, hashlib.sha256(payload).hexdigest())

            def _forbid_network(url: str) -> bytes:
                raise AssertionError(f"unexpected network fetch: {url}")

            with (
                mock.patch.object(lp, "PINNED_TIKTOKEN_BLOBS", tuple(fake_blobs.values())),
                mock.patch.object(Path, "home", return_value=Path(tmp) / "empty-home"),
            ):
                out = lp.ensure_tiktoken(
                    root,
                    env={"TIKTOKEN_CACHE_DIR": str(cache_dir), "CARGO_HOME": str(cargo_home)},
                    opener=_forbid_network,
                )
            self.assertEqual(out, cache_dir)
            for name, _url, cache_key, expected_sha in fake_blobs.values():
                dest = cache_dir / cache_key
                self.assertTrue(dest.is_file(), f"missing cache file for {name}: {cache_key}")
                self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), expected_sha)

    def test_ensure_tiktoken_rejects_tampered_download_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            cache_dir = root / ".enact" / "state" / "tiktoken-cache"
            bad_blobs = (lp.PINNED_TIKTOKEN_BLOBS[0],)
            with (
                mock.patch.object(lp, "PINNED_TIKTOKEN_BLOBS", bad_blobs),
                mock.patch.object(Path, "home", return_value=Path(tmp) / "empty-home"),
            ):
                with self.assertRaisesRegex(RuntimeError, "failed pin verification"):
                    lp.ensure_tiktoken(
                        root,
                        env={"TIKTOKEN_CACHE_DIR": str(cache_dir), "CARGO_HOME": str(Path(tmp) / "no-cargo")},
                        opener=lambda _url: b"corrupted-bytes",
                    )
            self.assertFalse((cache_dir / bad_blobs[0][2]).exists())

    def test_playwright_config_blocks_non_loopback_hosts(self) -> None:
        text = PW_CONFIG.read_text()
        self.assertIn("--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE localhost , EXCLUDE 127.0.0.1", text)
        self.assertEqual(text.count("use: isolatedProjectUse,"), 2)


if __name__ == "__main__":
    unittest.main()

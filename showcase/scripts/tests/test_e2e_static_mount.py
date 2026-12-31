"""Unit tests for Board 357 default-on Granian static mount and retry logging."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
RUN_E2E_SH = OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh"


def _extract_fn(text: str, name: str) -> str:
    start = text.index(f"{name}() {{")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


class TestE2EStaticMount(unittest.TestCase):
    def setUp(self) -> None:
        self.text = RUN_E2E_SH.read_text(encoding="utf-8")
        self.fn_src = _extract_fn(self.text, "e2e_maybe_enable_static_mount")
        self.retry_fn_src = _extract_fn(self.text, "e2e_log_retried_tests")

    def _run_mount_fn(
        self,
        cwd: Path,
        results: Path,
        *,
        enabled: str | None,
        live_recording: str,
        require_mount: str | None = None,
        create_static: bool = True,
        dangling_symlink: bool = False,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        if create_static:
            src_real = cwd / "assets"
            src_real.mkdir(parents=True, exist_ok=True)
            (src_real / "app.js").write_text("console.log('ok');\n", encoding="utf-8")
            static_dir = cwd / "staticfiles"
            static_dir.mkdir(exist_ok=True)
            link = static_dir / "app.js"
            if not link.exists() and not link.is_symlink():
                link.symlink_to(src_real / "app.js")
            if dangling_symlink:
                broken = static_dir / "broken.js"
                if not broken.is_symlink():
                    broken.symlink_to(cwd / "does-not-exist.js")
        env = os.environ.copy()
        env.pop("ENACT_E2E_STATIC_MOUNT", None)
        env.pop("ENACT_E2E_REQUIRE_STATIC_MOUNT", None)
        if enabled is not None:
            env["ENACT_E2E_STATIC_MOUNT"] = enabled
        if require_mount is not None:
            env["ENACT_E2E_REQUIRE_STATIC_MOUNT"] = require_mount
        script = (
            "set -euo pipefail\n"
            f'results="{results}"\n'
            f'live_recording="{live_recording}"\n'
            "live_run=()\n"
            + self.fn_src
            + "\ne2e_maybe_enable_static_mount\n"
            'printf "%s\\n" "${live_run[@]+"${live_run[@]}"}"\n'
        )
        return subprocess.run(
            ["bash", "-c", script],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            check=check,
        )

    def test_default_on_and_explicit_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            res_off = self._run_mount_fn(root, results, enabled="0", live_recording="")
            self.assertEqual(res_off.stdout.strip(), "")
            self.assertFalse((results / "static-mount").exists())

            res_on = self._run_mount_fn(root, results, enabled=None, live_recording="")
            staged = results / "static-mount" / "app.js"
            self.assertTrue(staged.is_file())
            self.assertFalse(staged.is_symlink())
            self.assertEqual(staged.read_text(encoding="utf-8"), "console.log('ok');\n")
            self.assertFalse((results / "static-mount-tmp").exists())
            self.assertIn("GRANIAN_STATIC_PATH_ROUTE=/static", res_on.stdout)
            self.assertIn(f"GRANIAN_STATIC_PATH_MOUNT={results / 'static-mount'}", res_on.stdout)
            self.assertIn("GRANIAN_STATIC_PATH_EXPIRES=3600", res_on.stdout)
            self.assertIn("run_e2e_tests: static-mount staged (", res_on.stderr)
            self.assertIn("linked=1 copied=0 copied_bytes=0", res_on.stderr)

    def test_recorded_run_disables_mount_for_default_and_explicit_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            for val in (None, "1"):
                res = self._run_mount_fn(root, results, enabled=val, live_recording="1")
                self.assertEqual(res.stdout.strip(), "")
                self.assertFalse((results / "static-mount").exists())

    def test_opt_in_unrecorded_stages_regular_files_and_sets_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            res = self._run_mount_fn(root, results, enabled="1", live_recording="")
            staged = results / "static-mount" / "app.js"
            self.assertTrue(staged.is_file())
            self.assertFalse(staged.is_symlink())
            self.assertEqual(staged.read_text(encoding="utf-8"), "console.log('ok');\n")
            self.assertFalse((results / "static-mount-tmp").exists())
            self.assertIn("GRANIAN_STATIC_PATH_ROUTE=/static", res.stdout)
            self.assertIn(f"GRANIAN_STATIC_PATH_MOUNT={results / 'static-mount'}", res.stdout)
            self.assertIn("GRANIAN_STATIC_PATH_EXPIRES=3600", res.stdout)
            self.assertIn("run_e2e_tests: static-mount staged (", res.stderr)
            self.assertIn("linked=1 copied=0 copied_bytes=0", res.stderr)

    def test_staging_failure_logs_reason_and_falls_back_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            res = self._run_mount_fn(
                root, results, enabled="1", live_recording="", dangling_symlink=True
            )
            self.assertEqual(res.stdout.strip(), "")
            self.assertFalse((results / "static-mount").exists())
            self.assertFalse((results / "static-mount-tmp").exists())
            self.assertIn("broken static symlink", res.stderr)
            self.assertIn("falling back to WhiteNoise", res.stderr)

    def test_required_mount_exits_nonzero_on_staging_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            res = self._run_mount_fn(
                root,
                results,
                enabled="1",
                live_recording="",
                dangling_symlink=True,
                require_mount="1",
                check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("static-mount staging failed (required):", res.stderr)
            self.assertIn("broken static symlink", res.stderr)

    def test_exdev_and_eperm_copy_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_real = root / "assets"
            src_real.mkdir(parents=True)
            (src_real / "a.js").write_text("a", encoding="utf-8")
            (src_real / "b.js").write_text("bb", encoding="utf-8")
            (src_real / "c.js").write_text("ccc", encoding="utf-8")
            static_dir = root / "staticfiles"
            static_dir.mkdir()
            for name in ("a.js", "b.js", "c.js"):
                (static_dir / name).symlink_to(src_real / name)
            results = root / ".enact" / "state" / "e2e" / "shard-1"
            # Wrap os.link via sitecustomize to simulate EXDEV on b.js and EPERM on c.js.
            stub_dir = root / "stub"
            stub_dir.mkdir()
            (stub_dir / "sitecustomize.py").write_text(
                "import errno, os\n"
                "_orig = os.link\n"
                "def _wrapped(src, dst, *a, **kw):\n"
                "    if dst.endswith('/b.js'): raise OSError(errno.EXDEV, 'cross-device')\n"
                "    if dst.endswith('/c.js'): raise OSError(errno.EPERM, 'protected hardlink')\n"
                "    return _orig(src, dst, *a, **kw)\n"
                "os.link = _wrapped\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["ENACT_E2E_STATIC_MOUNT"] = "1"
            env["PYTHONPATH"] = str(stub_dir)
            script = (
                "set -euo pipefail\n"
                f'results="{results}"\n'
                'live_recording=""\n'
                "live_run=()\n"
                + self.fn_src
                + "\ne2e_maybe_enable_static_mount\n"
                'printf "%s\\n" "${live_run[@]+"${live_run[@]}"}"\n'
            )
            res = subprocess.run(
                ["bash", "-c", script], cwd=root, env=env, text=True, capture_output=True, check=True
            )
            self.assertIn("linked=1 copied=2 copied_bytes=5", res.stderr)
            for name, body in (("a.js", "a"), ("b.js", "bb"), ("c.js", "ccc")):
                p = results / "static-mount" / name
                self.assertTrue(p.is_file() and not p.is_symlink())
                self.assertEqual(p.read_text(encoding="utf-8"), body)

    def test_retry_default_is_three_and_retried_tests_are_logged_by_name(self) -> None:
        self.assertIn('local pw_retries="${PLAYWRIGHT_RETRIES:-3}"', self.text)
        with tempfile.TemporaryDirectory() as tmp:
            pw_log = Path(tmp) / "pw.log"
            pw_log.write_text(
                "  ✓   5 [chromium] › playwright/e2e/auth.spec.ts:113:9 › Auth › Redirect to a saved insight after login (retry #1) (5.7s)\n"
                "  ✓   6 [chromium-products] › products/surveys/frontend/e2e/crud.spec.ts:27:9 › CRUD Survey › rating (retry #2) (4.1s)\n"
                "  ✓   7 [chromium] › playwright/e2e/login.spec.ts:10:5 › Login › works (2.0s)\n",
                encoding="utf-8",
            )
            script = f'set -euo pipefail\n{self.retry_fn_src}\ne2e_log_retried_tests "{pw_log}"\n'
            res = subprocess.run(["bash", "-c", script], text=True, capture_output=True, check=True)
            self.assertIn(
                "e2e_run: retried test: playwright/e2e/auth.spec.ts:113:9 › Auth › Redirect to a saved insight after login (retry #1)",
                res.stderr,
            )
            self.assertIn(
                "e2e_run: retried test: products/surveys/frontend/e2e/crud.spec.ts:27:9 › CRUD Survey › rating (retry #2)",
                res.stderr,
            )
            self.assertNotIn("login.spec.ts", res.stderr)


if __name__ == "__main__":
    unittest.main()

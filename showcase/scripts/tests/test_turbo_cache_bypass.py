"""Regression guards for U56: PostHog build helpers bypass Turborepo's task cache."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = OVERLAY_DIR / "showcase" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import native_addon_cache  # noqa: E402


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class TurboCacheBypassTest(unittest.TestCase):
    def test_build_scripts_invoke_pnpm_directly_and_avoid_stale_turbo_cache(self) -> None:
        for script_name, expected_cmd in (
            ("build_hogvm.sh", "pnpm --filter=@posthog/hogvm build"),
            ("build_quill.sh", "pnpm -r --filter=@posthog/quill"),
            ("build_plugin_transpiler.sh", "pnpm --filter=@posthog/plugin-transpiler build"),
            ("build_replay_headless.sh", "pnpm --filter=@posthog/replay-headless build"),
        ):
            text = (SCRIPTS_DIR / script_name).read_text(encoding="utf-8")
            self.assertIn(expected_cmd, text, script_name)
            self.assertIn(f"showcase/scripts/{script_name}", text, script_name)
            self.assertNotIn("bin/turbo", text, f"{script_name} must not call bin/turbo")

        e2e_text = (SCRIPTS_DIR / "build_e2e.sh").read_text(encoding="utf-8")
        self.assertIn("showcase/scripts/build_plugin_transpiler.sh", e2e_text)
        self.assertIn("pnpm --filter=@posthog/nodejs build", e2e_text)
        self.assertIn("showcase/scripts/build_e2e.sh", e2e_text)
        # Only the no-native_addon_cache fallback may call bin/turbo, and it must pass --force.
        for line in e2e_text.splitlines():
            if "bin/turbo" in line:
                self.assertIn("--force", line)

    def test_build_quill_stale_key_guard_drops_key_when_any_subpackage_dist_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "showcase" / "scripts").mkdir(parents=True)
            shutil.copy2(SCRIPTS_DIR / "build_quill.sh", root / "showcase" / "scripts" / "build_quill.sh")
            _write_exec(
                root / "showcase" / "scripts" / "build_once.sh",
                "#!/usr/bin/env bash\n"
                'if [ -f packages/quill/packages/quill/dist/.enact-build-key ]; then echo KEPT; else echo DROPPED; fi\n',
            )
            pkgs = ("quill", "tokens", "primitives", "components", "charts", "blocks")

            def seed() -> None:
                for pkg in pkgs:
                    (root / "packages" / "quill" / "packages" / pkg / "dist").mkdir(parents=True, exist_ok=True)
                (root / "packages" / "quill" / "packages" / "quill" / "dist" / ".enact-build-key").write_text("ok")

            seed()
            keep = subprocess.run(
                ["bash", "showcase/scripts/build_quill.sh"], cwd=root, capture_output=True, text=True, check=True
            )
            self.assertEqual(keep.stdout.strip(), "KEPT")

            for missing in pkgs:
                seed()
                shutil.rmtree(root / "packages" / "quill" / "packages" / missing / "dist")
                drop = subprocess.run(
                    ["bash", "showcase/scripts/build_quill.sh"], cwd=root, capture_output=True, text=True, check=True
                )
                self.assertEqual(drop.stdout.strip(), "DROPPED", f"missing={missing}")

    def test_native_addon_cache_build_bypasses_bin_turbo_even_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "rust" / "replay-anonymizer-node"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text('{"name": "@posthog/replay-anonymizer"}\n', encoding="utf-8")
            _write_exec(
                root / "bin" / "turbo",
                "#!/usr/bin/env bash\necho 'bin/turbo must not be invoked' >&2\nexit 99\n",
            )
            log_file = root / "pnpm.log"
            fake_bin = root / "fake-bin"
            _write_exec(
                fake_bin / "pnpm",
                f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(log_file)!r}\n",
            )
            orig_path = native_addon_cache.os.environ.get("PATH", "")
            native_addon_cache.os.environ["PATH"] = f"{fake_bin}:{orig_path}"
            try:
                native_addon_cache.build_addon_via_cargo(
                    root, pkg, native_addon_cache.ADDONS["replay-anonymizer-node"]
                )
            finally:
                native_addon_cache.os.environ["PATH"] = orig_path

            self.assertEqual(log_file.read_text(encoding="utf-8").strip(), "--filter=@posthog/replay-anonymizer build")


if __name__ == "__main__":
    unittest.main()

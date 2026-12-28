import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
BUILD_HOGVM = OVERLAY_DIR / "showcase" / "scripts" / "build_hogvm.sh"
ENACT_DIR = OVERLAY_DIR / ".enact"


class HogvmBuildTest(unittest.TestCase):
    def test_build_hogvm_stale_key_guard_drops_key_when_any_output_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "showcase" / "scripts").mkdir(parents=True)
            shutil.copy2(BUILD_HOGVM, root / "showcase" / "scripts" / "build_hogvm.sh")
            fake_build_once = root / "showcase" / "scripts" / "build_once.sh"
            fake_build_once.write_text(
                "#!/usr/bin/env bash\n"
                'if [ -f common/hogvm/typescript/dist/.enact-build-key ]; then echo KEPT; else echo DROPPED; fi\n',
                encoding="utf-8",
            )
            fake_build_once.chmod(0o755)
            dist = root / "common" / "hogvm" / "typescript" / "dist"
            dist.mkdir(parents=True)
            required = ("index.js", "module.js", "index.d.ts", "cli.js")
            for name in (*required, ".enact-build-key"):
                (dist / name).write_text("ok", encoding="utf-8")

            p_keep = subprocess.run(
                ["bash", "showcase/scripts/build_hogvm.sh"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(p_keep.stdout.strip(), "KEPT")

            for missing in required:
                for name in (*required, ".enact-build-key"):
                    (dist / name).write_text("ok", encoding="utf-8")
                (dist / missing).unlink()
                p_drop = subprocess.run(
                    ["bash", "showcase/scripts/build_hogvm.sh"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(p_drop.stdout.strip(), "DROPPED", f"missing={missing}")

    def test_comp_hogvm_watch_paths_exclude_python_and_nodejs_suites_need_hogvm_build(self) -> None:
        hogvm_cue = (ENACT_DIR / "comp_hogvm.cue").read_text(encoding="utf-8")
        self.assertNotIn('"common/hogvm/**"', hogvm_cue)
        for required_watch in (
            '"common/hogvm/*"',
            '"common/hogvm/typescript/**"',
            '"common/hogvm/stl/**"',
            '"common/hogvm/__tests__/**"',
        ):
            self.assertIn(required_watch, hogvm_cue)

        base_cue = (ENACT_DIR / "comp_nodejs_base.cue").read_text(encoding="utf-8")
        self.assertIn('depends_on:       ["js-root", "test_db", "hogvm"]', base_cue)
        for cue in sorted(ENACT_DIR.glob("comp_nodejs_*.cue")):
            if cue.name == "comp_nodejs_addons.cue":
                continue
            text = cue.read_text(encoding="utf-8")
            self.assertIn('"hogvm:build"', text, f"{cue.name} must need hogvm:build")


if __name__ == "__main__":
    unittest.main()

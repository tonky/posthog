"""Unit tests for fail-closed staging in showcase/scripts/live_stage_rust.sh."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hermetic import helper_env  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
PACKAGES = ("capture", "personhog-replica", "personhog-router")


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class LiveStageRustTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp(prefix="live-stage-rust-")).resolve()
        self.addCleanup(shutil.rmtree, self.repo)
        (self.repo / "rust").mkdir()
        self.target_dir = self.repo / "rust" / "target"
        (self.target_dir / "debug").mkdir(parents=True)

        scripts = self.repo / "showcase" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(SCRIPTS / "live_stage_rust.sh", scripts / "live_stage_rust.sh")

        _write_exec(
            scripts / "rust_ci_env.sh",
            "rust_no_assertions() {\n"
            "  local f=\"$PWD/target/no-assertions.toml\"\n"
            "  mkdir -p \"${f%/*}\"\n"
            "  printf '[profile.dev.package.capture]\\ndebug-assertions = false\\n' >\"$f\"\n"
            "  echo \"$f\"\n"
            "}\n",
        )
        # Stub mirrors `enact trace cargo-footprint`: when any --built-from root is absent
        # from artifacts.jsonl (or FOOTPRINT_STUB_MODE=empty_seed), it still writes non-empty
        # JSON from the empty seed and exits 0 (just like `resolve_served_inputs` returning None).
        recorders = self.repo / ".enact" / "recorders"
        recorders.mkdir(parents=True)
        _write_exec(
            recorders / "rust_footprint.py",
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "repo = Path(sys.argv[sys.argv.index('--repo') + 1]).resolve()\n"
            "artifacts = Path(sys.argv[sys.argv.index('--artifacts') + 1])\n"
            "recorder = sys.argv[sys.argv.index('--recorder') + 1]\n"
            "out_dir = Path(sys.argv[sys.argv.index('--out') + 1])\n"
            "built_from = [\n"
            "    Path(sys.argv[i + 1]).resolve().relative_to(repo).as_posix()\n"
            "    for i, a in enumerate(sys.argv) if a == '--built-from'\n"
            "]\n"
            "artifact_roots = set()\n"
            "for line in artifacts.read_text(encoding='utf-8').splitlines():\n"
            "    if not line.strip():\n"
            "        continue\n"
            "    msg = json.loads(line)\n"
            "    if msg.get('reason') == 'compiler-artifact' and msg.get('executable'):\n"
            "        src = (msg.get('target') or {}).get('src_path')\n"
            "        if src:\n"
            "            artifact_roots.add(Path(src).resolve().relative_to(repo).as_posix())\n"
            "mode = os.environ.get('FOOTPRINT_STUB_MODE', 'normal')\n"
            "if mode == 'empty_seed' or any(r not in artifact_roots for r in built_from):\n"
            "    payload = {'recorder': recorder, 'shared': {'files': [], 'recorders': []}, 'targets': {}}\n"
            "else:\n"
            "    payload = {'recorder': recorder, 'shared': {'files': built_from, 'recorders': [recorder]}, 'targets': {}}\n"
            "(out_dir / 'seed.json').write_text(json.dumps(payload), encoding='utf-8')\n",
        )

        self.fake_bin = self.repo / "fake-bin"
        self.fake_bin.mkdir()
        metadata = {
            "target_directory": str(self.target_dir),
            "workspace_members": [f"{pkg} 0.1.0 (path+file://{self.repo}/rust/{pkg})" for pkg in PACKAGES],
            "packages": [
                {
                    "id": f"{pkg} 0.1.0 (path+file://{self.repo}/rust/{pkg})",
                    "name": pkg,
                    "targets": [
                        {
                            "name": pkg,
                            "kind": ["bin"],
                            "src_path": str(self.repo / "rust" / pkg / "src" / "main.rs"),
                        }
                    ],
                }
                for pkg in PACKAGES
            ],
        }
        (self.repo / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")

        _write_exec(
            self.fake_bin / "cargo",
            f"#!{sys.executable}\n"
            "import json, os, stat, sys\n"
            "from pathlib import Path\n"
            "repo = Path(os.environ['TEST_REPO']).resolve()\n"
            "sub = sys.argv[1] if len(sys.argv) > 1 else ''\n"
            "if sub == 'metadata':\n"
            "    sys.stdout.write((repo / 'metadata.json').read_text(encoding='utf-8'))\n"
            "    sys.exit(0)\n"
            "if sub == 'build':\n"
            "    mode = os.environ.get('CARGO_STUB_MODE', 'ok')\n"
            "    if mode == 'fail':\n"
            "        sys.stderr.write('simulated cargo build failure\\n')\n"
            "        sys.exit(101)\n"
            "    pkgs = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == '-p']\n"
            "    emit_json = '--message-format' in sys.argv\n"
            "    bin_pkgs = pkgs[:-1] if mode == 'missing_one' else pkgs\n"
            "    json_pkgs = pkgs[:-1] if mode == 'missing_artifact_record' else bin_pkgs\n"
            "    debug_dir = repo / 'rust' / 'target' / 'debug'\n"
            "    debug_dir.mkdir(parents=True, exist_ok=True)\n"
            "    for pkg in bin_pkgs:\n"
            "        p = debug_dir / pkg\n"
            "        p.write_text(f'#!/usr/bin/env bash\\necho {pkg}\\n', encoding='utf-8')\n"
            "        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)\n"
            "    if emit_json:\n"
            "        for pkg in json_pkgs:\n"
            "            msg = {\n"
            "                'reason': 'compiler-artifact',\n"
            "                'package_id': f'{pkg} 0.1.0 (path+file://{repo}/rust/{pkg})',\n"
            "                'target': {\n"
            "                    'kind': ['bin'],\n"
            "                    'name': pkg,\n"
            "                    'src_path': str(repo / 'rust' / pkg / 'src' / 'main.rs'),\n"
            "                },\n"
            "                'profile': {'test': False},\n"
            "                'executable': str(debug_dir / pkg),\n"
            "            }\n"
            "            sys.stdout.write(json.dumps(msg) + '\\n')\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n",
        )

        self.stage_dir = self.repo / ".enact" / "state" / "live-bin" / "e2e"

    def _seed_stale_stage(self) -> Path:
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        for pkg in PACKAGES:
            stale = self.stage_dir / pkg
            stale.write_text("#!/usr/bin/env bash\necho stale\n", encoding="utf-8")
            stale.chmod(0o755)
        (self.stage_dir / "built-from.json").write_text('{"stale":true}\n', encoding="utf-8")
        sibling = self.stage_dir / "hogvm-ts-dist" / ".enact-build-key"
        sibling.parent.mkdir(parents=True, exist_ok=True)
        sibling.write_text("keep-me\n", encoding="utf-8")
        return sibling

    def _run_stage(
        self,
        mode: str,
        *,
        strict_caller: bool = False,
        footprint_mode: str = "normal",
    ) -> subprocess.CompletedProcess[str]:
        env = helper_env()
        env["PATH"] = f"{self.fake_bin}:{env.get('PATH', '')}"
        env["TEST_REPO"] = str(self.repo)
        env["CARGO_STUB_MODE"] = mode
        env["FOOTPRINT_STUB_MODE"] = footprint_mode
        bash_cmd = ["bash"]
        if strict_caller:
            bash_cmd.extend(["-euo", "pipefail"])
        bash_cmd.extend(
            [
                "-c",
                "source showcase/scripts/live_stage_rust.sh && "
                f"live_stage_rust .enact/state/live-bin/e2e {' '.join(PACKAGES)}",
            ]
        )
        return subprocess.run(bash_cmd, cwd=self.repo, env=env, capture_output=True, text=True, check=False)

    def test_cargo_failure_exits_nonzero_and_purges_stale_outputs(self) -> None:
        for strict_caller in (False, True):
            with self.subTest(strict_caller=strict_caller):
                sibling = self._seed_stale_stage()
                res = self._run_stage("fail", strict_caller=strict_caller)
                self.assertNotEqual(res.returncode, 0, res.stderr)
                self.assertFalse((self.stage_dir / "built-from.json").exists())
                for pkg in PACKAGES:
                    self.assertFalse((self.stage_dir / pkg).exists(), f"stale {pkg} survived")
                self.assertTrue(sibling.is_file(), "sibling hogvm-ts-dist should be preserved")

    def test_missing_built_binary_fails_closed_without_publishing_manifest(self) -> None:
        sibling = self._seed_stale_stage()
        res = self._run_stage("missing_one", strict_caller=True)
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.stage_dir / "built-from.json").exists())
        for pkg in PACKAGES:
            self.assertFalse((self.stage_dir / pkg).exists(), f"partial or stale {pkg} survived")
        self.assertTrue(sibling.is_file(), "sibling hogvm-ts-dist should be preserved")

    def test_missing_cargo_artifact_record_with_existing_executable_fails_closed(self) -> None:
        # All 3 executable files exist in rust/target/debug/, cargo exits 0, and
        # cargo-footprint still writes non-empty empty-seed JSON and exits 0; only
        # the compiler-artifact JSON stream omits one binary record.
        sibling = self._seed_stale_stage()
        res = self._run_stage("missing_artifact_record", strict_caller=True)
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertIn("rust/personhog-router/src/main.rs", res.stderr)
        self.assertFalse((self.stage_dir / "built-from.json").exists())
        for pkg in PACKAGES:
            self.assertFalse((self.stage_dir / pkg).exists(), f"partial or stale {pkg} survived")
        self.assertTrue(sibling.is_file(), "sibling hogvm-ts-dist should be preserved")

    def test_empty_seed_manifest_fails_closed_even_when_artifacts_present(self) -> None:
        sibling = self._seed_stale_stage()
        res = self._run_stage("ok", strict_caller=True, footprint_mode="empty_seed")
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.stage_dir / "built-from.json").exists())
        for pkg in PACKAGES:
            self.assertFalse((self.stage_dir / pkg).exists(), f"partial or stale {pkg} survived")
        self.assertTrue(sibling.is_file(), "sibling hogvm-ts-dist should be preserved")

    def test_positive_path_stages_all_binaries_and_manifest(self) -> None:
        sibling = self._seed_stale_stage()
        res = self._run_stage("ok", strict_caller=True)
        self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")
        manifest = self.stage_dir / "built-from.json"
        self.assertTrue(manifest.is_file() and manifest.stat().st_size > 0)
        parsed = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertIn("rust_footprint.py/3", parsed["shared"]["recorders"])
        self.assertEqual(
            set(parsed["shared"]["files"]),
            {f"rust/{pkg}/src/main.rs" for pkg in PACKAGES},
        )
        for pkg in PACKAGES:
            staged = self.stage_dir / pkg
            self.assertTrue(staged.is_file(), f"missing {pkg}")
            self.assertGreater(staged.stat().st_size, 0, f"empty {pkg}")
            self.assertTrue(os.access(staged, os.X_OK), f"not executable: {pkg}")
            self.assertNotIn("stale", staged.read_text(encoding="utf-8"))
        self.assertTrue(sibling.is_file(), "sibling hogvm-ts-dist should be preserved")


if __name__ == "__main__":
    unittest.main()

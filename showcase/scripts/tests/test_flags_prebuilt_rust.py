"""Unit tests for prebuilt Rust binary reuse in showcase/scripts/run_flags_integration.sh."""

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

_TCP_STUB = f"""#!{sys.executable}
import os, socket, sys, time
from pathlib import Path
Path(os.environ["TEST_LOG_DIR"]).joinpath("bins.log").open("a").write(sys.argv[0] + "\\n")
addr = os.environ.get("GRPC_ADDRESS")
sock = None
if addr:
    host, port = addr.rsplit(":", 1)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, int(port)))
    sock.listen(5)
while True:
    time.sleep(10)
"""


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class FlagsPrebuiltRustTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp(prefix="flags-prebuilt-"))
        self.addCleanup(shutil.rmtree, self.repo)
        self.logs = self.repo / "test-logs"
        self.logs.mkdir()
        (self.repo / "rust").mkdir()
        (self.repo / "posthog" / "api" / "test" / "rust_integration").mkdir(parents=True)
        (self.repo / "posthog" / "api" / "test" / "rust_integration" / "test_flags.py").write_text(
            "def test_ok(): pass\n", encoding="utf-8"
        )

        scripts = self.repo / "showcase" / "scripts"
        scripts.mkdir(parents=True)
        for name in ("run_flags_integration.sh", "live_posthog.py", "live_migrate_cache.py"):
            shutil.copy2(SCRIPTS / name, scripts / name)

        _write_exec(
            scripts / "rust_ci_env.sh",
            "unset_args=(-u DUMMY_VAR)\n"
            "rust_no_assertions() {\n"
            "  local f=\"$PWD/target/no-assertions.toml\"\n"
            "  mkdir -p \"${f%/*}\"\n"
            "  printf '[profile.dev.package.feature-flags]\\ndebug-assertions = false\\n' >\"$f\"\n"
            "  echo \"$f\"\n"
            "}\n",
        )
        _write_exec(
            scripts / "test_databases.sh",
            "PGUSER=postgres PGPASSWORD=posthog PGHOST=127.0.0.1 PGPORT=5432\n"
            "TEMPLATE_PERSONS_DB=tpl_persons\n"
            "test_worker_name() { echo w1; }\n"
            "with_templates() { :; }\n",
        )
        _write_exec(scripts / "exclusive.sh", "#!/usr/bin/env bash\nexit 0\n")

        self.fake_bin = self.repo / "fake-bin"
        self.fake_bin.mkdir()
        _write_exec(self.fake_bin / "redis-cli", "#!/usr/bin/env bash\nexit 0\n")
        _write_exec(self.fake_bin / "curl", "#!/usr/bin/env bash\nexit 0\n")
        _write_exec(
            self.fake_bin / "uv",
            "#!/usr/bin/env bash\n"
            "if [[ \"$*\" == *\"runserver\"* ]]; then\n"
            "  sleep 60\n"
            "  exit 0\n"
            "fi\n"
            "printf 'FLAGS_BIN=%s ARGS=%s\\n' \"${FLAGS_BIN:-}\" \"$*\" >>\"$TEST_LOG_DIR/pytest.log\"\n"
            "exit 0\n",
        )

    def _stage_prebuilt(self, *, include_built_from: bool = True, executable: bool = True) -> Path:
        stage = self.repo / ".enact" / "state" / "live-bin" / "live_flags_rust"
        stage.mkdir(parents=True, exist_ok=True)
        for name in ("feature-flags", "personhog-replica", "personhog-router"):
            p = stage / name
            p.write_text(_TCP_STUB, encoding="utf-8")
            p.chmod(0o755 if executable else 0o644)
        if include_built_from:
            (stage / "built-from.json").write_text(
                json.dumps(
                    {
                        "shared": {
                            "files": [
                                "rust/feature-flags/src/main.rs",
                                "rust/personhog-replica/src/main.rs",
                                "rust/personhog-router/src/main.rs",
                            ],
                            "recorders": ["rust_footprint.py/3"],
                        },
                        "targets": {},
                    }
                ),
                encoding="utf-8",
            )
        return stage

    def _run_script(self, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = helper_env()
        for k in ("CI", "GITHUB_ACTIONS", "ENACT_FLAGS_PREBUILT_DIR"):
            env.pop(k, None)
        env.update(
            {
                "PATH": f"{self.fake_bin}:{os.environ.get('PATH', '')}",
                "ENVE_SERVICE_REDIS_PORT": "6379",
                "TEST_LOG_DIR": str(self.logs),
            }
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", "showcase/scripts/run_flags_integration.sh", "posthog/api/test/rust_integration/test_flags.py"],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _install_cargo_build_stub(self) -> Path:
        target_dir = (self.repo / "rust" / "target").resolve()
        stub_src = self.repo / "stub_bin.py"
        _write_exec(stub_src, _TCP_STUB)
        _write_exec(
            self.fake_bin / "cargo",
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "if [ \"${1:-}\" = metadata ]; then\n"
            f"  printf '{{\"target_directory\":\"{target_dir}\",\"packages\":[]}}\\n'\n"
            "  exit 0\n"
            "fi\n"
            "echo \"CARGO_BUILD $*\" >>\"$TEST_LOG_DIR/cargo.log\"\n"
            f"mkdir -p \"{target_dir}/debug\"\n"
            "for b in feature-flags personhog-replica personhog-router; do\n"
            f"  cp -f \"{stub_src}\" \"{target_dir}/debug/$b\"\n"
            f"  chmod +x \"{target_dir}/debug/$b\"\n"
            "done\n",
        )
        return target_dir

    def test_reuses_prebuilt_binaries_in_ci_and_skips_cargo_build(self) -> None:
        stage = self._stage_prebuilt()
        _write_exec(
            self.fake_bin / "cargo",
            "#!/usr/bin/env bash\n"
            "echo \"CARGO_CALLED $*\" >>\"$TEST_LOG_DIR/cargo.log\"\n"
            "exit 99\n",
        )

        res = self._run_script({"GITHUB_ACTIONS": "true"})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("Reusing prebuilt Rust binaries from .enact/state/live-bin/live_flags_rust", res.stderr)
        self.assertFalse((self.logs / "cargo.log").exists(), "cargo must not be called when prebuilt binaries exist")

        expected_bin = str(stage.resolve())
        pytest_log = (self.logs / "pytest.log").read_text(encoding="utf-8")
        self.assertIn(f"FLAGS_BIN={expected_bin}", pytest_log)

        bins_log = (self.logs / "bins.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            bins_log,
            [
                f"{expected_bin}/feature-flags",
                f"{expected_bin}/personhog-replica",
                f"{expected_bin}/personhog-router",
            ],
        )

    def test_reuses_prebuilt_binaries_when_explicit_env_var_set(self) -> None:
        stage = self._stage_prebuilt()
        _write_exec(
            self.fake_bin / "cargo",
            "#!/usr/bin/env bash\n"
            "echo \"CARGO_CALLED $*\" >>\"$TEST_LOG_DIR/cargo.log\"\n"
            "exit 99\n",
        )

        res = self._run_script({"CI": "", "GITHUB_ACTIONS": "", "ENACT_FLAGS_PREBUILT_DIR": str(stage)})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn(f"Reusing prebuilt Rust binaries from {stage}", res.stderr)
        self.assertFalse((self.logs / "cargo.log").exists(), "cargo must not be called when explicit prebuilt dir is set")

    def test_local_run_ignores_stale_prebuilt_binaries_and_rebuilds(self) -> None:
        self._stage_prebuilt()
        target_dir = self._install_cargo_build_stub()

        res = self._run_script({"CI": "", "GITHUB_ACTIONS": "", "ENACT_FLAGS_PREBUILT_DIR": ""})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertNotIn("Reusing prebuilt Rust binaries", res.stderr)
        cargo_log = (self.logs / "cargo.log").read_text(encoding="utf-8")
        self.assertIn("CARGO_BUILD build -p feature-flags -p personhog-replica -p personhog-router --config", cargo_log)
        pytest_log = (self.logs / "pytest.log").read_text(encoding="utf-8")
        self.assertIn(f"FLAGS_BIN={target_dir}/debug", pytest_log)

    def test_ci_false_does_not_implicitly_reuse_prebuilt_binaries(self) -> None:
        self._stage_prebuilt()
        target_dir = self._install_cargo_build_stub()

        res = self._run_script({"CI": "false", "GITHUB_ACTIONS": "", "ENACT_FLAGS_PREBUILT_DIR": ""})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertNotIn("Reusing prebuilt Rust binaries", res.stderr)
        cargo_log = (self.logs / "cargo.log").read_text(encoding="utf-8")
        self.assertIn("CARGO_BUILD build -p feature-flags -p personhog-replica -p personhog-router --config", cargo_log)
        pytest_log = (self.logs / "pytest.log").read_text(encoding="utf-8")
        self.assertIn(f"FLAGS_BIN={target_dir}/debug", pytest_log)

    def test_recording_merges_prebuilt_rust_footprint_without_cargo(self) -> None:
        self._stage_prebuilt()
        _write_exec(
            self.fake_bin / "cargo",
            "#!/usr/bin/env bash\n"
            "echo \"CARGO_CALLED $*\" >>\"$TEST_LOG_DIR/cargo.log\"\n"
            "exit 99\n",
        )
        _write_exec(self.fake_bin / "uname", "#!/usr/bin/env bash\necho Linux\n")
        fake_enact = self.fake_bin / "fake-enact"
        _write_exec(
            fake_enact,
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
args = sys.argv[1:]
rf = args[args.index("--reach-file") + 1]
target = args[args.index("--target") + 1]
Path(rf).write_text(json.dumps({{
    "shared": {{"files": ["posthog/api/feature_flag.py"], "recorders": ["enact-trace/6"]}},
    "targets": {{target: {{"files": ["posthog/api/test/rust_integration/test_flags.py"], "recorders": ["enact-trace/6"]}}}},
}}), encoding="utf-8")
""",
        )

        fp_dir = self.repo / "footprints"
        res = self._run_script({"GITHUB_ACTIONS": "true", "ENACT_FOOTPRINT_DIR": str(fp_dir), "ENACT_EXE": str(fake_enact)})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("Reusing prebuilt Rust binaries from .enact/state/live-bin/live_flags_rust", res.stderr)
        self.assertFalse((self.logs / "cargo.log").exists(), "cargo must not be called during prebuilt recording")

        merged = json.loads((fp_dir / "flags_1.json").read_text(encoding="utf-8"))
        self.assertIn("rust/feature-flags/src/main.rs", merged["shared"]["files"])
        self.assertIn("rust/personhog-replica/src/main.rs", merged["shared"]["files"])
        self.assertIn("rust/personhog-router/src/main.rs", merged["shared"]["files"])
        self.assertIn("posthog/api/feature_flag.py", merged["shared"]["files"])
        self.assertEqual(merged["shared"]["recorders"], ["enact-trace/6", "rust_footprint.py/3"])

    def test_falls_back_to_cargo_build_when_prebuilt_absent(self) -> None:
        target_dir = self._install_cargo_build_stub()

        res = self._run_script({"GITHUB_ACTIONS": "true"})
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertNotIn("Reusing prebuilt Rust binaries", res.stderr)
        cargo_log = (self.logs / "cargo.log").read_text(encoding="utf-8")
        self.assertIn("CARGO_BUILD build -p feature-flags -p personhog-replica -p personhog-router --config", cargo_log)
        pytest_log = (self.logs / "pytest.log").read_text(encoding="utf-8")
        self.assertIn(f"FLAGS_BIN={target_dir}/debug", pytest_log)


if __name__ == "__main__":
    unittest.main()

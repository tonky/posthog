"""Unit tests for linker/RUNPATH flags in showcase/scripts/rust_ci_env.sh."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUST_CI_ENV = SCRIPTS / "rust_ci_env.sh"


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class RustCiEnvLinkerFlagsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rust-ci-env-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        _write_exec(
            self.fake_bin / "enve",
            "#!/usr/bin/env bash\nprintf '{\"DUMMY_VAR\": \"1\"}\\n'\n",
        )
        _write_exec(
            self.fake_bin / "jq",
            "#!/usr/bin/env bash\nprintf 'DUMMY_VAR\\n'\n",
        )

    def _source_env(self, *, with_mold: bool, ld_run_path: str | None) -> dict[str, str]:
        mold_bin = self.fake_bin / "mold"
        if with_mold:
            _write_exec(mold_bin, "#!/usr/bin/env bash\nexit 0\n")
        elif mold_bin.exists():
            mold_bin.unlink()

        # Restrict PATH to fake_bin + standard system dirs that don't have mold on macOS,
        # and ensure mold is not picked up from elsewhere when with_mold is False.
        safe_path_dirs = [str(self.fake_bin)]
        for candidate in ("/usr/bin", "/bin"):
            if with_mold or not (Path(candidate) / "mold").exists():
                safe_path_dirs.append(candidate)
        env = {
            "PATH": os.pathsep.join(safe_path_dirs),
            "HOME": str(self.tmp),
        }
        if ld_run_path is not None:
            env["LD_RUN_PATH"] = ld_run_path

        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            'printf \'%s\\n\' '
            '"X86=${CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS:-}" '
            '"ARM=${CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS:-}" '
            '"DARWIN=${CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTFLAGS:-}" '
            '"LINUX_LD=${_linux_ld-__UNSET__}" '
            '"LINUX_RPATH=${_linux_rpath-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        result: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            key, _, value = line.partition("=")
            result[key] = value
        return result

    def test_mold_forwards_ld_run_path_as_rpath(self) -> None:
        rpath = "/nix/store/aaa-openssl/lib:/nix/store/bbb-zlib/lib:/nix/store/ccc-zstd/lib"
        out = self._source_env(with_mold=True, ld_run_path=rpath)
        expected = f"-C link-arg=-fuse-ld=mold -C link-arg=-Wl,-rpath,{rpath}"
        self.assertIn(expected, out["X86"])
        self.assertIn(expected, out["ARM"])
        self.assertNotIn("-Wl,-rpath", out["DARWIN"])
        self.assertEqual(out["LINUX_LD"], "__UNSET__")
        self.assertEqual(out["LINUX_RPATH"], "__UNSET__")

    def test_mold_with_empty_ld_run_path_omits_rpath(self) -> None:
        for empty in (None, ""):
            with self.subTest(ld_run_path=empty):
                out = self._source_env(with_mold=True, ld_run_path=empty)
                self.assertIn("-C link-arg=-fuse-ld=mold", out["X86"])
                self.assertIn("-C link-arg=-fuse-ld=mold", out["ARM"])
                self.assertNotIn("-Wl,-rpath", out["X86"])
                self.assertNotIn("-Wl,-rpath", out["ARM"])
                self.assertEqual(out["LINUX_LD"], "__UNSET__")
                self.assertEqual(out["LINUX_RPATH"], "__UNSET__")

    def test_bfd_does_not_forward_ld_run_path(self) -> None:
        out = self._source_env(with_mold=False, ld_run_path="/nix/store/aaa-openssl/lib")
        self.assertIn("-C link-arg=-fuse-ld=bfd", out["X86"])
        self.assertIn("-C link-arg=-fuse-ld=bfd", out["ARM"])
        self.assertNotIn("-Wl,-rpath", out["X86"])
        self.assertNotIn("-Wl,-rpath", out["ARM"])
        self.assertEqual(out["LINUX_LD"], "__UNSET__")
        self.assertEqual(out["LINUX_RPATH"], "__UNSET__")


class RustCiEnvSccacheRwModeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rust-ci-env-sccache-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        _write_exec(
            self.fake_bin / "enve",
            "#!/usr/bin/env bash\nprintf '{\"DUMMY_VAR\": \"1\"}\\n'\n",
        )
        _write_exec(
            self.fake_bin / "jq",
            "#!/usr/bin/env bash\nprintf 'DUMMY_VAR\\n'\n",
        )

    def _source_sccache(
        self,
        extra_env: dict[str, str],
        *,
        start_server_ok: bool = True,
    ) -> dict[str, str]:
        exit_code = 0 if start_server_ok else 1
        _write_exec(
            self.fake_bin / "sccache",
            "#!/usr/bin/env bash\n"
            'if [ "${1:-}" = "--start-server" ]; then\n'
            f"    exit {exit_code}\n"
            "fi\n"
            "exit 0\n",
        )
        env = {
            "PATH": os.pathsep.join([str(self.fake_bin), "/usr/bin", "/bin"]),
            "HOME": str(self.tmp),
            "ENACT_RUST_DISK_CHECKED": "1",
        }
        env.update(extra_env)

        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            'printf \'%s\\n\' '
            '"WRAPPER=${RUSTC_WRAPPER-__UNSET__}" '
            '"BUCKET=${SCCACHE_BUCKET-__UNSET__}" '
            '"RW_MODE=${SCCACHE_S3_RW_MODE-__UNSET__}" '
            '"DIR=${SCCACHE_DIR-__UNSET__}" '
            '"TMP_RW_MODE=${_sccache_rw_mode-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        result: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            key, _, value = line.partition("=")
            result[key] = value
        return result

    def test_pr_r2_sets_read_write_mode(self) -> None:
        out = self._source_sccache(
            {
                "GITHUB_ACTIONS": "true",
                "ENACT_CACHE_S3_ENDPOINT": "https://r2.example.invalid",
                "ENACT_PR_R2_BUCKET": "pr-bucket",
                "ENACT_PR_R2_ACCESS_KEY_ID": "pr-ak",
                "ENACT_PR_R2_SECRET_ACCESS_KEY": "pr-sk",
                "ENACT_R2_BUCKET": "main-bucket",
                "AWS_ACCESS_KEY_ID": "main-ak",
                "AWS_SECRET_ACCESS_KEY": "main-sk",
            }
        )
        self.assertEqual(out["WRAPPER"], "sccache")
        self.assertEqual(out["BUCKET"], "pr-bucket")
        self.assertEqual(out["RW_MODE"], "READ_WRITE")
        self.assertEqual(out["DIR"], "__UNSET__")
        self.assertEqual(out["TMP_RW_MODE"], "__UNSET__")

    def test_main_r2_fallback_sets_read_only_mode(self) -> None:
        out = self._source_sccache(
            {
                "GITHUB_ACTIONS": "true",
                "ENACT_CACHE_S3_ENDPOINT": "https://r2.example.invalid",
                "ENACT_R2_BUCKET": "main-bucket",
                "AWS_ACCESS_KEY_ID": "main-ak",
                "AWS_SECRET_ACCESS_KEY": "main-sk",
            }
        )
        self.assertEqual(out["WRAPPER"], "sccache")
        self.assertEqual(out["BUCKET"], "main-bucket")
        self.assertEqual(out["RW_MODE"], "READ_ONLY")
        self.assertEqual(out["DIR"], "__UNSET__")
        self.assertEqual(out["TMP_RW_MODE"], "__UNSET__")

    def test_remote_probe_failure_unsets_rw_mode_on_local_fallback(self) -> None:
        out = self._source_sccache(
            {
                "GITHUB_ACTIONS": "true",
                "ENACT_CACHE_S3_ENDPOINT": "https://r2.example.invalid",
                "ENACT_PR_R2_BUCKET": "pr-bucket",
                "ENACT_PR_R2_ACCESS_KEY_ID": "pr-ak",
                "ENACT_PR_R2_SECRET_ACCESS_KEY": "pr-sk",
            },
            start_server_ok=False,
        )
        self.assertEqual(out["WRAPPER"], "sccache")
        self.assertEqual(out["BUCKET"], "__UNSET__")
        self.assertEqual(out["RW_MODE"], "__UNSET__")
        self.assertEqual(out["DIR"], str(self.tmp / ".enact/state/sccache"))
        self.assertEqual(out["TMP_RW_MODE"], "__UNSET__")

    def test_local_disk_fallback_unsets_preexisting_rw_mode(self) -> None:
        out = self._source_sccache(
            {
                "SCCACHE_S3_RW_MODE": "READ_WRITE",
            }
        )
        self.assertEqual(out["WRAPPER"], "sccache")
        self.assertEqual(out["BUCKET"], "__UNSET__")
        self.assertEqual(out["RW_MODE"], "__UNSET__")
        self.assertEqual(out["DIR"], str(self.tmp / ".enact/state/sccache"))
        self.assertEqual(out["TMP_RW_MODE"], "__UNSET__")

    def test_prestarted_uds_daemon_is_preserved_even_when_rustc_wrapper_stripped(self) -> None:
        log = self.tmp / "sccache-calls.log"
        _write_exec(
            self.fake_bin / "sccache",
            f'#!/usr/bin/env bash\necho "$*" >> "{log}"\nexit 0\n',
        )
        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "GITHUB_ACTIONS": "true",
            # Simulate enact's caller_build_state.rs stripping RUSTC_WRAPPER while keeping UDS.
            "SCCACHE_SERVER_UDS": "/tmp/enact-sccache-123-1.sock",
            "ENACT_PR_R2_BUCKET": "pr-bucket",
            "ENACT_PR_R2_ACCESS_KEY_ID": "pr-ak",
            "ENACT_PR_R2_SECRET_ACCESS_KEY": "pr-sk",
        }
        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            'printf "%s|%s|%s|%s\\n" '
            '"${RUSTC_WRAPPER:-}" "${SCCACHE_SERVER_UDS:-}" '
            '"${SCCACHE_BUCKET-__UNSET__}" "${SCCACHE_DIR-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            proc.stdout.strip(),
            "sccache|/tmp/enact-sccache-123-1.sock|__UNSET__|__UNSET__",
        )
        self.assertFalse(log.exists(), "must not invoke sccache --start-server/--stop-server")

    def test_empty_sccache_server_uds_is_unset_cleanly(self) -> None:
        _write_exec(self.fake_bin / "sccache", "#!/usr/bin/env bash\nexit 0\n")
        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "SCCACHE_SERVER_UDS": "",
        }
        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            'printf "%s|%s\\n" "${SCCACHE_SERVER_UDS-__UNSET__}" "${RUSTC_WRAPPER-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "__UNSET__|sccache")

    def test_sccache_disable_skips_sccache_probe(self) -> None:
        log = self.tmp / "sccache-calls.log"
        _write_exec(
            self.fake_bin / "sccache",
            f'#!/usr/bin/env bash\necho "$*" >> "{log}"\nexit 0\n',
        )
        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "ENACT_SCCACHE_DISABLE": "1",
            "SCCACHE_SERVER_UDS": "",
            "RUSTC_WRAPPER": "sccache",
        }
        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            'printf "%s|%s\\n" "${SCCACHE_SERVER_UDS-__UNSET__}" "${RUSTC_WRAPPER-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "__UNSET__|__UNSET__")
        self.assertFalse(log.exists(), "ENACT_SCCACHE_DISABLE=1 must not invoke sccache")


class RustLintDomainPartitionTest(unittest.TestCase):
    def test_all_rust_workspace_members_covered_by_lint_domains(self) -> None:
        import re

        repo_root = SCRIPTS.parent.parent
        cargo_toml = (repo_root / "rust/Cargo.toml").read_text(encoding="utf-8")
        members_block = re.search(r"members\s*=\s*\[(.*?)\]", cargo_toml, re.S)
        assert members_block is not None
        members = re.findall(r'"([^"]+)"', members_block.group(1))
        rust_ci = (repo_root / ".enact/rust_ci.cue").read_text(encoding="utf-8")
        domain_blocks = re.findall(r"_domainDirs:\s*\[(.*?)\]", rust_ci, re.S)
        mapped: list[str] = []
        for blk in domain_blocks:
            mapped.extend(re.findall(r'"([^"]+)"', blk))
        self.assertEqual(len(mapped), len(set(mapped)), "duplicate crate dir across rust_lint_* domains")
        self.assertEqual(set(mapped), set(members), "rust_lint_* domains must cover all rust/Cargo.toml members")


if __name__ == "__main__":
    unittest.main()

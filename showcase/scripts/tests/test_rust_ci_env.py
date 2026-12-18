"""Unit tests for linker/RUNPATH flags and Rust lint domains in showcase/scripts/rust_ci_env.sh."""

from __future__ import annotations

import os
import re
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
        expected = "-C link-arg=-fuse-ld=mold -C link-arg=-Wl,-rpath,/nix/store/aaa-openssl/lib"
        self.assertIn(expected, out["X86"])
        self.assertIn(expected, out["ARM"])
        self.assertNotIn("bbb-zlib", out["X86"])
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


class RustCiEnvNoSccacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rust-ci-env-nosccache-")).resolve()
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

    def test_sccache_env_is_cleared_and_not_invoked(self) -> None:
        log = self.tmp / "sccache-calls.log"
        _write_exec(
            self.fake_bin / "sccache",
            f'#!/usr/bin/env bash\necho "$*" >> "{log}"\nexit 0\n',
        )
        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "RUSTC_WRAPPER": "sccache",
            "SCCACHE_SERVER_UDS": "",
            "SCCACHE_BUCKET": "bucket",
        }
        cmd = (
            f'source "{RUST_CI_ENV}"\n'
            "rust_sccache_stats\n"
            'printf "%s|%s|%s\\n" '
            '"${RUSTC_WRAPPER-__UNSET__}" "${SCCACHE_SERVER_UDS-__UNSET__}" '
            '"${SCCACHE_BUCKET-__UNSET__}"\n'
        )
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "__UNSET__|__UNSET__|__UNSET__")
        self.assertFalse(log.exists(), "rust_ci_env.sh must not invoke sccache")

    def test_warm_base_sets_cargo_target_dir_when_present(self) -> None:
        warm_target = self.tmp / "warm-base" / "repo" / "rust" / "target"
        warm_target.mkdir(parents=True)
        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "ENACT_WARM_BASE": str(self.tmp / "warm-base"),
        }
        cmd = f'source "{RUST_CI_ENV}"\nprintf "%s\\n" "${{CARGO_TARGET_DIR-__UNSET__}}"\n'
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), str(warm_target))

        # Without ENACT_WARM_BASE, CARGO_TARGET_DIR remains unset.
        env.pop("ENACT_WARM_BASE")
        proc2 = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc2.stdout.strip(), "__UNSET__")

    def test_warm_base_sets_cow_cargo_home_and_restores_identical_mtimes_only(self) -> None:
        warm_base = self.tmp / "warm-base"
        warm_cargo = warm_base / "cargo"
        warm_rust = warm_base / "repo" / "rust" / "crate_a" / "src"
        warm_proto = warm_base / "repo" / "proto"
        warm_cargo.mkdir(parents=True)
        warm_rust.mkdir(parents=True)
        warm_proto.mkdir(parents=True)

        dst_rust = self.tmp / "rust" / "crate_a" / "src"
        dst_proto = self.tmp / "proto"
        dst_rust.mkdir(parents=True)
        dst_proto.mkdir(parents=True)

        old_ns = 1_700_000_000_123_456_789
        new_ns = 1_750_000_000_987_654_321

        # 1. Byte-identical regular files (rust + proto) -> mtime MUST be restored
        for src, dst, body in [
            (warm_rust / "lib.rs", dst_rust / "lib.rs", b"pub fn ok() -> u32 { 1 }\n"),
            (warm_proto / "msg.proto", dst_proto / "msg.proto", b"syntax = \"proto3\";\n"),
        ]:
            src.write_bytes(body)
            dst.write_bytes(body)
            os.utime(src, ns=(old_ns, old_ns))
            os.utime(dst, ns=(new_ns, new_ns))

        # 2. Same-size edited file -> mtime MUST NOT be restored (1515-opus-conditions)
        (warm_rust / "same_size.rs").write_bytes(b"pub fn v() -> u32 { 1 }\n")
        (dst_rust / "same_size.rs").write_bytes(b"pub fn v() -> u32 { 2 }\n")
        os.utime(warm_rust / "same_size.rs", ns=(old_ns, old_ns))
        os.utime(dst_rust / "same_size.rs", ns=(new_ns, new_ns))

        # 3. Newly added file -> mtime MUST NOT be touched
        (dst_rust / "added.rs").write_bytes(b"pub fn added() {}\n")
        os.utime(dst_rust / "added.rs", ns=(new_ns, new_ns))

        # 4. Symlink -> MUST NOT be followed or restored
        (warm_rust / "link_target.rs").write_bytes(b"pub fn t() {}\n")
        (dst_rust / "link_target.rs").write_bytes(b"pub fn t() {}\n")
        os.utime(warm_rust / "link_target.rs", ns=(old_ns, old_ns))
        os.utime(dst_rust / "link_target.rs", ns=(new_ns, new_ns))
        (warm_rust / "sym.rs").symlink_to("link_target.rs")
        (dst_rust / "sym.rs").symlink_to("link_target.rs")

        # 5. Directory mtimes: unchanged proto/ dir MUST be restored (for tonic_build
        #    `cargo:rerun-if-changed=../../proto`), while dirty rust/ dir MUST NOT.
        os.utime(warm_proto, ns=(old_ns, old_ns))
        os.utime(dst_proto, ns=(new_ns, new_ns))
        os.utime(warm_rust, ns=(old_ns, old_ns))
        os.utime(dst_rust, ns=(new_ns, new_ns))

        env = {
            "PATH": f"{self.fake_bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "ENACT_WARM_BASE": str(warm_base),
        }
        cmd = f'source "{RUST_CI_ENV}"\nprintf "%s\\n" "${{CARGO_HOME-__UNSET__}}"\n'
        proc = subprocess.run(
            ["/bin/bash", "-euo", "pipefail", "-c", cmd],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), str(warm_cargo))
        self.assertEqual((dst_rust / "lib.rs").stat().st_mtime_ns, old_ns)
        self.assertEqual((dst_proto / "msg.proto").stat().st_mtime_ns, old_ns)
        self.assertEqual((dst_rust / "same_size.rs").stat().st_mtime_ns, new_ns)
        self.assertEqual((dst_rust / "added.rs").stat().st_mtime_ns, new_ns)
        self.assertTrue((dst_rust / "sym.rs").is_symlink())
        self.assertEqual((dst_rust / "link_target.rs").stat().st_mtime_ns, old_ns)
        self.assertEqual(dst_proto.stat().st_mtime_ns, old_ns)
        self.assertEqual(dst_rust.stat().st_mtime_ns, new_ns)


class RustLintDomainPartitionTest(unittest.TestCase):
    def test_all_rust_workspace_members_covered_by_lint_domains(self) -> None:
        repo_root = SCRIPTS.parent.parent
        cargo_toml = (repo_root / "rust/Cargo.toml").read_text(encoding="utf-8")
        members_block = re.search(r"members\s*=\s*\[(.*?)\]", cargo_toml, re.S)
        assert members_block is not None
        members = re.findall(r'"([^"]+)"', members_block.group(1))
        rust_ci = (repo_root / ".enact/rust_ci.cue").read_text(encoding="utf-8")
        domain_blocks = re.findall(r"(?:_domainDirs|_svcDirs):\s*\[(.*?)\]", rust_ci, re.S)
        mapped: list[str] = []
        for blk in domain_blocks:
            mapped.extend(re.findall(r'"([^"]+)"', blk))
        self.assertEqual(len(mapped), len(set(mapped)), "duplicate crate dir across rust_lint_* / _rustService components")
        self.assertEqual(set(mapped), set(members), "rust_lint_* and _rustService components must cover all rust/Cargo.toml members")


if __name__ == "__main__":
    unittest.main()

"""Unit tests for ABI-keyed verified prebuilt native addon output cache (`native_addon_cache.py`).

Proves:
1. Cold build invokes the Cargo/package build command and caches verified prebuilt
   outputs (`index.node` + companion JS/types + manifest recording `os`, `arch`,
   `node_modules_abi`, and `input_digest`) for `hogvm-node`, `replay-anonymizer-node`,
   and `replay-core-v4-node`.
2. Exact verified hit restores all outputs into a fresh package dir and skips Cargo
   compilation completely.
3. ABI mismatch (Node modules ABI, OS, or arch) falls back cleanly to Cargo.
4. Input digest mismatch (Rust source edit) rebuilds ONLY the changed addon via Cargo
   while unchanged addons remain exact cache hits.
5. Corrupt or missing `.node` file in the cache entry fails closed and falls back to Cargo.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "native_addon_cache.py"


class NativeAddonCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.cache_dir = self.base / "cache"
        self.build_log = self.base / "cargo-builds.log"
        self._seed_repo()

    def _seed_repo(self, repo: Path | None = None) -> None:
        target_repo = self.repo if repo is None else repo
        files = {
            "turbo.json": '{"tasks":{}}\n',
            "rust/Cargo.toml": "[workspace]\n",
            "rust/Cargo.lock": "# lock\n",
            ".enact/env/nodejs/enve.lock": "node-lock-v1\n",
            ".enact/env/rust/enve.lock": "rust-lock-v1\n",
            "rust/common/hogvm/Cargo.toml": '[package]\nname = "hogvm"\n',
            "rust/common/hogvm/src/lib.rs": "pub fn vm() {}\n",
            "rust/common/hogvm/node/Cargo.toml": '[package]\nname = "hogvm-node"\n',
            "rust/common/hogvm/node/Cargo.lock": "# hogvm lock\n",
            "rust/common/hogvm/node/src/lib.rs": "pub fn napi_vm() {}\n",
            "rust/common/hogvm/node/package.json": '{"name": "@posthog/hogvm-node"}\n',
            "rust/replay-anonymizer/Cargo.toml": '[package]\nname = "replay-anonymizer"\n',
            "rust/replay-anonymizer/src/lib.rs": "pub fn anon() {}\n",
            "rust/replay-anonymizer-node/Cargo.toml": '[package]\nname = "replay-anonymizer-node"\n',
            "rust/replay-anonymizer-node/src/lib.rs": "pub fn napi_anon() {}\n",
            "rust/replay-anonymizer-node/package.json": '{"name": "@posthog/replay-anonymizer-node"}\n',
            "rust/ai-research/replay-core-v4/Cargo.toml": '[package]\nname = "replay-core-v4"\n',
            "rust/ai-research/replay-core-v4/src/lib.rs": "pub fn core() {}\n",
            "rust/ai-research/replay-core-v4-node/Cargo.toml": '[package]\nname = "replay-core-v4-node"\n',
            "rust/ai-research/replay-core-v4-node/src/lib.rs": "pub fn napi_core() {}\n",
            "rust/ai-research/replay-core-v4-node/package.json": '{"name": "@posthog/replay-core-v4-node"}\n',
        }
        for rel, content in files.items():
            p = target_repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        # Copy the real script into repo so input_digest includes it identically.
        dst = target_repo / "showcase/scripts/native_addon_cache.py"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCRIPT, dst)

    def _fake_build_cmd(self) -> str:
        return (
            f'echo "$ADDON_NAME:$ADDON_PKG_NAME" >> "{self.build_log}"\n'
            'mkdir -p "$ADDON_DIR/dist"\n'
            'printf "ELF-NODE-%s-ABI-%s" "$ADDON_NAME" "${ENACT_NATIVE_ADDON_NODE_ABI:-127}" > "$ADDON_DIR/index.node"\n'
            'chmod 0755 "$ADDON_DIR/index.node"\n'
            'printf "module.exports = require(\'./index.node\');\\n" > "$ADDON_DIR/dist/index.js"\n'
            'printf "export declare function run(): void;\\n" > "$ADDON_DIR/dist/index.d.ts"\n'
        )

    def _run(
        self,
        subcmd: str = "ensure",
        *,
        repo: Path | None = None,
        extra_env: dict[str, str] | None = None,
        extra_args: list[str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        target_repo = self.repo if repo is None else repo
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS", "TURBO_ENV_MODE", "NODE_ENV")
            and not k.startswith("CARGO_PROFILE_")
        }
        env.update(
            {
                "PWD": str(target_repo),
                "ENACT_NATIVE_ADDON_OS": "linux",
                "ENACT_NATIVE_ADDON_ARCH": "x86_64",
                "ENACT_NATIVE_ADDON_NODE_ABI": "127",
            }
        )
        if extra_env:
            env.update(extra_env)
        cmd = [
            sys.executable,
            str(SCRIPT),
            subcmd,
            "--repo",
            str(target_repo),
            "--cache-dir",
            str(self.cache_dir),
        ]
        if subcmd == "ensure":
            cmd.extend(["--build-cmd", self._fake_build_cmd()])
        if extra_args:
            cmd.extend(extra_args)
        return subprocess.run(cmd, cwd=target_repo, env=env, check=check, capture_output=True, text=True)

    def _built_addons(self) -> list[str]:
        if not self.build_log.exists():
            return []
        return [line.split(":", 1)[0] for line in self.build_log.read_text(encoding="utf-8").splitlines() if line]

    def _clean_workspace_outputs(self) -> None:
        for pkg in (
            "rust/common/hogvm/node",
            "rust/replay-anonymizer-node",
            "rust/ai-research/replay-core-v4-node",
        ):
            d = self.repo / pkg
            (d / "index.node").unlink(missing_ok=True)
            shutil.rmtree(d / "dist", ignore_errors=True)

    def test_exact_verified_hit_skips_cargo_for_all_three_addons(self) -> None:
        # 1. Cold run compiles all 3 addons and populates verified cache.
        cold = self._run("ensure")
        self.assertEqual(
            self._built_addons(),
            ["hogvm-node", "replay-anonymizer-node", "replay-core-v4-node"],
        )
        self.assertIn("native-addon cache saved: hogvm-node", cold.stderr)

        # Verify manifest fields on disk.
        status_proc = self._run("status")
        report = json.loads(status_proc.stdout)
        self.assertEqual(report["abi"], {"os": "linux", "arch": "x86_64", "node_modules_abi": "127"})
        for addon in ("hogvm-node", "replay-anonymizer-node", "replay-core-v4-node"):
            self.assertTrue(report["addons"][addon]["hit"], report)

        # 2. Wipe built outputs from workspace (simulating fresh runner checkout) and re-run.
        self._clean_workspace_outputs()
        self.build_log.unlink()

        warm = self._run("ensure")
        self.assertEqual(
            self._built_addons(), [], f"expected zero Cargo builds on warm hit, got {self._built_addons()}"
        )
        self.assertIn("native-addon cache hit: hogvm-node", warm.stderr)
        self.assertIn("skipping Cargo", warm.stderr)

        # Restored outputs exist and are intact.
        for pkg in (
            "rust/common/hogvm/node",
            "rust/replay-anonymizer-node",
            "rust/ai-research/replay-core-v4-node",
        ):
            self.assertTrue((self.repo / pkg / "index.node").is_file(), pkg)
            self.assertTrue((self.repo / pkg / "dist/index.js").is_file(), pkg)
            self.assertTrue((self.repo / pkg / "dist/index.d.ts").is_file(), pkg)

    def test_abi_mismatch_falls_back_to_cargo(self) -> None:
        self._run("ensure")
        self._clean_workspace_outputs()
        self.build_log.unlink()

        # Different Node modules ABI (131 vs 127) must miss and rebuild via Cargo.
        proc = self._run("ensure", extra_env={"ENACT_NATIVE_ADDON_NODE_ABI": "131"})
        self.assertEqual(
            self._built_addons(),
            ["hogvm-node", "replay-anonymizer-node", "replay-core-v4-node"],
        )
        self.assertIn("linux-x86_64-abi131", proc.stderr)
        self.assertIn("building via Cargo", proc.stderr)

        # Also test manifest ABI tampering under the same path (defense in depth).
        status_doc = json.loads(self._run("status", extra_env={"ENACT_NATIVE_ADDON_NODE_ABI": "131"}).stdout)
        digest = status_doc["addons"]["hogvm-node"]["input_digest"]
        manifest_path = self.cache_dir / "v1/hogvm-node/linux-x86_64-abi131" / digest / "manifest.json"
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        m["node_modules_abi"] = "127"
        manifest_path.write_text(json.dumps(m), encoding="utf-8")

        self.build_log.unlink()
        tampered = self._run(
            "ensure", extra_env={"ENACT_NATIVE_ADDON_NODE_ABI": "131"}, extra_args=["--addon", "hogvm-node"]
        )
        self.assertEqual(self._built_addons(), ["hogvm-node"])
        self.assertIn("reason=abi_mismatch", tampered.stderr)

    def test_input_digest_mismatch_rebuilds_only_changed_addon(self) -> None:
        self._run("ensure")
        self._clean_workspace_outputs()
        self.build_log.unlink()

        # Edit ONLY replay-anonymizer Rust source.
        (self.repo / "rust/replay-anonymizer/src/lib.rs").write_text("pub fn anon() { let _ = 2; }\n", encoding="utf-8")

        proc = self._run("ensure")
        self.assertEqual(self._built_addons(), ["replay-anonymizer-node"])
        self.assertIn("native-addon cache hit: hogvm-node", proc.stderr)
        self.assertIn("native-addon cache miss: replay-anonymizer-node", proc.stderr)
        self.assertIn("native-addon cache hit: replay-core-v4-node", proc.stderr)

    def test_corrupt_or_missing_node_binary_falls_back_to_cargo(self) -> None:
        self._run("ensure")
        status_doc = json.loads(self._run("status").stdout)
        hogvm_digest = status_doc["addons"]["hogvm-node"]["input_digest"]
        anon_digest = status_doc["addons"]["replay-anonymizer-node"]["input_digest"]

        # 1. Corrupt hogvm-node's cached index.node bytes (same size -> checksum mismatch).
        hogvm_node_file = self.cache_dir / "v1/hogvm-node/linux-x86_64-abi127" / hogvm_digest / "files/index.node"
        orig = hogvm_node_file.read_bytes()
        hogvm_node_file.write_bytes(b"X" * len(orig))

        # 2. Delete replay-anonymizer-node's cached index.node completely.
        anon_node_file = (
            self.cache_dir / "v1/replay-anonymizer-node/linux-x86_64-abi127" / anon_digest / "files/index.node"
        )
        anon_node_file.unlink()

        # Verify subcommand must fail closed (exit 1).
        verify = self._run("verify", check=False)
        self.assertNotEqual(verify.returncode, 0)

        self._clean_workspace_outputs()
        self.build_log.unlink()

        proc = self._run("ensure")
        # Both corrupt/missing addons fall back to Cargo; replay-core-v4-node still hits cache!
        self.assertEqual(self._built_addons(), ["hogvm-node", "replay-anonymizer-node"])
        self.assertIn("reason=checksum_mismatch:index.node", proc.stderr)
        self.assertIn("reason=missing_file:index.node", proc.stderr)
        self.assertIn("native-addon cache hit: replay-core-v4-node", proc.stderr)

        # After rebuild, verify succeeds cleanly.
        self.assertEqual(self._run("verify", check=False).returncode, 0)

    def test_build_flags_change_produces_cache_miss_and_records_manifest(self) -> None:
        e2e_env = {
            "RUSTFLAGS": f"--cfg tokio_unstable --remap-path-prefix={self.repo}=.",
            "TURBO_ENV_MODE": "loose",
        }
        self._run("ensure", extra_env=e2e_env, extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), ["hogvm-node"])

        e2e_status = json.loads(self._run("status", extra_env=e2e_env, extra_args=["--addon", "hogvm-node"]).stdout)
        e2e_digest = e2e_status["addons"]["hogvm-node"]["input_digest"]
        self.assertEqual(
            e2e_status["build_env"],
            {
                "RUSTFLAGS": "--cfg tokio_unstable --remap-path-prefix=.=.",
                "TURBO_ENV_MODE": "loose",
            },
        )
        manifest_path = self.cache_dir / "v1/hogvm-node/linux-x86_64-abi127" / e2e_digest / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["build_env"], e2e_status["build_env"])

        # Changing RUSTFLAGS to --cfg control must miss and produce a different digest.
        self._clean_workspace_outputs()
        self.build_log.unlink()
        control_env = {
            "RUSTFLAGS": f"--cfg control --remap-path-prefix={self.repo}=.",
            "TURBO_ENV_MODE": "loose",
        }
        proc = self._run("ensure", extra_env=control_env, extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), ["hogvm-node"])
        self.assertIn("native-addon cache miss: hogvm-node", proc.stderr)
        control_status = json.loads(
            self._run("status", extra_env=control_env, extra_args=["--addon", "hogvm-node"]).stdout
        )
        self.assertNotEqual(control_status["addons"]["hogvm-node"]["input_digest"], e2e_digest)

        # Empty/unset RUSTFLAGS (standalone Node build) must also miss with a distinct digest.
        self._clean_workspace_outputs()
        self.build_log.unlink()
        empty_proc = self._run("ensure", extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), ["hogvm-node"])
        self.assertIn("native-addon cache miss: hogvm-node", empty_proc.stderr)
        empty_status = json.loads(self._run("status", extra_args=["--addon", "hogvm-node"]).stdout)
        self.assertNotEqual(empty_status["addons"]["hogvm-node"]["input_digest"], e2e_digest)
        self.assertNotEqual(
            empty_status["addons"]["hogvm-node"]["input_digest"],
            control_status["addons"]["hogvm-node"]["input_digest"],
        )

        # Other effective build env vars (CARGO_PROFILE_*, NODE_ENV, CARGO_BUILD_RUSTFLAGS, CARGO_ENCODED_RUSTFLAGS)
        # must also produce distinct digests.
        digests = {e2e_digest}
        for variant in (
            {"CARGO_PROFILE_RELEASE_LTO": "thin"},
            {"NODE_ENV": "production"},
            {"CARGO_BUILD_RUSTFLAGS": "--cfg custom_build"},
            {"CARGO_ENCODED_RUSTFLAGS": "--cfg\x1ftokio_unstable"},
        ):
            st = json.loads(self._run("status", extra_env=variant, extra_args=["--addon", "hogvm-node"]).stdout)
            d = st["addons"]["hogvm-node"]["input_digest"]
            self.assertNotIn(d, digests, f"expected distinct digest for {variant}")
            digests.add(d)

        # Defense-in-depth: tampering manifest build_env fails verification.
        manifest["build_env"]["TURBO_ENV_MODE"] = "strict"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.build_log.unlink()
        tampered = self._run("ensure", extra_env=e2e_env, extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), ["hogvm-node"])
        self.assertIn("reason=build_env_mismatch", tampered.stderr)

    def test_equivalent_checkout_paths_produce_cache_hit(self) -> None:
        repo_a = self.base / "checkout_a"
        repo_b = self.base / "checkout_b"
        self._seed_repo(repo_a)
        self._seed_repo(repo_b)

        env_a = {
            "RUSTFLAGS": f"--cfg tokio_unstable --remap-path-prefix={repo_a}=.",
            "CARGO_ENCODED_RUSTFLAGS": f"--remap-path-prefix={repo_a}=.\x1f-Cdebuginfo=0",
            "TURBO_ENV_MODE": "loose",
        }
        env_b = {
            "RUSTFLAGS": f"--cfg tokio_unstable --remap-path-prefix={repo_b}=.",
            "CARGO_ENCODED_RUSTFLAGS": f"--remap-path-prefix={repo_b}=.\x1f-Cdebuginfo=0",
            "TURBO_ENV_MODE": "loose",
        }

        # Cold build in checkout_a populates shared cache.
        self._run("ensure", repo=repo_a, extra_env=env_a, extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), ["hogvm-node"])
        status_a = json.loads(
            self._run("status", repo=repo_a, extra_env=env_a, extra_args=["--addon", "hogvm-node"]).stdout
        )

        # Fresh checkout_b with equivalent normalized flags must hit cache and skip Cargo.
        self.build_log.unlink()
        proc_b = self._run("ensure", repo=repo_b, extra_env=env_b, extra_args=["--addon", "hogvm-node"])
        self.assertEqual(self._built_addons(), [], f"expected cache hit in checkout_b, got {self._built_addons()}")
        self.assertIn("native-addon cache hit: hogvm-node", proc_b.stderr)
        status_b = json.loads(
            self._run("status", repo=repo_b, extra_env=env_b, extra_args=["--addon", "hogvm-node"]).stdout
        )
        self.assertEqual(
            status_a["addons"]["hogvm-node"]["input_digest"],
            status_b["addons"]["hogvm-node"]["input_digest"],
        )
        self.assertEqual(status_a["build_env"], status_b["build_env"])
        self.assertTrue((repo_b / "rust/common/hogvm/node/index.node").is_file())


if __name__ == "__main__":
    unittest.main()

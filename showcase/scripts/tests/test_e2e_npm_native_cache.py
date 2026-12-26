"""Unit tests for E2E compiled-only npm native addon reuse (e2e_npm_native_cache.py + setup_e2e_runner.sh)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_OVERLAY = Path(__file__).resolve().parents[3]
_SCRIPTS = _OVERLAY / "showcase" / "scripts"
_SPEC = importlib.util.spec_from_file_location("e2e_npm_native_cache_test", _SCRIPTS / "e2e_npm_native_cache.py")
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def _make_lock(path: Path, closures: list[str], platform: str = "x86_64-linux") -> None:
    doc = {"platforms": {platform: {"closures": [{"hash_name": c} for c in closures]}}}
    _write(path, json.dumps(doc))


_BASE_CLOSURES = [
    "b9kyvc9jb7hd97bzp4xhfqqp5ldkga04-nodejs-26.10.0",
    "2pn07jbn29m4pr0r03nvdfwc0dgks2xn-nodejs-slim-26.10.0",
    "hsp9h81siywrp6a0fmx1apyivibdf41s-rdkafka-2.15.0",
    "8327b5r0l5k48fpcqiaias8p2m7h52n5-lz4-1.10.0-lib",
    "cxd8d2vg70c3pa31v2473hphaa1v0j44-openssl-3.5.8",
]


_WORKSPACE_YAML = """trustPolicy: no-downgrade
allowBuilds:
    '@mongodb-js/zstd': true
    '@swc/core': true
    core-js: true
    cpu-features: true
    esbuild: true
    lz4: true
    node-rdkafka: true
    protobufjs: true
    re2: true
    ssh2: true
    workerd: true
"""


def _link_pkg(parent_nm: Path, pkg: str, target: Path) -> None:
    link = parent_nm / pkg
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(target, link)


def _make_repo_with_addons(root: Path, *, link_workspace_graph: bool = False) -> tuple[Path, Path]:
    _write(root / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
    _write(root / "pnpm-workspace.yaml", _WORKSPACE_YAML)
    _write(root / "nodejs" / "package.json", '{"name": "@posthog/nodejs"}\n')
    prod_lock = root / ".enact" / "env" / "nodejs-rust" / "enve.lock"
    cons_lock = root / ".enact" / "env" / "e2e" / "enve.lock"
    _make_lock(prod_lock, _BASE_CLOSURES + ["jq7acllmi9s3a7rk1j5fn70kg85l8q38-rdkafka-2.15.0-dev"])
    _make_lock(cons_lock, _BASE_CLOSURES)

    pnpm = root / "node_modules" / ".pnpm"
    _write(pnpm / "@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64/zstd.node", b"\x7fELF-zstd")
    _write(pnpm / "node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node", b"\x7fELF-rdkafka")
    _write(pnpm / "lz4@0.6.5/node_modules/lz4/build/Release/lz4.node", b"\x7fELF-lz4")
    _write(pnpm / "lz4@0.6.5/node_modules/lz4/build/Release/xxhash.node", b"\x7fELF-xxhash")
    _write(pnpm / "cpu-features@0.0.10/node_modules/cpu-features/build/Release/cpufeatures.node", b"\x7fELF-cpu")
    _write(pnpm / "ssh2@1.16.0/node_modules/ssh2/lib/protocol/crypto/build/Release/sshcrypto.node", b"\x7fELF-ssh2")
    _write(pnpm / "re2@1.22.1/node_modules/re2/build/Release/re2.node", b"\x7fELF-re2")
    # Allowed pure-JS packages audited as needing no .node binary must be tolerated with 0 binaries.
    (pnpm / "core-js@3.51.0/node_modules/core-js").mkdir(parents=True, exist_ok=True)
    (pnpm / "protobufjs@7.4.0/node_modules/protobufjs").mkdir(parents=True, exist_ok=True)
    # Allowed optionalDep binary packages must be tolerated ONLY when their platform optionalDep is installed.
    _write(
        pnpm / "esbuild@0.28.2/node_modules/esbuild/package.json",
        json.dumps({"name": "esbuild", "optionalDependencies": {"@esbuild/linux-x64": "0.28.2"}}),
    )
    (pnpm / "esbuild@0.28.2/node_modules/@esbuild/linux-x64").mkdir(parents=True, exist_ok=True)
    _write(
        pnpm / "@swc+core@1.10.0/node_modules/@swc/core/package.json",
        json.dumps({"name": "@swc/core", "optionalDependencies": {"@swc/core-linux-x64-gnu": "1.10.0"}}),
    )
    (pnpm / "@swc+core@1.10.0/node_modules/@swc/core-linux-x64-gnu").mkdir(parents=True, exist_ok=True)

    if link_workspace_graph:
        nodejs_nm = root / "nodejs" / "node_modules"
        _link_pkg(nodejs_nm, "@mongodb-js/zstd", pnpm / "@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd")
        _link_pkg(nodejs_nm, "node-rdkafka", pnpm / "node-rdkafka@3.6.1/node_modules/node-rdkafka")
        _link_pkg(nodejs_nm, "lz4", pnpm / "lz4@0.6.5/node_modules/lz4")
        _link_pkg(nodejs_nm, "re2", pnpm / "re2@1.22.1/node_modules/re2")
        # Transitive chain: nodejs -> ssh2-sftp-client -> ssh2 -> cpu-features
        _write(pnpm / "ssh2-sftp-client@12.0.0/node_modules/ssh2-sftp-client/package.json", '{"name":"ssh2-sftp-client"}')
        _link_pkg(nodejs_nm, "ssh2-sftp-client", pnpm / "ssh2-sftp-client@12.0.0/node_modules/ssh2-sftp-client")
        _link_pkg(pnpm / "ssh2-sftp-client@12.0.0/node_modules", "ssh2", pnpm / "ssh2@1.16.0/node_modules/ssh2")
        _link_pkg(pnpm / "ssh2@1.16.0/node_modules", "cpu-features", pnpm / "cpu-features@0.0.10/node_modules/cpu-features")
        # Unrelated monorepo package in .pnpm (NOT reachable from nodejs/playwright/plugin_transpiler):
        (pnpm / "workerd@1.20261006.1/node_modules/workerd").mkdir(parents=True, exist_ok=True)

    return prod_lock, cons_lock


def _ok_runner(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 0, stdout="verified:@mongodb-js/zstd,node-rdkafka,lz4,re2,ssh2,cpu-features\n", stderr="")


def _fail_runner_with_footer(cmd, **kw):
    return subprocess.CompletedProcess(
        cmd,
        1,
        stdout="",
        stderr=(
            "[eval]:7\n"
            "    throw new Error(`failed to load ssh2@1.16.0 (ssh2): ERR_DLOPEN_FAILED`);\n"
            "    ^\n\n"
            "Error: failed to load ssh2@1.16.0 (ssh2): ERR_DLOPEN_FAILED\n"
            "    at [eval]:7:11\n\n"
            "Node.js v26.10.0\n"
        ),
    )


class E2ENpmNativeCacheTests(unittest.TestCase):
    def test_real_enve_locks_share_identical_runtime_closures(self) -> None:
        env_dir = _OVERLAY / ".enact" / "env"
        prod = env_dir / "nodejs-rust" / "enve.lock"
        cons = env_dir / "e2e" / "enve.lock"
        for plat in ("x86_64-linux", "aarch64-linux"):
            prod_c = _MOD.extract_runtime_closures(prod, plat)
            cons_c = _MOD.extract_runtime_closures(cons, plat)
            self.assertGreaterEqual(len(prod_c), 4, f"Expected >=4 shared runtime closures on {plat}: {prod_c}")
            self.assertEqual(prod_c, cons_c, f"Runtime closures diverged between nodejs-rust and e2e on {plat}")

    def test_pack_verify_restore_roundtrip_and_invalidation(self) -> None:
        abi = _MOD.AbiIdentity(os="linux", arch="x86_64", node_modules_abi="145")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            bundle = tmp / "bundle"
            prod_lock, cons_lock = _make_repo_with_addons(repo, link_workspace_graph=True)

            # Unrelated `workerd` in .pnpm must be ignored while transitive `ssh2` & `cpu-features` are packed.
            manifest = _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)
            self.assertEqual(manifest["version"], 3)
            self.assertEqual(len(manifest["files"]), 7)
            self.assertIn("@mongodb-js+zstd@7.0.0|@mongodb-js/zstd", manifest["entries"])
            self.assertIn("ssh2@1.16.0|ssh2", manifest["entries"])
            self.assertIn("cpu-features@0.0.10|cpu-features", manifest["entries"])
            self.assertNotIn("workerd", manifest["packages"])

            # Consumer repo has package dirs from `pnpm install --ignore-scripts` (no .node files yet).
            shard = tmp / "shard"
            _write(shard / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
            _write(shard / "pnpm-workspace.yaml", _WORKSPACE_YAML)
            _write(shard / "nodejs" / "package.json", '{"name": "@posthog/nodejs"}\n')
            shard_lock = shard / ".enact" / "env" / "e2e" / "enve.lock"
            _make_lock(shard_lock, _BASE_CLOSURES)
            for rel in manifest["files"]:
                parts = Path(rel).parts
                pkg_dir = shard / "node_modules" / ".pnpm" / parts[0] / parts[1] / parts[2]
                if parts[2].startswith("@"):
                    pkg_dir = pkg_dir / parts[3]
                pkg_dir.mkdir(parents=True, exist_ok=True)

            ok, reason, nbytes = _MOD.restore_bundle(shard, shard_lock, bundle, abi=abi, runner=_ok_runner)
            self.assertTrue(ok, reason)
            self.assertGreater(nbytes, 0)
            self.assertEqual(
                (shard / "node_modules/.pnpm/node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node").read_bytes(),
                b"\x7fELF-rdkafka",
            )

            # 1. Node ABI mismatch fails closed.
            ok_abi, r_abi, _ = _MOD.verify_bundle(
                shard, shard_lock, bundle, abi=_MOD.AbiIdentity("linux", "x86_64", "137")
            )
            self.assertFalse(ok_abi)
            self.assertEqual(r_abi, "abi_mismatch")

            # 2. Runtime rdkafka closure drift fails closed.
            drifted_lock = tmp / "drifted.lock"
            _make_lock(
                drifted_lock,
                [c.replace("hsp9h81siywrp6a0fmx1apyivibdf41s", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa") for c in _BASE_CLOSURES],
            )
            ok_cl, r_cl, _ = _MOD.verify_bundle(shard, drifted_lock, bundle, abi=abi)
            self.assertFalse(ok_cl)
            self.assertEqual(r_cl, "runtime_closure_mismatch")

            # 3. Lockfile edit fails closed.
            _write(shard / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n# edited\n")
            ok_lk, r_lk, _ = _MOD.verify_bundle(shard, shard_lock, bundle, abi=abi)
            self.assertFalse(ok_lk)
            self.assertEqual(r_lk, "key_mismatch")
            _write(shard / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")

            # 4. Node require(...) failure reports the real Error line, NOT `Node.js v26.10.0`.
            ok_ld, r_ld, _ = _MOD.restore_bundle(shard, shard_lock, bundle, abi=abi, runner=_fail_runner_with_footer)
            self.assertFalse(ok_ld)
            self.assertIn("ERR_DLOPEN_FAILED", r_ld)
            self.assertNotIn("Node.js v26.10.0", r_ld)

            # 5. Tampered .node checksum fails closed.
            tampered = next((bundle / "files").rglob("*.node"))
            tampered.write_bytes(b"TAMPERED-BYTES-LONGER")
            ok_chk, r_chk, _ = _MOD.verify_bundle(shard, shard_lock, bundle, abi=abi)
            self.assertFalse(ok_chk)
            self.assertTrue(r_chk.startswith(("size_mismatch:", "checksum_mismatch:")), r_chk)

    def test_two_re2_versions_cannot_mask_missing_binary_in_pack_restore_or_verify_load(self) -> None:
        abi = _MOD.AbiIdentity(os="linux", arch="x86_64", node_modules_abi="145")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            bundle = tmp / "bundle"
            prod_lock, cons_lock = _make_repo_with_addons(repo, link_workspace_graph=True)

            # First pack cleanly with only re2@1.22.1 installed.
            _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)

            # Now install a SECOND version `re2@1.24.1` reachable via a transitive dep, WITHOUT a `.node` binary!
            pnpm = repo / "node_modules" / ".pnpm"
            (pnpm / "re2@1.24.1/node_modules/re2").mkdir(parents=True, exist_ok=True)
            _link_pkg(pnpm / "ssh2@1.16.0/node_modules", "re2", pnpm / "re2@1.24.1/node_modules/re2")

            # 1. pack_bundle MUST fail citing re2@1.24.1 (re2@1.22.1 cannot mask it!).
            with self.assertRaisesRegex(RuntimeError, r"re2@1\.24\.1/re2"):
                _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)

            # 2. verify_node_module_loads (standalone verify-load) MUST fail citing re2@1.24.1.
            ok_vl, detail_vl = _MOD.verify_node_module_loads(repo, runner=_ok_runner)
            self.assertFalse(ok_vl)
            self.assertIn("re2@1.24.1/re2", detail_vl)

            # 3. restore_bundle with the 1-version bundle MUST fail citing missing re2@1.24.1!
            ok_rs, detail_rs, _ = _MOD.restore_bundle(repo, cons_lock, bundle, abi=abi, runner=_ok_runner)
            self.assertFalse(ok_rs)
            self.assertIn("re2@1.24.1/re2", detail_rs)

            # 4. Once re2@1.24.1 has its binary too, BOTH versions are packed and probed from their own paths.
            _write(pnpm / "re2@1.24.1/node_modules/re2/build/Release/re2.node", b"\x7fELF-re2-124")
            captured_cmds: list[list[str]] = []

            def _capture_runner(cmd, **kw):
                captured_cmds.append(cmd)
                return _ok_runner(cmd, **kw)

            m2 = _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_capture_runner)
            self.assertIn("re2@1.22.1|re2", m2["entries"])
            self.assertIn("re2@1.24.1|re2", m2["entries"])
            probe_script = captured_cmds[-1][2]
            self.assertIn("re2@1.22.1/node_modules/re2", probe_script)
            self.assertIn("re2@1.24.1/node_modules/re2", probe_script)
            self.assertIn("ssh2@1.16.0/node_modules/ssh2", probe_script)
            self.assertIn("cpu-features@0.0.10/node_modules/cpu-features", probe_script)

    def test_unaccounted_allow_builds_package_or_missing_zstd_fails_closed(self) -> None:
        abi = _MOD.AbiIdentity(os="linux", arch="x86_64", node_modules_abi="145")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            bundle = tmp / "bundle"
            prod_lock, cons_lock = _make_repo_with_addons(repo)

            # Control 1: removing @mongodb-js/zstd's .node binary while package is installed fails pack_bundle.
            zstd_node = repo / "node_modules/.pnpm/@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64/zstd.node"
            zstd_node.unlink()
            with self.assertRaisesRegex(RuntimeError, "@mongodb-js/zstd"):
                _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)
            zstd_node.write_bytes(b"\x7fELF-zstd")

            # Control 2: adding a brand-new allowBuilds package installed without a .node binary fails pack_bundle.
            _write(repo / "pnpm-workspace.yaml", _WORKSPACE_YAML + "    brand-new-native: true\n")
            (repo / "node_modules/.pnpm/brand-new-native@1.0.0/node_modules/brand-new-native").mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, "brand-new-native"):
                _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)

            # Control 2b: an OPTIONAL_DEP_BINARY_PACKAGES entry WITHOUT its platform optionalDep installed fails closed.
            _write(repo / "pnpm-workspace.yaml", _WORKSPACE_YAML + "    '@parcel/watcher': true\n")
            _write(
                repo / "node_modules/.pnpm/@parcel+watcher@2.5.1/node_modules/@parcel/watcher/package.json",
                json.dumps({"name": "@parcel/watcher", "optionalDependencies": {"@parcel/watcher-linux-x64-glibc": "2.5.1"}}),
            )
            with self.assertRaisesRegex(RuntimeError, "@parcel/watcher"):
                _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)
            # Installing its platform optionalDep satisfies the guard without needing a lifecycle script.
            (repo / "node_modules/.pnpm/@parcel+watcher@2.5.1/node_modules/@parcel/watcher-linux-x64-glibc").mkdir(parents=True)
            _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)

            # Control 3: a shard that has an installed allowBuilds package absent from the bundle fails restore_bundle.
            _write(repo / "pnpm-workspace.yaml", _WORKSPACE_YAML)
            _MOD.pack_bundle(repo, prod_lock, bundle, abi=abi, runner=_ok_runner)
            m_path = bundle / "manifest.json"
            doc = json.loads(m_path.read_text(encoding="utf-8"))
            doc["entries"] = [e for e in doc["entries"] if not e.endswith("|@mongodb-js/zstd")]
            doc["packages"] = [p for p in doc["packages"] if p != "@mongodb-js/zstd"]
            m_path.write_text(json.dumps(doc), encoding="utf-8")
            ok, reason, _ = _MOD.restore_bundle(repo, cons_lock, bundle, abi=abi, runner=_ok_runner)
            self.assertFalse(ok)
            self.assertIn("@mongodb-js/zstd", reason)

    def test_ci_cue_has_no_cache_pack_true_custom_caches(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        self.assertIsNone(
            re.search(r"cache_pack:\s*true\b", ci_text),
            ".enact/ci.cue must not declare any cache_pack: true custom cache under indexed_packs",
        )

    def test_setup_e2e_runner_hit_fallback_poisoned_and_unmanaged_local_protection(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            for fname in ("setup_e2e_runner.sh", "e2e_npm_native_cache.py"):
                dst = repo / "showcase" / "scripts" / fname
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text((_SCRIPTS / fname).read_text(encoding="utf-8"), encoding="utf-8")
                dst.chmod(0o755)
            _write(repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
            _write(repo / "pnpm-workspace.yaml", _WORKSPACE_YAML)
            _write(repo / "nodejs" / "package.json", '{"name": "@posthog/nodejs"}\n')
            (repo / "frontend").mkdir(parents=True, exist_ok=True)
            _write(repo / ".enact" / "env" / "nodejs-rust" / "enve.cue", "package enve\n")
            _make_lock(repo / ".enact" / "env" / "nodejs-rust" / "enve.lock", _BASE_CLOSURES)
            _make_lock(repo / ".enact" / "env" / "e2e" / "enve.lock", _BASE_CLOSURES)
            _write(repo / ".enact" / "e2e-frontend-shims" / "package.json", '{"name": "shims"}\n')

            # Pack a valid bundle into .enact/state/live-bin/e2e/npm-native-addons
            abi = _MOD.AbiIdentity(os="linux", arch="x86_64", node_modules_abi="145")
            pnpm_src = repo / "node_modules" / ".pnpm"
            _write(pnpm_src / "@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64/zstd.node", b"\x7fELF-zstd")
            _write(pnpm_src / "node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node", b"\x7fELF-rdkafka")
            _write(pnpm_src / "re2@1.22.1/node_modules/re2/build/Release/re2.node", b"\x7fELF-re2")
            bundle = repo / ".enact" / "state" / "live-bin" / "e2e" / "npm-native-addons"
            _MOD.pack_bundle(repo, repo / ".enact/env/nodejs-rust/enve.lock", bundle, abi=abi, runner=_ok_runner)
            shutil.rmtree(repo / "node_modules")

            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            log_file = tmp / "calls.log"
            built_marker = tmp / "native_built.marker"
            _write(
                stub_bin / "node",
                f"#!/usr/bin/env bash\n"
                f"if [ \"${{1:-}}\" = \"-p\" ]; then echo 145; exit 0; fi\n"
                f"if [ \"${{FAKE_NODE_FAIL_UNTIL_REBUILT:-0}}\" = \"1\" ] && [ ! -f \"{built_marker}\" ]; then\n"
                f"  echo 'Error: ERR_DLOPEN_FAILED' >&2\n"
                f"  echo 'Node.js v26.10.0' >&2\n"
                f"  exit 1\n"
                f"fi\n"
                f"echo verified:@mongodb-js/zstd,node-rdkafka,re2\n",
            )
            _write(
                stub_bin / "pnpm",
                f"#!/usr/bin/env bash\n"
                f"echo \"pnpm $*\" >> {log_file}\n"
                f"mkdir -p \"{repo}/node_modules/.pnpm/@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64\"\n"
                f"mkdir -p \"{repo}/node_modules/.pnpm/node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release\"\n"
                f"mkdir -p \"{repo}/node_modules/.pnpm/re2@1.22.1/node_modules/re2/build/Release\"\n"
                f"mkdir -p \"{repo}/nodejs/node_modules/node-rdkafka\"\n"
                f"mkdir -p \"{repo}/playwright/node_modules/.bin\"\n"
                f"touch \"{repo}/playwright/node_modules/.bin/playwright\" && chmod +x \"{repo}/playwright/node_modules/.bin/playwright\"\n"
                f"mkdir -p \"{repo}/.enact/e2e-frontend-shims/node_modules/kea-router\"\n"
                f"case \"$*\" in\n"
                f"  *--ignore-scripts*) ;;\n"
                f"  *--force*)\n"
                f"    printf 'ELF' > \"{repo}/node_modules/.pnpm/@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64/zstd.node\"\n"
                f"    printf 'ELF' > \"{repo}/node_modules/.pnpm/node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node\"\n"
                f"    printf 'ELF' > \"{repo}/node_modules/.pnpm/re2@1.22.1/node_modules/re2/build/Release/re2.node\"\n"
                f"    touch \"{built_marker}\" ;;\n"
                f"  *)\n"
                f"    if [ \"${{FAKE_PNPM_NEEDS_FORCE_FOR_REBUILD:-0}}\" != \"1\" ]; then\n"
                f"      printf 'ELF' > \"{repo}/node_modules/.pnpm/@mongodb-js+zstd@7.0.0/node_modules/@mongodb-js/zstd/prebuilds/linux-x64/zstd.node\"\n"
                f"      printf 'ELF' > \"{repo}/node_modules/.pnpm/node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node\"\n"
                f"      printf 'ELF' > \"{repo}/node_modules/.pnpm/re2@1.22.1/node_modules/re2/build/Release/re2.node\"\n"
                f"      touch \"{built_marker}\"\n"
                f"    fi ;;\n"
                f"esac\n",
            )
            _write(
                stub_bin / "enve",
                f"#!/usr/bin/env bash\necho \"enve $*\" >> {log_file}\nwhile [ \"$#\" -gt 0 ] && [ \"$1\" != \"--\" ]; do shift; done\nshift\nexec \"$@\"\n",
            )
            for name in ("node", "pnpm", "enve"):
                (stub_bin / name).chmod(stat.S_IRWXU)

            base_env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
            env = {
                **base_env,
                "PATH": f"{stub_bin}:{base_env.get('PATH', '')}",
                "ENACT_E2E_NATIVE_OS": "linux",
                "ENACT_E2E_NATIVE_ARCH": "x86_64",
                "ENACT_E2E_NATIVE_NODE_ABI": "145",
            }
            # 1. Warm hit: uses --ignore-scripts, never invokes enve, writes managed marker.
            subprocess.run(["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")], cwd=repo, env=env, check=True)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("--ignore-scripts", calls)
            self.assertNotIn("enve ", calls)
            self.assertTrue((repo / "node_modules" / ".enact-e2e-managed").is_file())
            self.assertTrue(
                (repo / "node_modules/.pnpm/node-rdkafka@3.6.1/node_modules/node-rdkafka/build/Release/node-librdkafka.node").is_file()
            )

            # 2. Post-copy load failure after --ignore-scripts: forces hermetic --force rebuild & re-probes!
            shutil.rmtree(repo / "node_modules")
            shutil.rmtree(repo / "nodejs" / "node_modules")
            shutil.rmtree(repo / "playwright" / "node_modules")
            built_marker.unlink(missing_ok=True)
            log_file.write_text("", encoding="utf-8")
            env_load_fail = {
                **env,
                "FAKE_NODE_FAIL_UNTIL_REBUILT": "1",
                "FAKE_PNPM_NEEDS_FORCE_FOR_REBUILD": "1",
            }
            subprocess.run(["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")], cwd=repo, env=env_load_fail, check=True)
            fb_calls = log_file.read_text(encoding="utf-8")
            self.assertIn("--ignore-scripts", fb_calls)
            self.assertIn("enve run --locked -f", fb_calls)
            self.assertIn("--force", fb_calls)
            self.assertTrue(built_marker.is_file())

            # 3. Second invocation against a poisoned managed tree (dirs + .enact-e2e-managed exist, verify-load fails):
            # MUST force hermetic --force rebuild!
            built_marker.unlink(missing_ok=True)
            log_file.write_text("", encoding="utf-8")
            subprocess.run(["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")], cwd=repo, env=env_load_fail, check=True)
            poison_calls = log_file.read_text(encoding="utf-8")
            self.assertIn("enve run --locked -f", poison_calls)
            self.assertIn("--force", poison_calls)
            self.assertNotIn("--ignore-scripts", poison_calls)
            self.assertTrue(built_marker.is_file())

            # 4a. Healthy unmanaged local developer tree (no .enact-e2e-managed, GITHUB_ACTIONS unset,
            #     playwright + node-rdkafka + working native addons): uses tree as-is, runs 0 pnpm calls,
            #     and NEVER writes .enact-e2e-managed!
            (repo / "node_modules" / ".enact-e2e-managed").unlink()
            log_file.write_text("", encoding="utf-8")
            subprocess.run(["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")], cwd=repo, env=env, check=True)
            self.assertEqual(log_file.read_text(encoding="utf-8"), "")
            self.assertFalse((repo / "node_modules" / ".enact-e2e-managed").exists())

            # 4. Unmanaged local developer tree (no .enact-e2e-managed, GITHUB_ACTIONS unset) with broken native addon:
            # MUST NOT run `pnpm --force` over their tree — fails closed with real error!
            built_marker.unlink(missing_ok=True)
            log_file.write_text("", encoding="utf-8")
            unmanaged = subprocess.run(
                ["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")],
                cwd=repo,
                env=env_load_fail,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(unmanaged.returncode, 0)
            self.assertIn("ERR_DLOPEN_FAILED", unmanaged.stderr)
            self.assertIn("refusing to --force overwrite unmanaged local node_modules", unmanaged.stderr)
            self.assertEqual(log_file.read_text(encoding="utf-8"), "")

            # 4b. Partial unmanaged local developer tree (existing node_modules with a sentinel dev dep,
            #     no .enact-e2e-managed, GITHUB_ACTIONS unset, missing playwright):
            #     MUST refuse BEFORE any filtered pnpm install, write NO marker, and leave sentinel intact!
            shutil.rmtree(repo / "playwright" / "node_modules")
            sentinel = repo / "node_modules" / "dev-sentinel-pkg" / "index.js"
            _write(sentinel, "module.exports = 'keep-me';\n")
            log_file.write_text("", encoding="utf-8")
            partial = subprocess.run(
                ["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(partial.returncode, 0)
            self.assertIn("refusing to run filtered E2E pnpm install over unmanaged local node_modules", partial.stderr)
            self.assertEqual(log_file.read_text(encoding="utf-8"), "")
            self.assertFalse((repo / "node_modules" / ".enact-e2e-managed").exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "module.exports = 'keep-me';\n")

            # 5. Cold miss (corrupted manifest): falls back to enve run -f nodejs-rust/enve.cue without --ignore-scripts
            shutil.rmtree(repo / "node_modules")
            shutil.rmtree(repo / "nodejs" / "node_modules")
            shutil.rmtree(repo / "playwright" / "node_modules", ignore_errors=True)
            log_file.write_text("", encoding="utf-8")
            (bundle / "manifest.json").write_text("{corrupt", encoding="utf-8")
            subprocess.run(["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")], cwd=repo, env=env, check=True)
            cold_calls = log_file.read_text(encoding="utf-8")
            self.assertIn("enve run --locked -f", cold_calls)
            self.assertIn("nodejs-rust/enve.cue", cold_calls)
            self.assertNotIn("--ignore-scripts", cold_calls)


if __name__ == "__main__":
    unittest.main()

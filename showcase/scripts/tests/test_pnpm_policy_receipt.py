"""Unit tests for shared root pnpm-lock.yaml policy receipt (--trust-lockfile fail-closed contract)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_OVERLAY = Path(__file__).resolve().parents[3]
_SCRIPTS = _OVERLAY / "showcase" / "scripts"
_SPEC = importlib.util.spec_from_file_location("pnpm_policy_receipt_test", _SCRIPTS / "pnpm_policy_receipt.py")
assert _SPEC and _SPEC.loader
_PPR = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _PPR
_SPEC.loader.exec_module(_PPR)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_repo(root: Path) -> None:
    _write(root / "pnpm-lock.yaml", "lockfileVersion: '9.0'\npackages: {}\n")
    _write(root / "pnpm-workspace.yaml", "trustPolicy: no-downgrade\nminimumReleaseAge: 10080\n")
    _write(root / "nodejs" / "package.json", '{"name": "@posthog/nodejs"}\n')
    (root / "frontend").mkdir(parents=True, exist_ok=True)
    _write(root / ".enact" / "e2e-frontend-shims" / "package.json", '{"name": "shims"}\n')
    _write(root / ".enact" / "e2e-frontend-shims" / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")


class PnpmPolicyReceiptTests(unittest.TestCase):
    def test_verify_and_write_never_trusts_or_goes_offline_and_cleans_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _make_repo(repo)
            receipt = repo / ".enact" / "state" / "live-bin" / "e2e" / "root-lockfile-policy.json"

            seen_cmds: list[list[str]] = []
            seen_envs: list[dict[str, str]] = []

            def fake_ok(cmd, **kw):
                argv = list(cmd)
                seen_cmds.append(argv)
                seen_envs.append(dict(kw.get("env") or {}))
                if argv[:2] == ["pnpm", "--version"]:
                    return subprocess.CompletedProcess(argv, 0, stdout="11.28.5\n", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

            doc = _PPR.verify_and_write_receipt(
                repo,
                receipt,
                env={
                    "npm_config_trust_lockfile": "true",
                    "PNPM_TRUST_LOCKFILE": "1",
                    "NPM_CONFIG_REGISTRY": "https://user:TOP_SECRET_TOKEN@private.registry.test/",
                },
                runner=fake_ok,
            )
            self.assertEqual(doc["status"], "verified")
            self.assertTrue(receipt.is_file())
            raw_receipt = receipt.read_text(encoding="utf-8")
            self.assertNotIn("TOP_SECRET_TOKEN", raw_receipt)
            self.assertNotIn("private.registry.test", raw_receipt)
            self.assertEqual(doc["policy_env_keys"], ["NPM_CONFIG_REGISTRY"])
            self.assertEqual(len(str(doc["policy_env_sha256"])), 64)
            install_cmds = [c for c in seen_cmds if "install" in c]
            self.assertEqual(len(install_cmds), 1)
            self.assertIn("--frozen-lockfile", install_cmds[0])
            self.assertIn("--lockfile-only", install_cmds[0])
            self.assertIn("--config.trust-lockfile=false", install_cmds[0])
            self.assertNotIn("--trust-lockfile", install_cmds[0])
            self.assertNotIn("--offline", install_cmds[0])
            self.assertNotIn("npm_config_trust_lockfile", seen_envs[-1])
            self.assertNotIn("PNPM_TRUST_LOCKFILE", seen_envs[-1])

            # If a subsequent policy check fails, the old receipt MUST be deleted (never left stale).
            def fake_fail(cmd, **kw):
                argv = list(cmd)
                if argv[:2] == ["pnpm", "--version"]:
                    return subprocess.CompletedProcess(argv, 0, stdout="11.28.5\n", stderr="")
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ERR_PNPM_TRUST_DOWNGRADE\n")

            with self.assertRaisesRegex(RuntimeError, "policy verification failed"):
                _PPR.verify_and_write_receipt(repo, receipt, env={}, runner=fake_fail)
            self.assertFalse(receipt.exists(), "Failed policy check must remove any pre-existing receipt")

    def test_check_receipt_matches_and_fails_closed_on_every_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _make_repo(repo)
            receipt = repo / ".enact" / "state" / "live-bin" / "e2e" / "root-lockfile-policy.json"

            def ver_runner(ver: str):
                def _run(cmd, **kw):
                    argv = list(cmd)
                    if argv[:2] == ["pnpm", "--version"]:
                        return subprocess.CompletedProcess(argv, 0, stdout=f"{ver}\n", stderr="")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                return _run

            _PPR.verify_and_write_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))

            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertTrue(ok, msg)

            # 1. Warm build outputs + mutated pnpm-workspace.yaml policy -> fails closed.
            _write(repo / "pnpm-workspace.yaml", "trustPolicy: no-downgrade\nminimumReleaseAge: 20160\n")
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertFalse(ok)
            self.assertIn("workspace_policy_changed", msg)
            _write(repo / "pnpm-workspace.yaml", "trustPolicy: no-downgrade\nminimumReleaseAge: 10080\n")

            # 2. Mutated pnpm-lock.yaml -> fails closed.
            _write(repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\npackages: {a: {}}\n")
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertFalse(ok)
            self.assertIn("lockfile_changed", msg)
            _write(repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\npackages: {}\n")

            # 3. Added .npmrc -> fails closed.
            _write(repo / ".npmrc", "registry=https://evil.example/\n")
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertFalse(ok)
            self.assertIn("npmrc_changed", msg)
            (repo / ".npmrc").unlink()

            # 4. Different pnpm --version -> fails closed.
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.29.0"))
            self.assertFalse(ok)
            self.assertIn("pnpm_version_mismatch", msg)

            # 5. Corrupt JSON receipt -> fails closed.
            receipt.write_text("{not-json", encoding="utf-8")
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertFalse(ok)
            self.assertIn("corrupt_receipt", msg)

            # 6. Missing receipt -> fails closed.
            receipt.unlink()
            ok, msg = _PPR.check_receipt(repo, receipt, env={}, runner=ver_runner("11.28.5"))
            self.assertFalse(ok)
            self.assertIn("missing_receipt", msg)

    def test_setup_e2e_runner_trust_lockfile_gating_and_shim_always_verified(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _make_repo(repo)
            for fname in ("setup_e2e_runner.sh", "pnpm_policy_receipt.py"):
                dst = repo / "showcase" / "scripts" / fname
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text((_SCRIPTS / fname).read_text(encoding="utf-8"), encoding="utf-8")
                dst.chmod(0o755)

            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            calls_log = tmp / "pnpm_calls.log"
            _write(
                stub_bin / "pnpm",
                f"#!/usr/bin/env bash\n"
                f"if [ \"${{1:-}}\" = \"--version\" ]; then echo 11.28.5; exit 0; fi\n"
                f"echo \"$*\" >> {calls_log}\n"
                f"case \"$*\" in\n"
                f"  *e2e-frontend-shims*)\n"
                f"    mkdir -p \"{repo}/.enact/e2e-frontend-shims/node_modules/kea-router\" ;;\n"
                f"  *)\n"
                f"    mkdir -p \"{repo}/nodejs/node_modules/node-rdkafka\"\n"
                f"    mkdir -p \"{repo}/playwright/node_modules/.bin\"\n"
                f"    touch \"{repo}/playwright/node_modules/.bin/playwright\" && chmod +x \"{repo}/playwright/node_modules/.bin/playwright\" ;;\n"
                f"esac\n",
            )
            (stub_bin / "pnpm").chmod(stat.S_IRWXU)

            env = {**os.environ, "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}"}
            receipt = repo / ".enact" / "state" / "live-bin" / "e2e" / "root-lockfile-policy.json"

            def _run_setup() -> tuple[list[str], str]:
                shutil.rmtree(repo / "nodejs" / "node_modules", ignore_errors=True)
                shutil.rmtree(repo / "playwright" / "node_modules", ignore_errors=True)
                shutil.rmtree(repo / ".enact" / "e2e-frontend-shims" / "node_modules", ignore_errors=True)
                calls_log.write_text("", encoding="utf-8")
                proc = subprocess.run(
                    ["bash", str(repo / "showcase/scripts/setup_e2e_runner.sh")],
                    cwd=repo,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return calls_log.read_text(encoding="utf-8").splitlines(), proc.stderr

            # Case A: matching receipt -> root install gets --trust-lockfile; shim NEVER gets it.
            subprocess.run(
                [sys.executable, str(repo / "showcase/scripts/pnpm_policy_receipt.py"), "verify-and-write", "--repo", str(repo), "--out", str(receipt)],
                cwd=repo,
                env=env,
                check=True,
            )
            lines, stderr = _run_setup()
            root_calls = [l for l in lines if "--filter=@posthog/nodejs..." in l]
            shim_calls = [l for l in lines if "e2e-frontend-shims" in l]
            self.assertEqual(len(root_calls), 1)
            self.assertEqual(len(shim_calls), 1)
            self.assertIn("--trust-lockfile", root_calls[0])
            self.assertNotIn("--trust-lockfile", shim_calls[0], "Shim install must NEVER pass --trust-lockfile")
            self.assertIn("enabling --trust-lockfile", stderr)

            # Case B: warm build outputs + mutated pnpm-workspace.yaml -> fails closed (no --trust-lockfile).
            _write(repo / "pnpm-workspace.yaml", "trustPolicy: no-downgrade\nminimumReleaseAge: 99999\n")
            lines, stderr = _run_setup()
            root_calls = [l for l in lines if "--filter=@posthog/nodejs..." in l]
            shim_calls = [l for l in lines if "e2e-frontend-shims" in l]
            self.assertNotIn("--trust-lockfile", root_calls[0])
            self.assertNotIn("--trust-lockfile", shim_calls[0])
            self.assertIn("verifying root lockfile in shard", stderr)
            _write(repo / "pnpm-workspace.yaml", "trustPolicy: no-downgrade\nminimumReleaseAge: 10080\n")

            # Case C: mutated pnpm-lock.yaml -> fails closed.
            _write(repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\npackages: {mutated: {}}\n")
            lines, stderr = _run_setup()
            self.assertNotIn("--trust-lockfile", [l for l in lines if "--filter=@posthog/nodejs..." in l][0])
            _write(repo / "pnpm-lock.yaml", "lockfileVersion: '9.0'\npackages: {}\n")

            # Case D: missing receipt -> fails closed.
            receipt.unlink()
            lines, stderr = _run_setup()
            self.assertNotIn("--trust-lockfile", [l for l in lines if "--filter=@posthog/nodejs..." in l][0])
            self.assertIn("missing_receipt", stderr)

    def test_cli_rejects_symlink_receipt_for_both_check_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _make_repo(repo)
            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            _write(
                stub_bin / "pnpm",
                "#!/usr/bin/env bash\nif [ \"${1:-}\" = \"--version\" ]; then echo 11.28.5; exit 0; fi\nexit 0\n",
            )
            (stub_bin / "pnpm").chmod(stat.S_IRWXU)
            env = {**os.environ, "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}"}

            real_receipt = tmp / "outside_real_receipt.json"
            subprocess.run(
                [sys.executable, str(_SCRIPTS / "pnpm_policy_receipt.py"), "verify-and-write", "--repo", str(repo), "--out", str(real_receipt)],
                cwd=repo,
                env=env,
                check=True,
            )
            sym_receipt = repo / ".enact" / "state" / "live-bin" / "e2e" / "root-lockfile-policy.json"
            sym_receipt.parent.mkdir(parents=True, exist_ok=True)
            sym_receipt.symlink_to(real_receipt)

            # CLI check must refuse the symlink receipt (must NOT .resolve() before is_symlink()).
            chk = subprocess.run(
                [sys.executable, str(_SCRIPTS / "pnpm_policy_receipt.py"), "check", "--repo", str(repo), "--receipt", str(sym_receipt)],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(chk.returncode, 0)
            self.assertIn("symlink_receipt", chk.stdout + chk.stderr)

            # CLI verify-and-write must refuse the symlink without deleting or overwriting the outside target.
            before_bytes = real_receipt.read_bytes()
            wr = subprocess.run(
                [sys.executable, str(_SCRIPTS / "pnpm_policy_receipt.py"), "verify-and-write", "--repo", str(repo), "--out", str(sym_receipt)],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(wr.returncode, 0)
            self.assertTrue(real_receipt.is_file(), "symlink target must not be unlinked")
            self.assertEqual(real_receipt.read_bytes(), before_bytes)

    def test_real_pnpm_minimum_release_age_violation_fails_without_receipt_even_with_npmrc_override(self) -> None:
        pnpm_bin = shutil.which("pnpm")
        if not pnpm_bin:
            self.skipTest("pnpm not on PATH")
        import datetime
        import http.server
        import threading

        now_iso = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=60)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        old_iso = "2020-01-01T00:00:00.000Z"
        state = {"ts": now_iso}

        class _RegHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                pkg = self.path.lstrip("/")
                if pkg == "tiny-fresh-pkg":
                    ts = state["ts"]
                    body = json.dumps(
                        {
                            "name": "tiny-fresh-pkg",
                            "versions": {
                                "1.0.0": {
                                    "name": "tiny-fresh-pkg",
                                    "version": "1.0.0",
                                    "dist": {
                                        "tarball": f"http://127.0.0.1:{self.server.server_port}/tiny-fresh-pkg/-/tiny-fresh-pkg-1.0.0.tgz",
                                        "integrity": "sha512-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==",
                                    },
                                }
                            },
                            "time": {"created": ts, "modified": ts, "1.0.0": ts},
                        }
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RegHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo = tmp / "repo"
                _write(repo / "package.json", '{"name":"root","private":true}\n')
                _write(
                    repo / "nodejs" / "package.json",
                    '{"name":"@posthog/nodejs","version":"1.0.0","dependencies":{"tiny-fresh-pkg":"1.0.0"}}\n',
                )
                _write(repo / "pnpm-workspace.yaml", "packages:\n  - nodejs\nminimumReleaseAge: 10080\n")
                # Set trust-lockfile=true in .npmrc to verify --config.trust-lockfile=false overrides it.
                _write(repo / ".npmrc", f"registry=http://127.0.0.1:{srv.server_port}/\ntrust-lockfile=true\n")
                _write(
                    repo / "pnpm-lock.yaml",
                    "lockfileVersion: '9.0'\n"
                    "settings:\n"
                    "  autoInstallPeers: true\n"
                    "  excludeLinksFromLockfile: false\n"
                    "importers:\n"
                    "  .:\n"
                    "    {}\n"
                    "  nodejs:\n"
                    "    dependencies:\n"
                    "      tiny-fresh-pkg:\n"
                    "        specifier: 1.0.0\n"
                    "        version: 1.0.0\n"
                    "packages:\n"
                    "  tiny-fresh-pkg@1.0.0:\n"
                    "    resolution: {integrity: sha512-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==}\n"
                    "snapshots:\n"
                    "  tiny-fresh-pkg@1.0.0: {}\n",
                )
                receipt = repo / ".enact" / "state" / "live-bin" / "e2e" / "root-lockfile-policy.json"

                # 1. Policy violation (published 60s ago) MUST fail even with trust-lockfile=true in .npmrc
                #    and MUST NOT emit a receipt.
                home_bad = tmp / "home_bad"
                home_bad.mkdir()
                env_bad = {**os.environ, "HOME": str(home_bad), "XDG_CACHE_HOME": str(home_bad / ".cache")}
                bad = subprocess.run(
                    [sys.executable, str(_SCRIPTS / "pnpm_policy_receipt.py"), "verify-and-write", "--repo", str(repo), "--out", str(receipt)],
                    cwd=repo,
                    env=env_bad,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(bad.returncode, 0, bad.stdout + bad.stderr)
                self.assertIn("ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION", bad.stdout + bad.stderr)
                self.assertFalse(receipt.exists())

                # 2. Control: aged package (2020) passes with fresh cache and writes a valid receipt.
                state["ts"] = old_iso
                home_ok = tmp / "home_ok"
                home_ok.mkdir()
                env_ok = {**os.environ, "HOME": str(home_ok), "XDG_CACHE_HOME": str(home_ok / ".cache")}
                good = subprocess.run(
                    [sys.executable, str(_SCRIPTS / "pnpm_policy_receipt.py"), "verify-and-write", "--repo", str(repo), "--out", str(receipt)],
                    cwd=repo,
                    env=env_ok,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
                self.assertTrue(receipt.is_file())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_build_e2e_runs_policy_receipt_outside_build_once(self) -> None:
        text = (_SCRIPTS / "build_e2e.sh").read_text(encoding="utf-8")
        # Must appear in the ENACT_JOB=build block, after build_once.sh e2e-nodejs-build.
        idx_build_once = text.index("build_once.sh e2e-nodejs-build")
        idx_policy = text.index("pnpm_policy_receipt.py verify-and-write")
        self.assertGreater(idx_policy, idx_build_once)


if __name__ == "__main__":
    unittest.main()

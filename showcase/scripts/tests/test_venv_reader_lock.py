from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SETUP_PYTHON_SH = Path(__file__).resolve().parents[1] / "setup_python.sh"
CLONE_LOG_RE = re.compile(
    r"setup\.sh: venv cache clone hit=(?P<hit>[01]) lock_mode=(?P<mode>\w+) "
    r"lock_wait_ms=(?P<wait>\d+) clone_ms=(?P<clone>\d+)"
)


def _compute_venv_key(py_bin: str, repo: Path, mode: str = "backend") -> str:
    h = hashlib.sha256()
    h.update(f"{mode}\n{py_bin}\n".encode())
    for name in ("uv.lock", "pyproject.toml"):
        digest = hashlib.sha256((repo / name).read_bytes()).hexdigest()
        # Match `sha256sum uv.lock pyproject.toml` / `shasum -a 256` output format: "<hex>  <name>\n"
        h.update(f"{digest}  {name}\n".encode())
    return h.hexdigest()[:16]


def _make_stub_repo(repo: Path) -> None:
    (repo / "posthog" / "settings").mkdir(parents=True)
    (repo / "showcase" / "scripts").mkdir(parents=True)
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'stub'\n", encoding="utf-8")
    (repo / "showcase" / "scripts" / "backend_runtime.py").write_text(
        "import sys\nassert sys.argv[1] == 'record'\n", encoding="utf-8"
    )


def _make_stub_bin(bin_dir: Path, py_bin: str, *, uv_sync_rc: int = 0) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    # Symlink real python3 so `command -v python3` resolves deterministically
    os.symlink(py_bin, bin_dir / "python3")
    uv_stub = bin_dir / "uv"
    uv_stub.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
case "${{1:-}}" in
    venv)
        dest="${{@: -1}}"
        mkdir -p "$dest/bin" "$dest/lib/python3.14/site-packages/demo_pkg"
        printf 'home = %s\\n' "$(dirname "{py_bin}")" > "$dest/pyvenv.cfg"
        ln -sfn "{py_bin}" "$dest/bin/python"
        ln -sfn "{py_bin}" "$dest/bin/python3"
        printf 'ORIGINAL_PKG_BYTES\\n' > "$dest/lib/python3.14/site-packages/demo_pkg/mod.py"
        ;;
    sync)
        exit {uv_sync_rc}
        ;;
    run)
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
""",
        encoding="utf-8",
    )
    uv_stub.chmod(0o755)


def _seed_cache_venv(cache_dir: Path, py_bin: str) -> Path:
    (cache_dir / "bin").mkdir(parents=True)
    pkg = cache_dir / "lib" / "python3.14" / "site-packages" / "demo_pkg"
    pkg.mkdir(parents=True)
    (cache_dir / "pyvenv.cfg").write_text(f"home = {Path(py_bin).parent}\n", encoding="utf-8")
    os.symlink(py_bin, cache_dir / "bin" / "python")
    os.symlink(py_bin, cache_dir / "bin" / "python3")
    mod = pkg / "mod.py"
    mod.write_text("ORIGINAL_PKG_BYTES\n", encoding="utf-8")
    return mod


def _base_env(bin_dir: Path, uv_cache: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(uv_cache.parent),
        "UV_CACHE_DIR": str(uv_cache),
        "ENACT_HOST_CACHE": str(uv_cache.parent),
        "GITHUB_ACTIONS": "true",
    }
    if extra:
        env.update(extra)
    return env


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestVenvReaderLock(unittest.TestCase):
    def test_two_concurrent_readers_overlap_and_block_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo1 = root / "repo1"
            repo2 = root / "repo2"
            _make_stub_repo(repo1)
            _make_stub_repo(repo2)

            real_cp = shutil.which("cp")
            self.assertIsNotNone(real_cp)

            bin_dir = root / "bin"
            _make_stub_bin(bin_dir, sys.executable)
            py_bin = str(bin_dir / "python3")
            key = _compute_venv_key(py_bin, repo1)
            cache_dir = uv_cache / f"venv-v3-{key}"
            _seed_cache_venv(cache_dir, py_bin)

            # Barrier-instrumented cp wrapper so both readers deterministically hold LOCK_SH at once.
            barrier_dir = root / "barrier"
            barrier_dir.mkdir()
            cp_wrap = bin_dir / "cp"
            cp_wrap.write_text(
                f"""#!/usr/bin/env bash
set -euo pipefail
if [ -n "${{TEST_READER_ID:-}}" ]; then
    touch "{barrier_dir}/in.$TEST_READER_ID"
    for _ in $(seq 1 500); do
        [ -f "{barrier_dir}/release" ] && break
        sleep 0.02
    done
fi
exec "{real_cp}" "$@"
""",
                encoding="utf-8",
            )
            cp_wrap.chmod(0o755)

            p1 = subprocess.Popen(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo1,
                env=_base_env(bin_dir, uv_cache, {"TEST_READER_ID": "r1"}),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            p2 = subprocess.Popen(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo2,
                env=_base_env(bin_dir, uv_cache, {"TEST_READER_ID": "r2"}),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            try:
                both_inside = _wait_for(
                    lambda: (barrier_dir / "in.r1").exists() and (barrier_dir / "in.r2").exists(),
                    timeout=10.0,
                )
                self.assertTrue(
                    both_inside,
                    "both readers must enter the clone critical section simultaneously under LOCK_SH",
                )

                lock_file = uv_cache / "locks" / f"venv-v3-{key}.lock"
                self.assertTrue(lock_file.is_file())

                # Start a LOCK_EX writer while both readers hold LOCK_SH; it must block.
                writer_acquired = barrier_dir / "writer.acquired"
                writer = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import fcntl, pathlib, sys\n"
                            "with open(sys.argv[1], 'a+') as f:\n"
                            "    fcntl.flock(f.fileno(), fcntl.LOCK_EX)\n"
                            "    pathlib.Path(sys.argv[2]).write_text('ok')\n"
                        ),
                        str(lock_file),
                        str(writer_acquired),
                    ]
                )
                try:
                    time.sleep(0.2)
                    self.assertFalse(
                        writer_acquired.exists(),
                        "LOCK_EX writer must block while readers hold LOCK_SH",
                    )

                    # Release both readers; writer must acquire LOCK_EX promptly afterwards.
                    (barrier_dir / "release").write_text("go", encoding="utf-8")
                    _, err1 = p1.communicate(timeout=15)
                    _, err2 = p2.communicate(timeout=15)
                    self.assertEqual(p1.returncode, 0, err1)
                    self.assertEqual(p2.returncode, 0, err2)
                    self.assertEqual(writer.wait(timeout=10), 0)
                    self.assertTrue(writer_acquired.exists())

                    for err in (err1, err2):
                        m = CLONE_LOG_RE.search(err)
                        self.assertIsNotNone(m, f"missing clone timing log in: {err!r}")
                        self.assertEqual(m.group("hit"), "1")
                        self.assertEqual(m.group("mode"), "sh")
                finally:
                    if writer.poll() is None:
                        writer.kill()
                        writer.wait()
            finally:
                (barrier_dir / "release").write_text("go", encoding="utf-8")
                for p in (p1, p2):
                    if p.poll() is None:
                        p.kill()
                        p.wait()

    def test_writer_blocks_reader_and_logs_lock_wait_ms_separately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo = root / "repo"
            _make_stub_repo(repo)

            bin_dir = root / "bin"
            _make_stub_bin(bin_dir, sys.executable)
            py_bin = str(bin_dir / "python3")
            key = _compute_venv_key(py_bin, repo)
            cache_dir = uv_cache / f"venv-v3-{key}"
            _seed_cache_venv(cache_dir, py_bin)

            lock_dir = uv_cache / "locks"
            lock_dir.mkdir(parents=True)
            lock_file = lock_dir / f"venv-v3-{key}.lock"

            with open(lock_file, "a+") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                proc = subprocess.Popen(
                    ["bash", str(SETUP_PYTHON_SH), "backend"],
                    cwd=repo,
                    env=_base_env(bin_dir, uv_cache),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                time.sleep(0.25)
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

            _, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, err)
            m = CLONE_LOG_RE.search(err)
            self.assertIsNotNone(m, f"missing clone timing log in: {err!r}")
            self.assertEqual(m.group("hit"), "1")
            self.assertEqual(m.group("mode"), "sh")
            self.assertGreaterEqual(int(m.group("wait")), 120)

    def test_package_mutation_in_one_clone_leaves_cache_and_sibling_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo1 = root / "repo1"
            repo2 = root / "repo2"
            _make_stub_repo(repo1)
            _make_stub_repo(repo2)

            bin_dir = root / "bin"
            _make_stub_bin(bin_dir, sys.executable)
            py_bin = str(bin_dir / "python3")
            key = _compute_venv_key(py_bin, repo1)
            cache_dir = uv_cache / f"venv-v3-{key}"
            cache_mod = _seed_cache_venv(cache_dir, py_bin)

            for repo in (repo1, repo2):
                res = subprocess.run(
                    ["bash", str(SETUP_PYTHON_SH), "backend"],
                    cwd=repo,
                    env=_base_env(bin_dir, uv_cache),
                    capture_output=True,
                    text=True,
                    check=True,
                )
                m = CLONE_LOG_RE.search(res.stderr)
                self.assertIsNotNone(m, res.stderr)
                self.assertEqual(m.group("hit"), "1")

            mod1 = repo1 / ".venv" / "lib" / "python3.14" / "site-packages" / "demo_pkg" / "mod.py"
            mod2 = repo2 / ".venv" / "lib" / "python3.14" / "site-packages" / "demo_pkg" / "mod.py"

            # In-place overwrite (not unlink+replace) so any hardlink aliasing would corrupt cache/sibling.
            with open(mod1, "r+b") as f:
                f.seek(0)
                f.write(b"MUTATED_BY_JOB_1!!\n")
                f.truncate()

            self.assertEqual(mod1.read_text(encoding="utf-8"), "MUTATED_BY_JOB_1!!\n")
            self.assertEqual(cache_mod.read_text(encoding="utf-8"), "ORIGINAL_PKG_BYTES\n")
            self.assertEqual(mod2.read_text(encoding="utf-8"), "ORIGINAL_PKG_BYTES\n")

            st_cache = os.stat(cache_mod)
            st_1 = os.stat(mod1)
            st_2 = os.stat(mod2)
            self.assertNotEqual((st_1.st_dev, st_1.st_ino), (st_cache.st_dev, st_cache.st_ino))
            self.assertNotEqual((st_1.st_dev, st_1.st_ino), (st_2.st_dev, st_2.st_ino))
            self.assertEqual(stat.S_ISREG(st_2.st_mode), True)

    def test_missing_pyvenv_cfg_is_miss_under_lock_sh_and_cleaned_only_on_publish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo_fail = root / "repo_fail"
            repo_ok = root / "repo_ok"
            _make_stub_repo(repo_fail)
            _make_stub_repo(repo_ok)

            bin_fail = root / "bin_fail"
            bin_ok = root / "bin_ok"
            _make_stub_bin(bin_fail, sys.executable, uv_sync_rc=1)
            _make_stub_bin(bin_ok, sys.executable, uv_sync_rc=0)

            # Use identical python3 path (bin_ok) via a shared symlink dir so VENV_KEY matches.
            py_dir = root / "py"
            py_dir.mkdir()
            os.symlink(sys.executable, py_dir / "python3")
            (bin_fail / "python3").unlink()
            (bin_ok / "python3").unlink()
            py_bin = str(py_dir / "python3")

            key = _compute_venv_key(py_bin, repo_fail)
            cache_dir = uv_cache / f"venv-v3-{key}"
            cache_dir.mkdir(parents=True)
            sentinel = cache_dir / "broken-sentinel.txt"
            sentinel.write_text("must not be deleted by LOCK_SH reader\n", encoding="utf-8")

            # Reader sees missing pyvenv.cfg -> clean miss (hit=0), cold uv sync fails before publish.
            env_fail = _base_env(bin_fail, uv_cache)
            env_fail["PATH"] = f"{py_dir}:{env_fail['PATH']}"
            res_fail = subprocess.run(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo_fail,
                env=env_fail,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res_fail.returncode, 0)
            m = CLONE_LOG_RE.search(res_fail.stderr)
            self.assertIsNotNone(m, res_fail.stderr)
            self.assertEqual(m.group("hit"), "0")
            self.assertEqual(m.group("mode"), "sh")
            self.assertTrue(
                sentinel.exists(),
                "LOCK_SH reader block must never delete a broken cache directory",
            )

            # Successful cold install reaches LOCK_EX publish block, which cleans and publishes valid cache.
            env_ok = _base_env(bin_ok, uv_cache)
            env_ok["PATH"] = f"{py_dir}:{env_ok['PATH']}"
            res_ok = subprocess.run(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo_ok,
                env=env_ok,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertFalse(sentinel.exists(), "LOCK_EX publish block must clean broken cache")
            self.assertTrue((cache_dir / "pyvenv.cfg").is_file(), res_ok.stderr)

    def test_prune_skips_shared_locked_oldest_entry_and_prunes_once_unlocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo = root / "repo"
            _make_stub_repo(repo)

            bin_dir = root / "bin"
            _make_stub_bin(bin_dir, sys.executable)
            py_bin = str(bin_dir / "python3")
            active_key = _compute_venv_key(py_bin, repo)
            active_cache = uv_cache / f"venv-v3-{active_key}"

            # Seed 6 entries: oldest + 4 middle entries + active_cache (newest).
            base_ts = time.time() - 600
            oldest = uv_cache / "venv-v3-0000000000000001"
            oldest_mod = _seed_cache_venv(oldest, py_bin)
            os.utime(oldest, (base_ts, base_ts))

            others = []
            for idx in range(4):
                entry = uv_cache / f"venv-v3-000000000000001{idx}"
                _seed_cache_venv(entry, py_bin)
                ts = base_ts + (idx + 1) * 60
                os.utime(entry, (ts, ts))
                others.append(entry)

            _seed_cache_venv(active_cache, py_bin)
            os.utime(active_cache, (base_ts + 500, base_ts + 500))

            lock_dir = uv_cache / "locks"
            lock_dir.mkdir(parents=True, exist_ok=True)
            oldest_lock = lock_dir / f"{oldest.name}.lock"

            # Hold LOCK_SH on oldest (simulating an active reader clone) while another key runs startup pruning.
            with open(oldest_lock, "a+") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_SH)
                res1 = subprocess.run(
                    ["bash", str(SETUP_PYTHON_SH), "backend"],
                    cwd=repo,
                    env=_base_env(bin_dir, uv_cache),
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("lock_mode=sh", res1.stderr)
                self.assertTrue(
                    oldest.is_dir() and oldest_mod.read_text(encoding="utf-8") == "ORIGINAL_PKG_BYTES\n",
                    "prune_venv_cache must skip oldest entry while a reader holds LOCK_SH on its lock",
                )
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

            # Once unlocked, startup pruning from a second run removes the 6th-oldest entry cleanly.
            repo2 = root / "repo2"
            _make_stub_repo(repo2)
            subprocess.run(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo2,
                env=_base_env(bin_dir, uv_cache),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertFalse(oldest.exists(), "unlocked oldest entry beyond newest 5 should be pruned")
            for entry in others + [active_cache]:
                self.assertTrue(entry.is_dir(), f"newest 5 entry {entry.name} must remain")

    def test_e2e_venv_cache_survives_backend_and_backend_e2e_startup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            uv_cache.mkdir()
            repo_be = root / "repo_be"
            repo_e2e = root / "repo_e2e"
            _make_stub_repo(repo_be)
            _make_stub_repo(repo_e2e)

            bin_dir = root / "bin"
            _make_stub_bin(bin_dir, sys.executable)
            py_bin = str(bin_dir / "python3")

            be_key = _compute_venv_key(py_bin, repo_be, mode="backend")
            e2e_key = _compute_venv_key(py_bin, repo_e2e, mode="backend-e2e")
            be_cache = uv_cache / f"venv-v3-{be_key}"
            e2e_cache = uv_cache / f"venv-e2e-v1-{e2e_key}"
            _seed_cache_venv(be_cache, py_bin)
            e2e_mod = _seed_cache_venv(e2e_cache, py_bin)

            # Also verify exact legacy 16-hex dir is cleaned while `venv-e2e-v1-*` survives.
            legacy_dir = uv_cache / "venv-0123456789abcdef"
            legacy_dir.mkdir()

            # 1. Start in `backend` mode: must NOT delete `venv-e2e-v1-*`.
            res_be = subprocess.run(
                ["bash", str(SETUP_PYTHON_SH), "backend"],
                cwd=repo_be,
                env=_base_env(bin_dir, uv_cache),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("hit=1 lock_mode=sh", res_be.stderr)
            self.assertTrue(
                e2e_cache.is_dir() and e2e_mod.read_text(encoding="utf-8") == "ORIGINAL_PKG_BYTES\n",
                "backend startup must never delete venv-e2e-v1-* cache",
            )
            self.assertFalse(legacy_dir.exists(), "exact legacy 16-hex venv dir should be cleaned")

            # 2. Start in `backend-e2e` mode: must NOT delete `venv-e2e-v1-*` and must hit it!
            res_e2e = subprocess.run(
                ["bash", str(SETUP_PYTHON_SH), "backend-e2e"],
                cwd=repo_e2e,
                env=_base_env(bin_dir, uv_cache),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("hit=1 lock_mode=sh", res_e2e.stderr)
            self.assertTrue(
                e2e_cache.is_dir() and e2e_mod.read_text(encoding="utf-8") == "ORIGINAL_PKG_BYTES\n",
                "backend-e2e startup must preserve and hit venv-e2e-v1-* cache",
            )


if __name__ == "__main__":
    unittest.main()

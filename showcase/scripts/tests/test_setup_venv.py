"""Regression tests for showcase/scripts/setup.sh backend venv caching and leasing."""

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

SETUP_SH = Path(__file__).resolve().parents[1] / "setup.sh"


class SetupVenvTests(unittest.TestCase):
    def _make_fake_uv(self, bin_dir: Path, fail_first_sync: bool = False) -> Path:
        marker = bin_dir / "sync_calls.log"
        uv = bin_dir / "uv"
        fail_flag = "1" if fail_first_sync else "0"
        uv.write_text(
            f"""#!/usr/bin/env python3
import json
import os, sys
from pathlib import Path

args = sys.argv[1:]
marker = Path({str(marker)!r})
calls = marker.read_text().splitlines() if marker.exists() else []
calls.append(" ".join(args))
marker.write_text("\\n".join(calls) + "\\n")

if args and args[0] == "venv":
    py = args[args.index("--python") + 1]
    dest = Path(args[-1])
    if dest.exists() and any(dest.iterdir()):
        sys.stderr.write("error: target venv dir is not empty\\n")
        sys.exit(2)
    (dest / "bin").mkdir(parents=True, exist_ok=True)
    os.symlink(py, dest / "bin" / "python")
    os.symlink(py, dest / "bin" / "python3")
    (dest / "pyvenv.cfg").write_text(f"home = {{Path(py).parent}}\\n")
    sys.exit(0)

if args and args[0] == "sync":
    venv = Path.cwd() / ".venv"
    if venv.exists() and not (venv / "bin" / "python").exists():
        sys.stderr.write(
            f"error: Project virtual environment directory `{{venv}}` cannot be used "
            "because it is not a valid Python environment (no Python executable was found)\\n"
        )
        sys.exit(2)
    if {fail_flag} and len([c for c in calls if c.startswith("sync")]) == 1:
        sys.exit(1)
    sys.exit(0)

if args and args[0] == "run":
    sys.exit(0)

sys.exit(0)
"""
        )
        uv.chmod(uv.stat().st_mode | stat.S_IXUSR)
        return marker

    def _run_setup_backend(
        self,
        repo: Path,
        uv_cache: Path,
        bin_dir: Path,
        extra_env: dict[str, str] | None = None,
        mode: str = "backend",
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{bin_dir}:{env.get('PATH', '')}",
                "UV_CACHE_DIR": str(uv_cache),
                "GITHUB_ACTIONS": "true",
                "ENACT_HOST_CACHE": "/cache",
                "GHA_JOB_LEASE_ID": "test-worker-1",
            }
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(repo / "showcase/scripts/setup.sh"), mode],
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
        )

    def _init_repo(self, root: Path) -> Path:
        repo = root / "repo"
        (repo / "showcase/scripts").mkdir(parents=True)
        shutil.copy2(SETUP_SH, repo / "showcase/scripts/setup.sh")
        (repo / "showcase/scripts/backend_runtime.py").write_text("import sys; sys.exit(0)\n")
        (repo / "uv.lock").write_text("version = 1\n")
        (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
        (repo / "enve.lock").write_text("{}\n")
        return repo

    def test_cold_managed_ci_creates_venv_before_lease(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self._make_fake_uv(bin_dir)

            res = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            venv = repo / ".venv"
            self.assertTrue(venv.is_symlink())
            self.assertTrue((venv / "bin/python").exists())
            self.assertEqual((venv / ".gha-job-lease").read_text().strip(), "container=test-worker-1")

    def test_warm_clone_relinks_interpreter_and_recovers_on_sync_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            # Seed a warm cache with a stale interpreter path, then fail first sync to prove cold fallback.
            self._make_fake_uv(bin_dir, fail_first_sync=False)
            first = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)

            # Corrupt the cached venv's python symlinks & pyvenv.cfg home to simulate a Nix store path change.
            cached_dirs = [p for p in uv_cache.glob("venv-*") if p.is_dir()]
            self.assertEqual(len(cached_dirs), 1)
            cached = cached_dirs[0]
            (cached / "bin/python").unlink()
            os.symlink("/nix/store/stale-python/bin/python3", cached / "bin/python")
            (cached / "pyvenv.cfg").write_text("home = /nix/store/stale-python/bin\n")

            (repo / ".venv").unlink()
            second = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            py_home = str(Path(shutil.which("python3") or sys.executable).parent)
            self.assertIn(f"home = {py_home}", (repo / ".venv/pyvenv.cfg").read_text())

            # Now force warm sync failure and verify cold fallback succeeds with a valid leased venv.
            self._make_fake_uv(bin_dir, fail_first_sync=True)
            (repo / ".venv").unlink()
            third = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(third.returncode, 0, third.stderr + third.stdout)
            self.assertTrue((repo / ".venv/bin/python").exists())
            self.assertTrue((repo / ".venv/.gha-job-lease").exists())

    def test_malformed_cache_dir_is_replaced_without_touching_active_work_lease(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self._make_fake_uv(bin_dir)

            # Seed once to discover the exact cache key directory name, then replace it with a malformed dir.
            first = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            cached_dirs = [p for p in uv_cache.glob("venv-*") if p.is_dir()]
            self.assertEqual(len(cached_dirs), 1)
            cached = cached_dirs[0]
            shutil.rmtree(cached)
            cached.mkdir()
            (cached / "stale-junk").write_text("corrupt\n")

            # Place an active sibling lease under work/ and verify it is untouched.
            active_work = uv_cache / "work" / "venv.active"
            active_work.mkdir(parents=True, exist_ok=True)
            active_lease = active_work / ".gha-job-lease"
            active_lease.write_text("container=other-worker\n")

            (repo / ".venv").unlink()
            second = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            self.assertTrue((cached / "pyvenv.cfg").is_file(), "cold install must replace malformed cache entry")
            self.assertFalse((cached / "stale-junk").exists())
            self.assertTrue(active_lease.is_file(), "active lease in work/ must not be deleted")

    def test_warm_failure_does_not_evict_concurrently_replaced_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self._make_fake_uv(bin_dir)

            # Seed initial cache entry.
            first = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            cached_dirs = [p for p in uv_cache.glob("venv-*") if p.is_dir()]
            self.assertEqual(len(cached_dirs), 1)
            cached = cached_dirs[0]

            # Build a fake uv that, on the first sync call, atomically replaces `cached` with a
            # fresh directory (different inode, carrying a sentinel) and fails the warm sync.
            uv = bin_dir / "uv"
            sentinel = "fresh-concurrent-replacement"
            uv.write_text(
                f"""#!/usr/bin/env python3
import json
import os, shutil, sys
from pathlib import Path

args = sys.argv[1:]
cached = Path({str(cached)!r})
marker = Path({str(bin_dir / 'race.log')!r})
calls = marker.read_text().splitlines() if marker.exists() else []
calls.append(" ".join(args))
marker.write_text("\\n".join(calls) + "\\n")

if args and args[0] == "venv":
    py = args[args.index("--python") + 1]
    dest = Path(args[-1])
    (dest / "bin").mkdir(parents=True, exist_ok=True)
    os.symlink(py, dest / "bin" / "python")
    os.symlink(py, dest / "bin" / "python3")
    (dest / "pyvenv.cfg").write_text(f"home = {{Path(py).parent}}\\n")
    sys.exit(0)

if args and args[0] == "sync":
    if len([c for c in calls if c.startswith("sync")]) == 1:
        # Simulate another worker replacing the cache entry on a brand-new inode.
        fresh = cached.with_name(cached.name + ".fresh")
        shutil.copytree(cached, fresh, symlinks=True)
        (fresh / "sentinel.txt").write_text({sentinel!r})
        shutil.rmtree(cached)
        fresh.rename(cached)
        sys.exit(1)
    sys.exit(0)

sys.exit(0)
"""
            )
            uv.chmod(uv.stat().st_mode | stat.S_IXUSR)

            (repo / ".venv").unlink()
            second = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            self.assertTrue((cached / "sentinel.txt").is_file(), "concurrently replaced valid cache must survive")
            self.assertEqual((cached / "sentinel.txt").read_text(), sentinel)

    def test_lock_inode_survives_venv_cache_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self._make_fake_uv(bin_dir)

            # Seed extra older venv-v3-* directories so prune_venv_cache exercises retention.
            for idx in range(4):
                old = uv_cache / f"venv-v3-old-{idx}"
                old.mkdir(parents=True, exist_ok=True)
                (old / "pyvenv.cfg").write_text("home = /tmp\n")
                os.utime(old, (1000 + idx, 1000 + idx))

            first = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            lock_files = list((uv_cache / "locks").glob("*.lock"))
            self.assertEqual(len(lock_files), 1, "lock file must live under uv-cache/locks/")
            ino_before = lock_files[0].stat().st_ino
            # Ensure no lock files were placed directly under uv_cache matching venv-v3-*.
            self.assertEqual(list(uv_cache.glob("venv-*.lock")), [])

            # Run a second time with additional stale venv-v3-* entries to trigger pruning again.
            for idx in range(4, 7):
                old = uv_cache / f"venv-v3-old-{idx}"
                old.mkdir(parents=True, exist_ok=True)
                os.utime(old, (1000 + idx, 1000 + idx))
            (repo / ".venv").unlink()
            second = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            self.assertTrue(lock_files[0].is_file())
            self.assertEqual(lock_files[0].stat().st_ino, ino_before, "pruning must not unlink the lock inode")

    def test_enact_uv_work_dir_isolates_work_venv_and_shares_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            private_work = root / "proof-123" / "uv-work"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self._make_fake_uv(bin_dir)

            # Cold run with ENACT_UV_WORK_DIR allocates work venv inside private_work
            # while publishing venv-v3-* into shared uv_cache.
            res = self._run_setup_backend(
                repo,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_UV_WORK_DIR": str(private_work)},
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            venv_target = (repo / ".venv").resolve()
            self.assertTrue(
                venv_target.is_relative_to(private_work.resolve()),
                f"expected .venv target under {private_work}, got {venv_target}",
            )
            self.assertFalse(
                (uv_cache / "work").exists(),
                "shared uv_cache/work must not be used when ENACT_UV_WORK_DIR is set",
            )
            published = list(uv_cache.glob("venv-v3-*"))
            self.assertEqual(len(published), 1, "venv-v3-* must still be published to shared UV_CACHE_DIR")

            # Warm run clones from shared venv-v3-* into a fresh dir under private_work.
            (repo / ".venv").unlink()
            res2 = self._run_setup_backend(
                repo,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_UV_WORK_DIR": str(private_work)},
            )
            self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
            venv_target2 = (repo / ".venv").resolve()
            self.assertTrue(venv_target2.is_relative_to(private_work.resolve()))
            self.assertNotEqual(venv_target2, venv_target)

    def test_warm_clone_rewrites_stale_activate_paths_and_cold_uses_relocatable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._init_repo(root)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = self._make_fake_uv(bin_dir)

            first = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            venv_calls = [c for c in marker.read_text().splitlines() if c.startswith("venv ")]
            self.assertEqual(len(venv_calls), 1)
            self.assertIn("--relocatable", venv_calls[0].split())

            # Simulate a cached venv carrying a dead producer path in bin/activate* and entrypoints.
            cached_dirs = list(uv_cache.glob("venv-v3-*"))
            self.assertEqual(len(cached_dirs), 1)
            cached = cached_dirs[0]
            stale = "/tmp/old-producer/venv.1NmiJt"
            (cached / "bin/activate").write_text(f"VIRTUAL_ENV='{stale}'\nexport VIRTUAL_ENV\n")
            (cached / "bin/activate.csh").write_text(f"setenv VIRTUAL_ENV '{stale}'\n")
            (cached / "bin/activate.fish").write_text(f"set -gx VIRTUAL_ENV '{stale}'\n")
            (cached / "bin/activate.nu").write_text(f"    let virtual_env = '{stale}'\n")
            (cached / "bin/activate_this.py").write_text(f"base = '{stale}'\n")
            (cached / "bin/pytest").write_text(f"#!{stale}/bin/python3\nprint('ok')\n")

            (repo / ".venv").unlink()
            second = self._run_setup_backend(repo, uv_cache, bin_dir)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)

            consumer_venv = os.readlink(repo / ".venv")
            self.assertIn(f"VIRTUAL_ENV='{consumer_venv}'", (repo / ".venv/bin/activate").read_text())
            self.assertIn(f"setenv VIRTUAL_ENV '{consumer_venv}'", (repo / ".venv/bin/activate.csh").read_text())
            self.assertIn(f"set -gx VIRTUAL_ENV '{consumer_venv}'", (repo / ".venv/bin/activate.fish").read_text())
            self.assertIn(f"let virtual_env = '{consumer_venv}'", (repo / ".venv/bin/activate.nu").read_text())
            self.assertIn(f"base = '{consumer_venv}'", (repo / ".venv/bin/activate_this.py").read_text())
            self.assertTrue(
                (repo / ".venv/bin/pytest").read_text().startswith(f"#!{repo.resolve() / '.venv/bin/python3'}\n")
            )
            # Hardlinked cache files must remain untouched on their original inodes.
            self.assertIn(stale, (cached / "bin/activate").read_text())
            self.assertNotEqual(
                (repo / ".venv/bin/activate").stat().st_ino,
                (cached / "bin/activate").stat().st_ino,
            )

    def test_hosted_venv_seed_export_and_verified_hit_skips_uv_sync_and_compile_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            producer = self._init_repo(root / "producer")
            consumer = self._init_repo(root / "consumer")
            uv_cache = root / "uv-cache"
            seed_dir = root / "python-venv-seed"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = self._make_fake_uv(bin_dir)

            # Producer runs on hosted warm-hosted-caches (no ENACT_HOST_CACHE) with EXPORT set.
            # Fake `uv sync` does not create .venv on its own, so pre-seed .venv skeleton via a wrapper.
            uv_bin = bin_dir / "uv"
            uv_bin.write_text(
                uv_bin.read_text().replace(
                    "if args and args[0] == \"sync\":\n",
                    "if args and args[0] == \"sync\":\n"
                    "    venv = Path.cwd() / '.venv'\n"
                    "    if not venv.exists():\n"
                    "        py = args[args.index('--python') + 1]\n"
                    "        (venv / 'bin').mkdir(parents=True, exist_ok=True)\n"
                    "        os.symlink(py, venv / 'bin' / 'python')\n"
                    "        os.symlink(py, venv / 'bin' / 'python3')\n"
                    "        (venv / 'bin' / 'pytest').write_text('#!/old/producer/.venv/bin/python3\\nprint(1)\\n')\n"
                    "        (venv / 'pyvenv.cfg').write_text(f'home = {Path(py).parent}\\n')\n",
                )
            )
            uv_bin.chmod(uv_bin.stat().st_mode | stat.S_IXUSR)

            prod_res = self._run_setup_backend(
                producer,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_EXPORT": str(seed_dir)},
            )
            self.assertEqual(prod_res.returncode, 0, prod_res.stderr + prod_res.stdout)
            self.assertTrue((seed_dir / "seed-manifest.json").is_file())
            self.assertTrue((seed_dir / "venv/pyvenv.cfg").is_file())
            prod_calls = marker.read_text().splitlines()
            self.assertTrue(any(c.startswith("sync ") and "--compile-bytecode" in c for c in prod_calls), prod_calls)

            # Simulate stripped venv/bin/python* symlinks in R2 cache-pack seed;
            # consumer restore must relink python, python3, and python<major>.<minor>.
            for py_link in (seed_dir / "venv" / "bin").glob("python*"):
                if py_link.is_symlink():
                    py_link.unlink()

            # Consumer runs on hosted runner with exact-key ENACT_PYTHON_VENV_SEED_DIR hit.
            marker.unlink()
            cons_res = self._run_setup_backend(
                consumer,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_DIR": str(seed_dir)},
            )
            self.assertEqual(cons_res.returncode, 0, cons_res.stderr + cons_res.stdout)
            cons_calls = marker.read_text().splitlines() if marker.exists() else []
            self.assertFalse(any(c.startswith("sync ") for c in cons_calls), f"expected zero uv sync calls on seed hit: {cons_calls}")
            self.assertFalse(any("--compile-bytecode" in c for c in cons_calls), cons_calls)
            self.assertIn("skipped uv sync + bytecode compile", cons_res.stderr)
            self.assertTrue((consumer / ".venv/bin/python").is_symlink())
            self.assertTrue((consumer / ".venv/bin/python3").is_symlink())
            py_mm = f"python{sys.version_info.major}.{sys.version_info.minor}"
            self.assertTrue((consumer / ".venv/bin" / py_mm).is_symlink())
            self.assertTrue(
                (consumer / ".venv/bin/pytest").read_text().startswith(f"#!{consumer.resolve() / '.venv/bin/python3'}\n")
            )

    def test_hosted_venv_seed_mismatch_falls_back_cleanly_to_uv_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            producer = self._init_repo(root / "producer")
            consumer = self._init_repo(root / "consumer")
            uv_cache = root / "uv-cache"
            seed_dir = root / "python-venv-seed"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = self._make_fake_uv(bin_dir)

            uv_bin = bin_dir / "uv"
            uv_bin.write_text(
                uv_bin.read_text().replace(
                    "if args and args[0] == \"sync\":\n",
                    "if args and args[0] == \"sync\":\n"
                    "    venv = Path.cwd() / '.venv'\n"
                    "    if not venv.exists():\n"
                    "        py = args[args.index('--python') + 1]\n"
                    "        (venv / 'bin').mkdir(parents=True, exist_ok=True)\n"
                    "        os.symlink(py, venv / 'bin' / 'python')\n"
                    "        os.symlink(py, venv / 'bin' / 'python3')\n"
                    "        (venv / 'pyvenv.cfg').write_text(f'home = {Path(py).parent}\\n')\n",
                )
            )
            uv_bin.chmod(uv_bin.stat().st_mode | stat.S_IXUSR)

            self._run_setup_backend(
                producer,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_EXPORT": str(seed_dir)},
            )

            # Tamper python_prefix in seed-manifest.json to simulate interpreter prefix mismatch.
            mpath = seed_dir / "seed-manifest.json"
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
            manifest["python_prefix"] = "/nix/store/different-python-prefix"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")

            marker.unlink()
            cons_res = self._run_setup_backend(
                consumer,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_DIR": str(seed_dir)},
            )
            self.assertEqual(cons_res.returncode, 0, cons_res.stderr + cons_res.stdout)
            cons_calls = marker.read_text().splitlines() if marker.exists() else []
            self.assertTrue(any(c.startswith("sync ") and "--compile-bytecode" in c for c in cons_calls), cons_calls)
            self.assertIn("seed python_prefix mismatch", cons_res.stderr)
            self.assertIn("falling back to uv sync", cons_res.stderr)

    def _produce_seed(self, root: Path, bin_dir: Path, uv_cache: Path, seed_dir: Path) -> Path:
        producer = self._init_repo(root / f"producer-{seed_dir.name}")
        marker = self._make_fake_uv(bin_dir)
        uv_bin = bin_dir / "uv"
        uv_bin.write_text(
            uv_bin.read_text().replace(
                'if args and args[0] == "sync":\n',
                'if args and args[0] == "sync":\n'
                "    venv = Path.cwd() / '.venv'\n"
                "    if not venv.exists():\n"
                "        py = args[args.index('--python') + 1]\n"
                "        (venv / 'bin').mkdir(parents=True, exist_ok=True)\n"
                "        os.symlink(py, venv / 'bin' / 'python')\n"
                "        os.symlink(py, venv / 'bin' / 'python3')\n"
                "        (venv / 'bin' / 'pytest').write_text('#!/old/producer/.venv/bin/python3\\nprint(1)\\n')\n"
                "        (venv / 'pyvenv.cfg').write_text(f'home = {Path(py).parent}\\n')\n",
            )
        )
        uv_bin.chmod(uv_bin.stat().st_mode | stat.S_IXUSR)
        res = self._run_setup_backend(
            producer,
            uv_cache,
            bin_dir,
            extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_EXPORT": str(seed_dir)},
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        marker.unlink()
        return marker

    def test_venv_seed_restore_moves_on_ephemeral_hosted_clones_on_self_hosted_and_falls_back_on_exdev(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"

            # (a) Ephemeral github-hosted (no ENACT_HOST_CACHE) uses O(1) mv: source moved, links & shebangs intact.
            bin_hosted = root / "bin-hosted"
            bin_hosted.mkdir()
            seed_hosted = root / "seed-hosted"
            marker_hosted = self._produce_seed(root, bin_hosted, uv_cache, seed_hosted)
            consumer_hosted = self._init_repo(root / "consumer-hosted")
            res_hosted = self._run_setup_backend(
                consumer_hosted,
                uv_cache,
                bin_hosted,
                extra_env={
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "ENACT_HOST_CACHE": "",
                    "ENACT_PYTHON_VENV_SEED_DIR": str(seed_hosted),
                },
            )
            self.assertEqual(res_hosted.returncode, 0, res_hosted.stderr + res_hosted.stdout)
            self.assertFalse(
                (seed_hosted / "venv").exists(),
                "ephemeral github-hosted restore should move seed_dir/venv instead of cloning",
            )
            self.assertTrue((consumer_hosted / ".venv/bin/python3").is_symlink())
            self.assertTrue(
                (consumer_hosted / ".venv/bin/pytest")
                .read_text()
                .startswith(f"#!{consumer_hosted.resolve() / '.venv/bin/python3'}\n")
            )
            hosted_calls = marker_hosted.read_text().splitlines() if marker_hosted.exists() else []
            self.assertFalse(any(c.startswith("sync ") for c in hosted_calls), hosted_calls)

            # (b) Self-hosted (ENACT_HOST_CACHE set) keeps clone_tree so shared seed source is preserved.
            bin_self = root / "bin-self"
            bin_self.mkdir()
            seed_self = root / "seed-self"
            self._produce_seed(root, bin_self, uv_cache, seed_self)
            consumer_self = self._init_repo(root / "consumer-self")
            res_self = self._run_setup_backend(
                consumer_self,
                uv_cache,
                bin_self,
                extra_env={
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "ENACT_HOST_CACHE": str(root / "host-cache"),
                    "ENACT_PYTHON_VENV_SEED_DIR": str(seed_self),
                },
            )
            self.assertEqual(res_self.returncode, 0, res_self.stderr + res_self.stdout)
            self.assertTrue(
                (seed_self / "venv/pyvenv.cfg").is_file(),
                "self-hosted restore with ENACT_HOST_CACHE must preserve seed_dir/venv",
            )
            self.assertTrue((consumer_self / ".venv/pyvenv.cfg").is_file())

            # (c) Cross-device EXDEV / mv failure on github-hosted falls back cleanly to clone_tree.
            bin_exdev = root / "bin-exdev"
            bin_exdev.mkdir()
            seed_exdev = root / "seed-exdev"
            marker_exdev = self._produce_seed(root, bin_exdev, uv_cache, seed_exdev)
            fake_mv = bin_exdev / "mv"
            fake_mv.write_text("#!/bin/sh\nexit 1\n")
            fake_mv.chmod(0o755)
            consumer_exdev = self._init_repo(root / "consumer-exdev")
            res_exdev = self._run_setup_backend(
                consumer_exdev,
                uv_cache,
                bin_exdev,
                extra_env={
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "ENACT_HOST_CACHE": "",
                    "ENACT_PYTHON_VENV_SEED_DIR": str(seed_exdev),
                },
            )
            self.assertEqual(res_exdev.returncode, 0, res_exdev.stderr + res_exdev.stdout)
            self.assertTrue((seed_exdev / "venv/pyvenv.cfg").is_file())
            self.assertTrue((consumer_exdev / ".venv/pyvenv.cfg").is_file())
            self.assertIn("skipped uv sync + bytecode compile", res_exdev.stderr)
            exdev_calls = marker_exdev.read_text().splitlines() if marker_exdev.exists() else []
            self.assertFalse(any(c.startswith("sync ") for c in exdev_calls), exdev_calls)

    def test_backend_e2e_seed_flags_mv_hydration_and_cross_mode_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uv_cache = root / "uv-cache"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = self._make_fake_uv(bin_dir)
            uv_bin = bin_dir / "uv"
            uv_bin.write_text(
                uv_bin.read_text().replace(
                    'if args and args[0] == "sync":\n',
                    'if args and args[0] == "sync":\n'
                    "    venv = Path.cwd() / '.venv'\n"
                    "    if not venv.exists():\n"
                    "        py = args[args.index('--python') + 1]\n"
                    "        (venv / 'bin').mkdir(parents=True, exist_ok=True)\n"
                    "        os.symlink(py, venv / 'bin' / 'python')\n"
                    "        os.symlink(py, venv / 'bin' / 'python3')\n"
                    "        (venv / 'bin' / 'granian').write_text('#!/old/producer/.venv/bin/python3\\nprint(1)\\n')\n"
                    "        (venv / 'pyvenv.cfg').write_text(f'home = {Path(py).parent}\\n')\n",
                )
            )
            uv_bin.chmod(uv_bin.stat().st_mode | stat.S_IXUSR)

            # 1. Produce backend-e2e seed: uses --no-dev, --no-install-package playwright, no --compile-bytecode,
            #    records mode=backend-e2e in manifest, and strips external python* symlinks for cache-pack safety.
            producer = self._init_repo(root / "producer-e2e")
            seed_e2e = root / "seed-e2e"
            res_prod = self._run_setup_backend(
                producer,
                uv_cache,
                bin_dir,
                extra_env={"ENACT_HOST_CACHE": "", "ENACT_PYTHON_VENV_SEED_EXPORT": str(seed_e2e)},
                mode="backend-e2e",
            )
            self.assertEqual(res_prod.returncode, 0, res_prod.stderr + res_prod.stdout)
            prod_calls = marker.read_text().splitlines()
            sync_calls = [c for c in prod_calls if c.startswith("sync ")]
            self.assertEqual(len(sync_calls), 1, prod_calls)
            self.assertIn("--no-dev", sync_calls[0])
            self.assertNotIn("--dev", sync_calls[0])
            self.assertNotIn("--compile-bytecode", sync_calls[0])
            self.assertNotIn("--no-install-package playwright", sync_calls[0])
            manifest = json.loads((seed_e2e / "seed-manifest.json").read_text())
            self.assertEqual(manifest.get("mode"), "backend-e2e")
            self.assertFalse((seed_e2e / "venv/bin/python").exists(), "external python symlink should be stripped")
            self.assertFalse((seed_e2e / "venv/bin/python3").exists(), "external python3 symlink should be stripped")

            # 2. Cross-mode rejection: `backend` (--dev) MUST reject a `backend-e2e` seed (fail closed).
            marker.unlink()
            consumer_dev = self._init_repo(root / "consumer-dev")
            res_dev = self._run_setup_backend(
                consumer_dev,
                uv_cache,
                bin_dir,
                extra_env={
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "ENACT_HOST_CACHE": "",
                    "ENACT_PYTHON_VENV_SEED_DIR": str(seed_e2e),
                },
                mode="backend",
            )
            self.assertEqual(res_dev.returncode, 0, res_dev.stderr + res_dev.stdout)
            self.assertIn("seed mode mismatch", res_dev.stderr)
            self.assertIn("python venv seed rejected; falling back to uv sync", res_dev.stderr)
            dev_calls = marker.read_text().splitlines()
            self.assertTrue(any("--dev" in c for c in dev_calls), dev_calls)
            self.assertTrue((seed_e2e / "venv/pyvenv.cfg").is_file(), "rejected seed must not be moved")

            # 3. Matching `backend-e2e` consumer on ephemeral github-hosted hydrates via O(1) mv and relinks python*.
            marker.unlink()
            consumer_e2e = self._init_repo(root / "consumer-e2e")
            res_e2e = self._run_setup_backend(
                consumer_e2e,
                uv_cache,
                bin_dir,
                extra_env={
                    "RUNNER_ENVIRONMENT": "github-hosted",
                    "ENACT_HOST_CACHE": "",
                    "ENACT_PYTHON_VENV_SEED_DIR": str(seed_e2e),
                },
                mode="backend-e2e",
            )
            self.assertEqual(res_e2e.returncode, 0, res_e2e.stderr + res_e2e.stdout)
            self.assertFalse((seed_e2e / "venv").exists(), "ephemeral github-hosted backend-e2e should move seed")
            self.assertTrue((consumer_e2e / ".venv/bin/python3").is_symlink())
            self.assertTrue(
                (consumer_e2e / ".venv/bin/granian")
                .read_text()
                .startswith(f"#!{consumer_e2e.resolve() / '.venv/bin/python3'}\n")
            )
            e2e_calls = marker.read_text().splitlines() if marker.exists() else []
            self.assertFalse(any(c.startswith("sync ") for c in e2e_calls), e2e_calls)


if __name__ == "__main__":
    unittest.main()

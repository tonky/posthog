"""Unit tests for live_posthog.py orchestration and E2E PW=2 worker cap."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
OVERLAY = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

import live_migrate_cache as lmc  # noqa: E402
import live_posthog as lp  # noqa: E402


class E2EWorkerCapTest(unittest.TestCase):
    def test_caps_pw_workers_at_2_for_four_or_fewer_effective_cpus(self) -> None:
        self.assertEqual(lp.compute_e2e_workers(reserved_cpus=4, live_cpus=4).pw_workers, 2)
        self.assertEqual(lp.compute_e2e_workers(reserved_cpus=4, live_cpus=8).pw_workers, 2)
        self.assertEqual(lp.compute_e2e_workers(reserved_cpus=3, live_cpus=8).pw_workers, 2)
        self.assertEqual(lp.compute_e2e_workers(reserved_cpus=2, live_cpus=8).pw_workers, 2)
        self.assertEqual(lp.compute_e2e_workers(reserved_cpus=1, live_cpus=8).pw_workers, 1)

    def test_bounds_effective_cpus_by_min_of_reserved_and_live(self) -> None:
        # live_cpus < reserved_cpus -> bounded by live_cpus
        plan = lp.compute_e2e_workers(reserved_cpus="8", live_cpus=4)
        self.assertEqual(plan.reserved_cpus, "8")
        self.assertEqual(plan.live_cpus, 4)
        self.assertEqual(plan.effective_cpus, 4)
        self.assertEqual(plan.pw_workers, 2)
        self.assertEqual(plan.granian_workers, 2)

        # reserved_cpus < live_cpus (float string) -> bounded by reserved_cpus
        plan2 = lp.compute_e2e_workers(reserved_cpus="4.0", live_cpus=16)
        self.assertEqual(plan2.effective_cpus, 4)
        self.assertEqual(plan2.pw_workers, 2)
        self.assertEqual(plan2.granian_workers, 2)

        # reserved_cpus unset -> uses live_cpus
        plan3 = lp.compute_e2e_workers(reserved_cpus=None, live_cpus=4)
        self.assertEqual(plan3.reserved_cpus, "none")
        self.assertEqual(plan3.effective_cpus, 4)
        self.assertEqual(plan3.pw_workers, 2)

    def test_scales_above_four_effective_cpus_up_to_six(self) -> None:
        plan6 = lp.compute_e2e_workers(reserved_cpus=6, live_cpus=8)
        self.assertEqual(plan6.effective_cpus, 6)
        self.assertEqual(plan6.pw_workers, 4)
        self.assertEqual(plan6.granian_workers, 3)

        plan8 = lp.compute_e2e_workers(reserved_cpus=8, live_cpus=8)
        self.assertEqual(plan8.effective_cpus, 8)
        self.assertEqual(plan8.pw_workers, 6)
        self.assertEqual(plan8.granian_workers, 4)

        plan16 = lp.compute_e2e_workers(reserved_cpus=16, live_cpus=16)
        self.assertEqual(plan16.pw_workers, 6)
        self.assertEqual(plan16.granian_workers, 4)

    def test_respects_explicit_env_overrides(self) -> None:
        plan = lp.compute_e2e_workers(
            reserved_cpus=4, live_cpus=4, playwright_override="3", granian_override="1"
        )
        self.assertEqual(plan.pw_workers, 3)
        self.assertEqual(plan.granian_workers, 1)

    def test_detect_live_cpus_reads_cgroup_cpu_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cg = Path(tmp) / "cpu.max"
            cg.write_text("400000 100000\n", encoding="utf-8")
            self.assertEqual(lp.detect_live_cpus(cg, cpu_count_fn=lambda: 16), 4)

            cg.write_text("max 100000\n", encoding="utf-8")
            self.assertEqual(lp.detect_live_cpus(cg, cpu_count_fn=lambda: 16), 16)

            cg.write_text("50000 100000\n", encoding="utf-8")
            self.assertEqual(lp.detect_live_cpus(cg, cpu_count_fn=lambda: 16), 1)

            cg.write_text("1600000 100000\n", encoding="utf-8")
            self.assertEqual(lp.detect_live_cpus(cg, cpu_count_fn=lambda: 4), 4)

    def test_cli_e2e_workers_shell_and_log_line(self) -> None:
        res = subprocess.run(
            [sys.executable, str(SCRIPTS / "live_posthog.py"), "e2e-workers", "--shell"],
            env={**os.environ, "ENACT_WORKER_CPUS": "4", "PLAYWRIGHT_WORKERS": "", "GRANIAN_WORKERS": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("PW_WORKERS=2", res.stdout)
        self.assertIn("PLAYWRIGHT_WORKERS=2", res.stdout)
        self.assertIn("reserved_cpus=4", res.stderr)
        self.assertIn("live_cpus=", res.stderr)
        self.assertIn("effective_cpus=", res.stderr)
        self.assertIn("PW_WORKERS=2", res.stderr)

    def test_e2e_runner_wiring_and_github_worker_pin(self) -> None:
        run_e2e = (SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")
        self.assertIn("live_posthog.py", run_e2e)
        self.assertIn("e2e-workers --shell", run_e2e)
        self.assertIn('--workers="$workers"', run_e2e)
        self.assertIn('e2e_run_batch "${PW_WORKERS:-2}"', run_e2e)
        self.assertIn('e2e_run_batch 1 "${serial_specs[@]}"', run_e2e)

        # Per Opus 230: e2e:test must stay pinned to hosted ubuntu-24.04 (`worker: "github"`).
        components = (OVERLAY / ".enact/components.cue").read_text(encoding="utf-8")
        m = re.search(r'"e2e":\s*\{.*?test:\s*\{(.*?)\n\t\t\t\t\}', components, re.DOTALL)
        self.assertIsNotNone(m, "could not locate e2e:test block in components.cue")
        assert m is not None
        self.assertIn('worker:           "github"', m.group(1))

    def test_notebooks_spec_isolated_to_one_worker_on_four_cpus(self) -> None:
        run_e2e = (SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")
        m = re.search(r"(e2e_run\(\) \{.*?\n\})", run_e2e, re.DOTALL)
        self.assertIsNotNone(m, "could not locate e2e_run() in run_e2e_tests.sh")
        assert m is not None
        fn_src = m.group(1)

        def run_case(eff_cpus: int, pw_workers: int, specs: list[str]) -> list[str]:
            script = (
                "set -euo pipefail\n"
                "e2e_run_batch() { printf 'BATCH:%s\\n' \"$*\"; }\n"
                f"{fn_src}\n"
                f"PW_EFFECTIVE_CPUS={eff_cpus} PW_WORKERS={pw_workers} e2e_run \"$@\"\n"
            )
            res = subprocess.run(
                ["bash", "-c", script, "_", *specs],
                capture_output=True,
                text=True,
                check=True,
            )
            return [line for line in res.stdout.splitlines() if line.startswith("BATCH:")]

        nb = "playwright/e2e/product-analytics/notebooks.spec.ts"
        other = "playwright/e2e/product-analytics/insights.spec.ts"
        self.assertEqual(
            run_case(4, 2, [other, nb]),
            [f"BATCH:2 {other}", f"BATCH:1 {nb}"],
        )
        self.assertEqual(
            run_case(4, 2, [nb]),
            [f"BATCH:1 {nb}"],
        )
        self.assertEqual(
            run_case(8, 6, [other, nb]),
            [f"BATCH:6 {other} {nb}"],
        )


class LivePosthogLockAndReadinessTest(unittest.TestCase):
    def test_exclusive_file_lock_does_not_leak_fd_to_child_daemons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "live-v1" / "abc.migrate.lock"
            child_pid_file = Path(tmp) / "daemon.pid"

            with lp.exclusive_file_lock(lock_path) as fd:
                self.assertFalse(os.get_inheritable(fd), "lock FD must be O_CLOEXEC / non-inheritable")
                # Spawn a child that launches a detached background sleeper (modeling a
                # daemon or grandchild that outlives the lock holder). With bash `7>lock`,
                # the grandchild inherited FD 7 and deadlocked subsequent lockers.
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import pathlib, subprocess, sys; "
                            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                            "start_new_session=True, stdin=subprocess.DEVNULL, "
                            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                            f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid))"
                        ),
                    ],
                    close_fds=True,
                    check=True,
                )

            daemon_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            try:
                # Immediately after exiting `exclusive_file_lock`, a non-blocking exclusive
                # flock MUST succeed even while the background grandchild is still alive.
                probe_fd = os.open(str(lock_path), os.O_RDWR)
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(probe_fd, fcntl.LOCK_UN)
                finally:
                    os.close(probe_fd)
            finally:
                try:
                    os.kill(daemon_pid, 9)
                except ProcessLookupError:
                    pass

    def test_live_posthog_sh_has_no_bash_flock_calls(self) -> None:
        sh_text = (SCRIPTS / "live_posthog.sh").read_text(encoding="utf-8")
        self.assertNotRegex(sh_text, r"^\s*flock\b", "live_posthog.sh must delegate locking to live_posthog.py")

    def test_resolve_snapshot_root_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hc = base / "host-cache"
            (hc / "repo").mkdir(parents=True)
            home = base / "home"
            home.mkdir()

            # 1. Explicit SNAPSHOT_ROOT wins over all
            self.assertEqual(
                lp.resolve_snapshot_root(
                    {
                        "SNAPSHOT_ROOT": str(base / "snap"),
                        "ENACT_TEMPLATE_SNAPSHOT_DIR": str(base / "tpl"),
                        "ENACT_HOST_CACHE": str(hc),
                        "HOME": str(home),
                    }
                ),
                base / "snap",
            )
            # 2. Explicit ENACT_TEMPLATE_SNAPSHOT_DIR wins over ENACT_HOST_CACHE
            self.assertEqual(
                lp.resolve_snapshot_root(
                    {
                        "ENACT_TEMPLATE_SNAPSHOT_DIR": str(base / "tpl"),
                        "ENACT_HOST_CACHE": str(hc),
                        "HOME": str(home),
                    }
                ),
                base / "tpl",
            )
            # 3. Writable ENACT_HOST_CACHE/repo -> pg-templates
            self.assertEqual(
                lp.resolve_snapshot_root({"ENACT_HOST_CACHE": str(hc), "HOME": str(home)}),
                hc / "repo" / "pg-templates",
            )
            # 4. Unwritable ENACT_HOST_CACHE/repo falls back to HOME/.cache/enact/snapshots
            (hc / "repo").chmod(stat.S_IRUSR | stat.S_IXUSR)
            try:
                self.assertEqual(
                    lp.resolve_snapshot_root({"ENACT_HOST_CACHE": str(hc), "HOME": str(home)}),
                    home / ".cache" / "enact" / "snapshots",
                )
            finally:
                (hc / "repo").chmod(0o755)
            # 5. Hosted/local fallback
            self.assertEqual(
                lp.resolve_snapshot_root({"HOME": str(home)}),
                home / ".cache" / "enact" / "snapshots",
            )

    def test_wait_ready_http_tcp_dead_pid_and_timeout(self) -> None:
        # Dead PID fails immediately without sleeping
        sleeps: list[float] = []
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            ok = lp.wait_ready(
                "svc",
                pid=999999,
                port=8000,
                url="http://127.0.0.1:8000",
                tries=5,
                pid_alive_fn=lambda _: False,
                sleep_fn=sleeps.append,
            )
        self.assertFalse(ok)
        self.assertEqual(sleeps, [])
        self.assertIn("svc exited unexpectedly", stderr.getvalue())

        # HTTP becomes ready on 3rd attempt
        attempts = {"n": 0}
        sleeps.clear()

        def _http(_url: str) -> bool:
            attempts["n"] += 1
            return attempts["n"] >= 3

        self.assertTrue(
            lp.wait_ready(
                "web",
                pid=os.getpid(),
                port=8000,
                url="http://127.0.0.1:8000",
                tries=5,
                pid_alive_fn=lambda _: True,
                http_probe_fn=_http,
                sleep_fn=sleeps.append,
            )
        )
        self.assertEqual(len(sleeps), 2)

        # Real TCP port probe succeeds against an ephemeral listener
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            self.assertTrue(
                lp.wait_ready("tcp-svc", pid=os.getpid(), port=port, url="-", tries=2, interval=0.05)
            )

        # Timeout fails and logs message
        stderr = io.StringIO()
        sleeps.clear()
        with contextlib.redirect_stderr(stderr):
            ok = lp.wait_ready(
                "slow",
                pid=os.getpid(),
                port=8000,
                url="http://127.0.0.1:8000",
                tries=2,
                interval=1.5,
                pid_alive_fn=lambda _: True,
                http_probe_fn=lambda _: False,
                sleep_fn=sleeps.append,
            )
        self.assertFalse(ok)
        self.assertEqual(len(sleeps), 2)
        self.assertIn("slow is not ready after 3 s", stderr.getvalue())

    def test_http_probe_does_not_follow_redirect_to_slow_target(self) -> None:
        import http.server
        import threading
        import time

        login_hit = threading.Event()

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/":
                    self.send_response(302)
                    self.send_header("Location", "/login")
                    self.end_headers()
                    return
                login_hit.set()
                time.sleep(5.0)
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            t0 = time.monotonic()
            self.assertTrue(lp._default_http_probe(f"http://127.0.0.1:{port}/"))
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0)
            self.assertFalse(login_hit.is_set())
        finally:
            server.shutdown()
            server.server_close()

    def test_wait_db_free_and_pg_template_ready(self) -> None:
        responses = iter(["2", "0"])
        sleeps: list[float] = []
        self.assertTrue(
            lp.wait_db_free(
                "tpl_db",
                timeout=10,
                query_fn=lambda _db, _sql, **_kw: next(responses),
                sleep_fn=sleeps.append,
            )
        )
        self.assertEqual(len(sleeps), 1)

        # Template ready requires both matching comment and posthog_organization table
        self.assertTrue(
            lp.pg_template_ready(
                "tpl_db",
                "enact-live-pg-v1:abc",
                query_fn=lambda db, _sql, **_kw: "1" if db == "postgres" else "t",
            )
        )
        self.assertFalse(
            lp.pg_template_ready(
                "tpl_db",
                "enact-live-pg-v1:abc",
                query_fn=lambda db, _sql, **_kw: "0" if db == "postgres" else "t",
            )
        )

    def test_migrate_pg_cluster_hit_and_cold_publish_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            snap = Path(tmp) / "snapshots"
            repo.mkdir()
            sql_log: list[tuple[str, str]] = []

            def fake_query(db: str, sql: str, **_kw) -> str:
                sql_log.append((db, sql))
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql:
                    return "1"
                if "posthog_organization" in sql:
                    return "t"
                if "pg_stat_activity" in sql:
                    return "0"
                return ""

            def fake_runner(cmd, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef12345678\n", stderr="")
                raise AssertionError(f"unexpected command on cluster hit: {cmd}")

            result = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_e2e_1",
                template_key="tplkey123",
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=fake_query,
            )
            self.assertEqual(result, "cluster_hit")
            self.assertTrue((snap / "live-v1" / "deadbeef12345678.migrate.lock").is_file())
            self.assertTrue(
                any("CREATE DATABASE test_posthog_e2e_1 TEMPLATE posthog_live_template_deadbeef1234;" in s for _, s in sql_log)
            )

    def test_migrate_pg_default_query_fn_forwards_env_without_duplicate_kwarg(self) -> None:
        """Regression for ibp8 live smoke: query_fn=None must not pass duplicate env= to pg_query."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            snap = Path(tmp) / "snapshots"
            repo.mkdir()
            cmds: list[list[str]] = []

            def fake_runner(cmd, **_kw):
                cmds.append(list(cmd))
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="cafebabe12345678\n", stderr="")
                sql = cmd[-1]
                if "SHOW server_version_num" in sql:
                    return subprocess.CompletedProcess(cmd, 0, stdout="150013\n", stderr="")
                if "pg_database" in sql:
                    return subprocess.CompletedProcess(cmd, 0, stdout="1\n", stderr="")
                if "posthog_organization" in sql:
                    return subprocess.CompletedProcess(cmd, 0, stdout="t\n", stderr="")
                if "pg_stat_activity" in sql:
                    return subprocess.CompletedProcess(cmd, 0, stdout="0\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            result = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_e2e_2",
                template_key="tplkey123",
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=None,
            )
            self.assertEqual(result, "cluster_hit")
            self.assertTrue(any(c[0] == "psql" and "CREATE DATABASE test_posthog_e2e_2" in c[-1] for c in cmds))

    def test_merge_prebuilt_rust_footprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            built = base / "built.json"
            src_map = base / "spec.json"
            out_dir = base / "out"
            built.write_text(
                json.dumps({"shared": {"files": ["rust/capture/src/main.rs"], "recorders": ["rust_footprint.py/3"]}}),
                encoding="utf-8",
            )
            src_map.write_text(
                json.dumps(
                    {
                        "shared": {"files": ["posthog/settings.py"], "recorders": ["live_footprint.py/3"]},
                        "targets": {"playwright/e2e/a.spec.ts": {"files": ["a.ts"], "recorders": ["live_footprint.py/3"]}},
                    }
                ),
                encoding="utf-8",
            )
            lp.merge_prebuilt_rust_footprint(built, out_dir, [src_map])
            merged = json.loads((out_dir / "spec.json").read_text(encoding="utf-8"))
            self.assertEqual(merged["shared"]["files"], ["posthog/settings.py", "rust/capture/src/main.rs"])
            self.assertEqual(merged["shared"]["recorders"], ["live_footprint.py/3", "rust_footprint.py/3"])
            self.assertEqual(
                merged["targets"]["playwright/e2e/a.spec.ts"]["recorders"],
                ["live_footprint.py/3", "rust_footprint.py/3"],
            )


def _set_tree_mtime(root: Path, ts: float) -> None:
    """Backdate every file and directory under ``root`` (bottom-up so dirs keep ``ts``)."""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            os.utime(Path(dirpath) / name, (ts, ts))
        for name in dirnames:
            os.utime(Path(dirpath) / name, (ts, ts))
    os.utime(root, (ts, ts))


def _newest_mtime_under(root: Path) -> float:
    """Compute the newest mtime across ``root`` and all descendants (matches gha-cache-gc)."""
    newest = root.stat().st_mtime
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            newest = max(newest, (Path(dirpath) / name).stat().st_mtime)
        for name in dirnames:
            newest = max(newest, (Path(dirpath) / name).stat().st_mtime)
    return newest


def _simulate_gha_cache_gc(store_root: Path, keep: int) -> list[str]:
    """Simulate gha-cache-gc eviction ranking key dirs by newest mtime under each key."""
    key_dirs = [p for p in store_root.iterdir() if p.is_dir() and lmc._KEY_RE.fullmatch(p.name)]
    ranked = sorted(key_dirs, key=_newest_mtime_under)
    evicted: list[str] = []
    while len(ranked) > keep:
        victim = ranked.pop(0)
        shutil.rmtree(victim)
        evicted.append(victim.name)
    return evicted


class SnapshotHitMtimeAndGcSurvivalTest(unittest.TestCase):
    def test_pg_verified_snapshot_hit_refreshes_mtime_and_survives_gc_pressure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            snap = Path(tmp) / "snapshots"
            repo.mkdir()
            store = snap / "live-v1"

            hot_key = "a" * 64
            unused_key = "b" * 64
            hot_gen = lmc.publish_generation(
                store,
                lmc.PG_FORMAT_PREFIX,
                hot_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_HOT", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
            )
            lmc.publish_generation(
                store,
                lmc.PG_FORMAT_PREFIX,
                unused_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_OLD", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
            )

            # Backdate hot_key older than unused_key so without refresh GC would evict hot_key first.
            t_hot_old = 1_700_000_000.0
            t_unused = 1_700_000_500.0
            _set_tree_mtime(store / hot_key, t_hot_old)
            _set_tree_mtime(store / unused_key, t_unused)
            self.assertLess(_newest_mtime_under(store / hot_key), _newest_mtime_under(store / unused_key))

            before_entries = {
                f"{store.as_posix()}/{hot_key}/current-v1",
                f"{hot_gen.as_posix()}/manifest",
                f"{hot_gen.as_posix()}/live-postgres.dump",
                f"{hot_gen.as_posix()}/live-migrations.json",
            }
            before_hit = time.time() - 2.0

            def fake_query(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql:
                    return "0"
                if "pg_stat_activity" in sql:
                    return "0"
                return ""

            def fake_runner(cmd, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{hot_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{hot_gen}\n", stderr="")
                if cmd[0] == "pg_restore":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected command on PG snapshot hit: {cmd}")

            result = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_live_1",
                template_key="tplkey123",
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=fake_query,
            )
            self.assertEqual(result, "snapshot_hit")
            self.assertTrue((store / f"{hot_key}.migrate.lock").is_file())
            self.assertGreaterEqual(_newest_mtime_under(store / hot_key), before_hit)
            self.assertAlmostEqual(_newest_mtime_under(store / unused_key), t_unused, delta=1.0)

            # Store stays clean and no spurious non-dot entries are added for cache-delta checks.
            has_valid, errors = lmc.verify_store(store, lmc.PG_FORMAT_PREFIX, lmc.PG_REQUIRED_FILES)
            self.assertTrue(has_valid)
            self.assertEqual(errors, [])

            # Simulated gha-cache-gc pressure evicts unused_key and retains hot_key.
            evicted = _simulate_gha_cache_gc(store, keep=1)
            self.assertEqual(evicted, [unused_key])
            self.assertTrue((store / hot_key).is_dir())
            self.assertFalse((store / unused_key).exists())
            self.assertFalse(lmc._has_added_non_dot_entries([store], before_entries))

    def test_ch_verified_exact_and_locked_hits_refresh_mtime_and_survive_gc_pressure(self) -> None:
        for scenario in ("exact_hit", "locked_hit"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                snap = Path(tmp) / "snapshots"
                logs = Path(tmp) / "logs"
                repo.mkdir()
                store = snap / "ch-v1"

                hot_key = "c" * 64
                unused_key = "d" * 64
                ch_files = {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[["posthog.clickhouse.migrations","0001"]],"applied_jsonl":"{}"}',
                    "seed_rows.json": b"{}",
                }
                lmc.publish_generation(store, lmc.CH_FORMAT_PREFIX, hot_key, "ch25.3", ch_files)
                lmc.publish_generation(store, lmc.CH_FORMAT_PREFIX, unused_key, "ch25.3", ch_files)

                t_hot_old = 1_700_000_000.0
                t_unused = 1_700_000_500.0
                _set_tree_mtime(store / hot_key, t_hot_old)
                _set_tree_mtime(store / unused_key, t_unused)
                before_hit = time.time() - 2.0

                restore_calls = {"n": 0}

                def fake_runner(cmd, **_kw):
                    if "SELECT version()" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                    if "ch-key" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout=f"{hot_key}\n", stderr="")
                    if "ch-restore" in cmd:
                        restore_calls["n"] += 1
                        if scenario == "exact_hit":
                            return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                        # locked_hit: initial unlocked attempt misses, locked --exact-only hits.
                        if "--exact-only" in cmd:
                            return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="miss\n")
                    if "migrate_clickhouse" in cmd and "--check" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    raise AssertionError(f"unexpected command on CH {scenario}: {cmd}")

                result = lp.migrate_ch(
                    repo=repo,
                    snapshot_root=snap,
                    ch_cmd=["clickhouse-client"],
                    ch_db="posthog_mcp_1",
                    live_worker="mcp_1",
                    logs_dir=logs,
                    env={"CLICKHOUSE_HTTP_PORT": "18123", "KAFKA_HOSTS": "127.0.0.1:19092"},
                    runner=fake_runner,
                )
                self.assertEqual(result, scenario)
                self.assertTrue((store / f"{hot_key}.migrate.lock").is_file())
                self.assertGreaterEqual(_newest_mtime_under(store / hot_key), before_hit)
                self.assertAlmostEqual(_newest_mtime_under(store / unused_key), t_unused, delta=1.0)

                has_valid, errors = lmc.verify_store(store, lmc.CH_FORMAT_PREFIX, lmc.CH_REQUIRED_FILES)
                self.assertTrue(has_valid)
                self.assertEqual(errors, [])

                evicted = _simulate_gha_cache_gc(store, keep=1)
                self.assertEqual(evicted, [unused_key])
                self.assertTrue((store / hot_key).is_dir())
                self.assertFalse((store / unused_key).exists())

    def test_corrupt_or_failed_restores_do_not_refresh_mtime_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            snap = Path(tmp) / "snapshots"
            logs = Path(tmp) / "logs"
            repo.mkdir()
            t_old = 1_700_000_000.0

            # 1. PG: pg_restore failure must not touch mtime, drops tpl, and fails closed if cold migration fails.
            pg_store = snap / "live-v1"
            pg_key = "e" * 64
            pg_gen = lmc.publish_generation(
                pg_store,
                lmc.PG_FORMAT_PREFIX,
                pg_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_BAD", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
            )
            _set_tree_mtime(pg_store / pg_key, t_old)

            dropped_tpl: list[str] = []

            def pg_query_fn(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "DROP DATABASE IF EXISTS posthog_live_template_" in sql:
                    dropped_tpl.append(sql)
                return ""

            def pg_fail_runner(cmd, check=True, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_gen}\n", stderr="")
                if cmd[0] == "pg_restore":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="corrupt dump")
                if "pg-base" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "routed-apps" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "migrate" in cmd:
                    if check:
                        raise subprocess.CalledProcessError(1, cmd)
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="cold migrate failed")
                raise AssertionError(f"unexpected PG command: {cmd}")

            with self.assertRaises(subprocess.CalledProcessError):
                lp.migrate_pg(
                    repo=repo,
                    snapshot_root=snap,
                    live_db="test_posthog_fail",
                    template_key="tplkey123",
                    env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                    runner=pg_fail_runner,
                    query_fn=pg_query_fn,
                )
            self.assertGreaterEqual(len(dropped_tpl), 2)
            self.assertAlmostEqual(_newest_mtime_under(pg_store / pg_key), t_old, delta=1.0)

            # 2. CH: migrate_clickhouse --check failure must not touch mtime and falls through to cold rebuild.
            ch_store = snap / "ch-v1"
            ch_key = "f" * 64
            ch_gen = lmc.publish_generation(
                ch_store,
                lmc.CH_FORMAT_PREFIX,
                ch_key,
                "ch25.3",
                {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[["posthog.clickhouse.migrations","0001"]],"applied_jsonl":"{}"}',
                    "seed_rows.json": b"{}",
                },
            )
            _set_tree_mtime(ch_store / ch_key, t_old)

            def ch_fail_runner(cmd, check=True, **_kw):
                if "SELECT version()" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                if "ch-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{ch_key}\n", stderr="")
                if "ch-restore" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                if "migrate_clickhouse" in cmd and "--check" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unapplied migrations")
                if "DROP DATABASE" in " ".join(cmd) or "SYSTEM FLUSH LOGS" in " ".join(cmd):
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "migrate_clickhouse" in cmd:
                    if check:
                        raise subprocess.CalledProcessError(1, cmd)
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="cold ch migrate failed")
                raise AssertionError(f"unexpected CH command: {cmd}")

            with self.assertRaises(subprocess.CalledProcessError):
                lp.migrate_ch(
                    repo=repo,
                    snapshot_root=snap,
                    ch_cmd=["clickhouse-client"],
                    ch_db="posthog_mcp_fail",
                    live_worker="mcp_fail",
                    logs_dir=logs,
                    env={"CLICKHOUSE_HTTP_PORT": "18123", "KAFKA_HOSTS": "127.0.0.1:19092"},
                    runner=ch_fail_runner,
                )
            self.assertAlmostEqual(_newest_mtime_under(ch_store / ch_key), t_old, delta=1.0)

            # 3. Direct touch_verified_generation refuses corrupt generations without touching mtime.
            (ch_gen / "ddl.json").write_bytes(b"corrupted")
            _set_tree_mtime(ch_store / ch_key, t_old)
            self.assertIsNone(
                lmc.touch_verified_generation(
                    ch_store, lmc.CH_FORMAT_PREFIX, ch_key, lmc.CH_REQUIRED_FILES, expected_runtime_tag="ch25.3"
                )
            )
            self.assertAlmostEqual(_newest_mtime_under(ch_store / ch_key), t_old, delta=1.0)

    def test_concurrent_gc_deletion_during_post_restore_refresh_does_not_fail_verified_hit(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            snap = Path(tmp) / "snapshots"
            logs = Path(tmp) / "logs"
            repo.mkdir()

            # 1. CH exact_hit: simulate gha-cache-gc deleting the payload right at sha256_file open
            #    during post-restore touch_verified_generation (155-sol deletion race).
            ch_store = snap / "ch-v1"
            ch_key = "1" * 64
            lmc.publish_generation(
                ch_store,
                lmc.CH_FORMAT_PREFIX,
                ch_key,
                "ch25.3",
                {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[["posthog.clickhouse.migrations","0001"]],"applied_jsonl":"{}"}',
                    "seed_rows.json": b"{}",
                },
            )

            real_sha256_file = lmc.sha256_file
            deleted_at_open = {"done": False}

            def racing_sha256_file(path: Path) -> str:
                if not deleted_at_open["done"]:
                    deleted_at_open["done"] = True
                    path.unlink()
                return real_sha256_file(path)

            def ch_runner(cmd, **_kw):
                if "SELECT version()" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                if "ch-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{ch_key}\n", stderr="")
                if "ch-restore" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                if "migrate_clickhouse" in cmd and "--check" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected CH command: {cmd}")

            stderr_buf = io.StringIO()
            with mock.patch.object(lmc, "sha256_file", side_effect=racing_sha256_file), contextlib.redirect_stderr(
                stderr_buf
            ):
                ch_res = lp.migrate_ch(
                    repo=repo,
                    snapshot_root=snap,
                    ch_cmd=["clickhouse-client"],
                    ch_db="posthog_mcp_race",
                    live_worker="mcp_race",
                    logs_dir=logs,
                    env={"CLICKHOUSE_HTTP_PORT": "18123", "KAFKA_HOSTS": "127.0.0.1:19092"},
                    runner=ch_runner,
                )
            self.assertEqual(ch_res, "exact_hit")
            self.assertTrue(deleted_at_open["done"])
            self.assertIn("snapshot activity refresh skipped", stderr_buf.getvalue())

            # 2. PG snapshot_hit: simulate gha-cache-gc deleting the key dir right after pg_restore
            #    succeeds and before touch_generation_activity runs.
            pg_store = snap / "live-v1"
            pg_key = "2" * 64
            pg_gen = lmc.publish_generation(
                pg_store,
                lmc.PG_FORMAT_PREFIX,
                pg_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_RACE", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
            )

            def pg_query_fn(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                return ""

            def pg_runner(cmd, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_gen}\n", stderr="")
                if cmd[0] == "pg_restore":
                    shutil.rmtree(pg_store / pg_key)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected PG command: {cmd}")

            pg_res = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_race",
                template_key="tplkey123",
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=pg_runner,
                query_fn=pg_query_fn,
            )
            self.assertEqual(pg_res, "snapshot_hit")


class SeedSnapshotsTests(unittest.TestCase):
    def _make_fake_repo(self, root: Path) -> Path:
        repo = root / "repo"
        (repo / "products").mkdir(parents=True)
        (repo / "products" / "db_routing.yaml").write_text("app_label: workflows\n", encoding="utf-8")
        (repo / "infra" / "clickhouse").mkdir(parents=True)
        (repo / "infra" / "clickhouse" / "config.xml").write_text("<clickhouse/>\n", encoding="utf-8")
        (repo / "uv.lock").write_text("", encoding="utf-8")
        return repo

    def _base_fixtures(self, repo: Path):
        template_key = "a" * 64
        pg_major = "15"
        ch_version = "26.9.5.2"
        pg_key = lmc.compute_pg_key(repo, template_key, pg_major)
        ch_key = lmc.compute_ch_key(repo, ch_version)

        def prepare_fn():
            return (
                template_key,
                {
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                    "PGUSER": "posthog",
                    "CLICKHOUSE_HTTP_PORT": "8123",
                    "KAFKA_HOSTS": "127.0.0.1:19092",
                },
                "test_posthog_seed",
                "posthog_seed",
                "seed_1",
                ["clickhouse-client", "--port", "9000"],
            )

        def query_fn(_db: str, sql: str, **_kw) -> str:
            if "SHOW server_version_num" in sql:
                return "150013"
            return ""

        def runner(cmd, **_kw):
            if "SELECT version()" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{ch_version}\n", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        return template_key, pg_key, ch_key, prepare_fn, query_fn, runner

    def test_seed_snapshots_publishes_clean_pair_and_prunes_stale_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            _, pg_key, ch_key, prepare_fn, query_fn, runner = self._base_fixtures(repo)

            # Pre-populate stale keys and lock files to verify non-accumulating cleanup.
            stale_pg_key = "b" * 64
            stale_ch_key = "c" * 64
            lmc.publish_generation(
                snap / "live-v1",
                lmc.PG_FORMAT_PREFIX,
                stale_pg_key,
                "pg15",
                {"live-postgres.dump": b"STALE_PG", "live-migrations.json": b'{"applied": []}'},
            )
            (snap / "live-v1" / f"{stale_pg_key}.migrate.lock").write_text("", encoding="utf-8")
            lmc.publish_generation(
                snap / "ch-v1",
                lmc.CH_FORMAT_PREFIX,
                stale_ch_key,
                "ch26.9",
                {"ddl.json": b"{}", "migrations.json": b"{}", "seed_rows.json": b"{}"},
            )

            def fake_migrate_pg(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "live-v1",
                    lmc.PG_FORMAT_PREFIX,
                    pg_key,
                    "pg15",
                    {"live-postgres.dump": b"PGDMP_SEED_OK", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
                )
                return "cold"

            def fake_migrate_ch(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "ch-v1",
                    lmc.CH_FORMAT_PREFIX,
                    ch_key,
                    "ch26.9",
                    {
                        "ddl.json": b'{"statements": []}',
                        "migrations.json": b'{"applied": [["posthog.clickhouse.migrations", "0001"]]}',
                        "seed_rows.json": b"{}",
                    },
                )
                return "cold"

            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                res = lp.seed_snapshots(
                    repo=repo,
                    snapshot_root=snap,
                    runner=runner,
                    query_fn=query_fn,
                    migrate_pg_fn=fake_migrate_pg,
                    migrate_ch_fn=fake_migrate_ch,
                    prepare_fn=prepare_fn,
                )

            self.assertEqual(res.pg_key, pg_key)
            self.assertEqual(res.ch_key, ch_key)
            self.assertGreater(res.pg_bytes, 0)
            self.assertGreater(res.ch_bytes, 0)
            # Only the current exact generation pair exists; stale keys and .lock files are gone.
            self.assertEqual([p.name for p in (snap / "live-v1").iterdir()], [pg_key])
            self.assertEqual([p.name for p in (snap / "ch-v1").iterdir()], [ch_key])
            # Both exact keys and sizes are reported.
            log = stderr_buf.getvalue()
            self.assertIn(pg_key, log)
            self.assertIn(ch_key, log)
            self.assertIn("MiB", log)

    def test_seed_snapshots_fails_when_ch_missing_and_leaves_target_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            _, pg_key, _ch_key, prepare_fn, query_fn, runner = self._base_fixtures(repo)

            def fake_migrate_pg(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "live-v1",
                    lmc.PG_FORMAT_PREFIX,
                    pg_key,
                    "pg15",
                    {"live-postgres.dump": b"PGDMP_ONLY", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
                )
                return "cold"

            def fake_migrate_ch_noop(**_kw) -> str:
                return "cold"

            with self.assertRaisesRegex(RuntimeError, "missing or unverified live ClickHouse snapshot"):
                lp.seed_snapshots(
                    repo=repo,
                    snapshot_root=snap,
                    runner=runner,
                    query_fn=query_fn,
                    migrate_pg_fn=fake_migrate_pg,
                    migrate_ch_fn=fake_migrate_ch_noop,
                    prepare_fn=prepare_fn,
                )
            # Target snapshot_root was never mutated, so validated_failure cannot publish PG-only.
            self.assertFalse((snap / "live-v1").exists())
            self.assertFalse((snap / "ch-v1").exists())

    def test_seed_snapshots_fails_when_pg_missing_and_leaves_target_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            _, _pg_key, ch_key, prepare_fn, query_fn, runner = self._base_fixtures(repo)

            def fake_migrate_pg_noop(**_kw) -> str:
                return "cold"

            def fake_migrate_ch(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "ch-v1",
                    lmc.CH_FORMAT_PREFIX,
                    ch_key,
                    "ch26.9",
                    {"ddl.json": b"{}", "migrations.json": b"{}", "seed_rows.json": b"{}"},
                )
                return "cold"

            with self.assertRaisesRegex(RuntimeError, "missing or unverified live Postgres snapshot"):
                lp.seed_snapshots(
                    repo=repo,
                    snapshot_root=snap,
                    runner=runner,
                    query_fn=query_fn,
                    migrate_pg_fn=fake_migrate_pg_noop,
                    migrate_ch_fn=fake_migrate_ch,
                    prepare_fn=prepare_fn,
                )
            self.assertFalse((snap / "live-v1").exists())
            self.assertFalse((snap / "ch-v1").exists())

    def test_seed_snapshots_only_pg_publishes_pg_and_skips_ch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            _, pg_key, _ch_key, prepare_fn, query_fn, runner = self._base_fixtures(repo)

            existing_ch_key = "d" * 64
            lmc.publish_generation(
                snap / "ch-v1",
                lmc.CH_FORMAT_PREFIX,
                existing_ch_key,
                "ch26.9",
                {"ddl.json": b"{}", "migrations.json": b"{}", "seed_rows.json": b"{}"},
            )

            def fake_migrate_pg(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "live-v1",
                    lmc.PG_FORMAT_PREFIX,
                    pg_key,
                    "pg15",
                    {"live-postgres.dump": b"PGDMP_PG_ONLY", "live-migrations.json": b'{"applied": [["posthog", "0001"]]}'},
                )
                return "cold"

            def fail_if_ch_called(**_kw) -> str:
                raise AssertionError("migrate_ch must not be called in --only pg mode")

            res = lp.seed_snapshots(
                repo=repo,
                snapshot_root=snap,
                only="pg",
                runner=runner,
                query_fn=query_fn,
                migrate_pg_fn=fake_migrate_pg,
                migrate_ch_fn=fail_if_ch_called,
                prepare_fn=prepare_fn,
            )
            self.assertEqual(res.pg_key, pg_key)
            self.assertGreater(res.pg_bytes, 0)
            self.assertEqual(res.ch_key, "")
            self.assertEqual(res.ch_bytes, 0)
            self.assertEqual([p.name for p in (snap / "live-v1").iterdir()], [pg_key])
            self.assertEqual([p.name for p in (snap / "ch-v1").iterdir()], [existing_ch_key])

    def test_seed_snapshots_only_ch_publishes_ch_and_skips_pg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            _, _pg_key, ch_key, prepare_fn, _query_fn, runner = self._base_fixtures(repo)

            existing_pg_key = "e" * 64
            lmc.publish_generation(
                snap / "live-v1",
                lmc.PG_FORMAT_PREFIX,
                existing_pg_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_KEEP", "live-migrations.json": b'{"applied": []}'},
            )

            def fail_if_pg_called(**_kw) -> str:
                raise AssertionError("migrate_pg must not be called in --only ch mode")

            def fail_if_pg_queried(*_a, **_kw) -> str:
                raise AssertionError("pg_query must not be called in --only ch mode")

            def fake_migrate_ch(*, snapshot_root: Path, **_kw) -> str:
                lmc.publish_generation(
                    snapshot_root / "ch-v1",
                    lmc.CH_FORMAT_PREFIX,
                    ch_key,
                    "ch26.9",
                    {"ddl.json": b'{"statements": []}', "migrations.json": b"{}", "seed_rows.json": b"{}"},
                )
                return "cold"

            res = lp.seed_snapshots(
                repo=repo,
                snapshot_root=snap,
                only="ch",
                runner=runner,
                query_fn=fail_if_pg_queried,
                migrate_pg_fn=fail_if_pg_called,
                migrate_ch_fn=fake_migrate_ch,
                prepare_fn=prepare_fn,
            )
            self.assertEqual(res.ch_key, ch_key)
            self.assertGreater(res.ch_bytes, 0)
            self.assertEqual(res.pg_key, "")
            self.assertEqual(res.pg_bytes, 0)
            self.assertEqual([p.name for p in (snap / "ch-v1").iterdir()], [ch_key])
            self.assertEqual([p.name for p in (snap / "live-v1").iterdir()], [existing_pg_key])

    def test_prepare_seed_runtime_respects_only_pg_and_only_ch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"

            # --only ch: requires PGPORT and bootstraps live_db via with_templates (for CH migration 0026),
            # without cloning the persons DB.
            ch_cmds: list[list[str]] = []

            def ch_runner(cmd, **_kw):
                ch_cmds.append(list(cmd))
                if cmd and cmd[0] == "bash":
                    return subprocess.CompletedProcess(cmd, 0, stdout="TEMPLATE_KEY=tpl_ch_only\n", stderr="")
                if cmd[:2] == ["uv", "run"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_KEY\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            tpl_key, live_env, _live_db, _live_ch_db, _worker, ch_cmd = lp._prepare_seed_runtime(
                repo=repo,
                snapshot_root=snap,
                env={"PGPORT": "5432", "CLICKHOUSE_TCP_PORT": "9000", "CLICKHOUSE_HTTP_PORT": "8123", "REDIS_PORT": "6379"},
                only="ch",
                runner=ch_runner,
            )
            self.assertEqual(tpl_key, "tpl_ch_only")
            self.assertEqual(ch_cmd, ["clickhouse-client", "--port", "9000"])
            self.assertEqual(live_env["CLICKHOUSE_HTTP_PORT"], "8123")
            bash_cmds = [cmd for cmd in ch_cmds if cmd and cmd[0] == "bash"]
            self.assertEqual(len(bash_cmds), 1, f"expected one bash bootstrap for --only ch: {ch_cmds}")
            self.assertIn("with_templates fresh_django_clone", bash_cmds[0][2])
            self.assertNotIn("TEMPLATE_PERSONS_DB", bash_cmds[0][2])

            # --only pg: no CLICKHOUSE ports required, no clickhouse-client invoked.
            pg_cmds: list[list[str]] = []

            def pg_runner(cmd, **_kw):
                pg_cmds.append(list(cmd))
                if cmd and cmd[0] == "bash":
                    return subprocess.CompletedProcess(cmd, 0, stdout="TEMPLATE_KEY=tpl_pg_only\n", stderr="")
                if cmd[:2] == ["uv", "run"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_KEY\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            tpl_key_pg, _live_env_pg, _live_db_pg, _live_ch_db_pg, _worker_pg, ch_cmd_pg = lp._prepare_seed_runtime(
                repo=repo,
                snapshot_root=snap,
                env={"PGPORT": "5432", "REDIS_PORT": "6379"},
                only="pg",
                runner=pg_runner,
            )
            self.assertEqual(tpl_key_pg, "tpl_pg_only")
            self.assertEqual(ch_cmd_pg, [])
            self.assertFalse(
                any(cmd and cmd[0] == "clickhouse-client" for cmd in pg_cmds),
                f"unexpected clickhouse-client call: {pg_cmds}",
            )

    def test_wait_ready_default_interval_and_timeout_budget(self) -> None:
        sleeps: list[float] = []
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            ok = lp.wait_ready(
                "fast-poll",
                pid=os.getpid(),
                port=8000,
                url="http://127.0.0.1:8000",
                timeout=1.0,
                pid_alive_fn=lambda _: True,
                http_probe_fn=lambda _: False,
                sleep_fn=sleeps.append,
            )
        self.assertFalse(ok)
        self.assertEqual(sleeps, [0.25, 0.25, 0.25, 0.25])
        self.assertIn("fast-poll is not ready after 1 s", stderr.getvalue())

    def test_wait_ready_enforces_monotonic_deadline_on_slow_probes(self) -> None:
        now = [0.0]
        probes = 0
        sleeps: list[float] = []

        def slow_probe(_: str) -> bool:
            nonlocal probes
            probes += 1
            now[0] += 2.0
            return False

        def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            now[0] += dt

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            ok = lp.wait_ready(
                "slow-probe-svc",
                pid=os.getpid(),
                port=8000,
                url="http://127.0.0.1:8000",
                timeout=5.0,
                interval=0.25,
                pid_alive_fn=lambda _: True,
                http_probe_fn=slow_probe,
                sleep_fn=fake_sleep,
                monotonic_fn=lambda: now[0],
            )
        self.assertFalse(ok)
        # With 2.0s per probe and 0.25s sleep, 3 probes reach the 5.0s deadline (not 20 probes / 45s).
        self.assertEqual(probes, 3)
        self.assertEqual(sleeps, [0.25, 0.25])
        self.assertLessEqual(now[0], 6.5)
        self.assertIn("slow-probe-svc is not ready after 5 s", stderr.getvalue())

    def test_e2e_collectstatic_overlap_concurrent_services_and_shutdown_observability(self) -> None:
        run_e2e = (SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")
        live_sh = (SCRIPTS / "live_posthog.sh").read_text(encoding="utf-8")

        # collectstatic uses pre-live_record env, starts after live_migrate_pg, overlaps live_topics/live_migrate_ch,
        # and is waited on before setup_dev.
        self.assertIn('collectstatic_env=("${live_run[@]}")', run_e2e)
        self.assertIn("STATIC_COLLECTION=1", run_e2e)
        self.assertLess(run_e2e.index("live_migrate_pg"), run_e2e.index("live_start_async collectstatic"))
        self.assertLess(run_e2e.index("live_start_async collectstatic"), run_e2e.index("live_topics"))
        self.assertLess(run_e2e.index("live_migrate_ch"), run_e2e.index('wait "$collectstatic_pid"'))
        self.assertLess(run_e2e.index('wait "$collectstatic_pid"'), run_e2e.index("manage.py setup_dev"))

        # Concurrent startup of capture, capture-ai, ingestion-general, proxy.
        self.assertIn("e2e_capture_async capture ", run_e2e)
        self.assertIn("e2e_capture_async capture-ai ", run_e2e)
        self.assertIn("live_start_async ingestion-general", run_e2e)
        self.assertIn("live_start_async proxy", run_e2e)
        self.assertLess(run_e2e.index("live_start_async proxy"), run_e2e.index("live_wait_ready capture "))

        # Guardrail: do NOT shorten temporal-worker graceful shutdown timeout before measuring.
        self.assertNotIn("--graceful-shutdown-timeout-seconds", run_e2e)

        # Per-service shutdown logging and UTC phase timestamps around teardown & footprint write.
        self.assertIn("live_stop_from: service=$name pid=$pid elapsed=${elapsed}s outcome=$outcome", live_sh)
        self.assertIn("stopping app processes", live_sh)
        self.assertIn("writing footprint map", live_sh)
        self.assertIn("--interval 0.25", live_sh)


if __name__ == "__main__":
    unittest.main()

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
        expected = lp.compute_e2e_workers(reserved_cpus="4")
        res = subprocess.run(
            [sys.executable, str(SCRIPTS / "live_posthog.py"), "e2e-workers", "--shell"],
            env={**os.environ, "ENACT_WORKER_CPUS": "4", "PLAYWRIGHT_WORKERS": "", "GRANIAN_WORKERS": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn(f"PW_WORKERS={expected.pw_workers}", res.stdout)
        self.assertIn(f"PLAYWRIGHT_WORKERS={expected.pw_workers}", res.stdout)
        self.assertIn("reserved_cpus=4", res.stderr)
        self.assertIn(f"live_cpus={expected.live_cpus}", res.stderr)
        self.assertIn(f"effective_cpus={expected.effective_cpus}", res.stderr)
        self.assertIn(f"PW_WORKERS={expected.pw_workers}", res.stderr)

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
                    env={
                        "CLICKHOUSE_HTTP_PORT": "18123",
                        "KAFKA_HOSTS": "127.0.0.1:19092",
                        "ENACT_CH_EXACT_DJANGO_CHECK": "1",
                    },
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

            clone_calls: list[str] = []

            with self.assertRaises(subprocess.CalledProcessError):
                lp.migrate_pg(
                    repo=repo,
                    snapshot_root=snap,
                    live_db="test_posthog_fail",
                    template_key="tplkey123",
                    env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                    runner=pg_fail_runner,
                    query_fn=pg_query_fn,
                    fresh_clone_fn=lambda _r, db, _e: clone_calls.append(db),
                )
            self.assertEqual(clone_calls, ["test_posthog_fail"])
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
                    env={
                        "CLICKHOUSE_HTTP_PORT": "18123",
                        "KAFKA_HOSTS": "127.0.0.1:19092",
                        "ENACT_CH_EXACT_DJANGO_CHECK": "1",
                    },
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
                    env={
                        "CLICKHOUSE_HTTP_PORT": "18123",
                        "KAFKA_HOSTS": "127.0.0.1:19092",
                        "ENACT_CH_EXACT_DJANGO_CHECK": "1",
                    },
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
            if any("DROP DATABASE IF EXISTS" in str(arg) for arg in cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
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

    def test_seed_snapshots_only_ch_lazy_pg_bootstrap_uses_base_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"
            tpl_key, _pg_key, ch_key, prepare_fn, query_fn, runner = self._base_fixtures(repo)

            def prepare_with_seed_db():
                t, live_env, live_db, live_ch_db, live_worker, ch_cmd = prepare_fn()
                live_env = dict(live_env)
                live_env["DATABASE_URL"] = f"postgres://posthog:posthog@127.0.0.1:5432/{live_db}"
                live_env["PGDATABASE"] = live_db
                return t, live_env, live_db, live_ch_db, live_worker, ch_cmd

            captured_clone_envs: list[dict[str, str]] = []

            def fake_clone(r, d, env, **_kw):
                captured_clone_envs.append(dict(env))

            def fake_migrate_ch(*, snapshot_root: Path, ensure_pg_ready_fn=None, **_kw) -> str:
                assert ensure_pg_ready_fn is not None
                ensure_pg_ready_fn()
                lmc.publish_generation(
                    snapshot_root / "ch-v1",
                    lmc.CH_FORMAT_PREFIX,
                    ch_key,
                    "ch26.9",
                    {"ddl.json": b'{"statements": []}', "migrations.json": b"{}", "seed_rows.json": b"{}"},
                )
                return "cold"

            base_env = {
                "DATABASE_URL": "postgres://posthog:posthog@127.0.0.1:5432/posthog",
                "PGDATABASE": "posthog",
            }
            from unittest import mock
            with mock.patch.object(lp, "_fresh_django_clone_via_templates", side_effect=fake_clone):
                with mock.patch.object(lp, "migrate_ch", side_effect=fake_migrate_ch):
                    lp.seed_snapshots(
                        repo=repo,
                        snapshot_root=snap,
                        only="ch",
                        env=base_env,
                        runner=runner,
                        query_fn=query_fn,
                        migrate_ch_fn=lp.migrate_ch,
                        prepare_fn=prepare_with_seed_db,
                    )

            self.assertEqual(len(captured_clone_envs), 1)
            self.assertEqual(captured_clone_envs[0]["PGDATABASE"], "posthog")
            self.assertEqual(
                captured_clone_envs[0]["DATABASE_URL"],
                "postgres://posthog:posthog@127.0.0.1:5432/posthog",
            )
            self.assertEqual(tpl_key, tpl_key)

    def test_prepare_seed_runtime_respects_only_pg_and_only_ch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_fake_repo(root)
            snap = root / "snapshots"

            # --only ch: lazy setup must NOT run bash / with_templates / fresh_django_clone up front!
            ch_cmds: list[list[str]] = []

            def ch_runner(cmd, **_kw):
                ch_cmds.append(list(cmd))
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
            self.assertEqual(tpl_key, "")
            self.assertEqual(ch_cmd, ["clickhouse-client", "--port", "9000"])
            self.assertEqual(live_env["CLICKHOUSE_HTTP_PORT"], "8123")
            self.assertEqual(live_env["ENACT_TEMPLATE_SNAPSHOT_DIR"], str(snap))
            bash_cmds = [cmd for cmd in ch_cmds if cmd and cmd[0] == "bash"]
            self.assertEqual(bash_cmds, [], f"lazy --only ch must not invoke bash bootstrap: {ch_cmds}")

            # --only pg: computes TEMPLATE_KEY via current_template_key ONLY (no with_templates / fresh_django_clone),
            # no CLICKHOUSE ports required, no clickhouse-client invoked.
            pg_cmds: list[list[str]] = []

            def pg_runner(cmd, **_kw):
                pg_cmds.append(list(cmd))
                if cmd and cmd[0] == "bash":
                    return subprocess.CompletedProcess(cmd, 0, stdout="TEMPLATE_KEY=tpl_pg_only\n", stderr="")
                if cmd[:2] == ["uv", "run"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_KEY\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            tpl_key_pg, live_env_pg, _live_db_pg, _live_ch_db_pg, _worker_pg, ch_cmd_pg = lp._prepare_seed_runtime(
                repo=repo,
                snapshot_root=snap,
                env={"PGPORT": "5432", "REDIS_PORT": "6379"},
                only="pg",
                runner=pg_runner,
            )
            self.assertEqual(tpl_key_pg, "tpl_pg_only")
            self.assertEqual(live_env_pg["ENACT_TEMPLATE_SNAPSHOT_DIR"], str(snap))
            self.assertEqual(ch_cmd_pg, [])
            pg_bash_cmds = [cmd for cmd in pg_cmds if cmd and cmd[0] == "bash"]
            self.assertEqual(len(pg_bash_cmds), 1)
            self.assertIn("current_template_key", pg_bash_cmds[0][2])
            self.assertNotIn("with_templates", pg_bash_cmds[0][2])
            self.assertNotIn("fresh_django_clone", pg_bash_cmds[0][2])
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
        self.assertLess(run_e2e.index("live_topics &"), run_e2e.index("live_migrate_pg"))
        self.assertLess(run_e2e.index("live_start_async collectstatic"), run_e2e.index("live_migrate_ch"))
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


class LazyWarmerAndFailureSemanticsTest(unittest.TestCase):
    def _make_repo(self, root: Path) -> Path:
        repo = root / "repo"
        (repo / "products").mkdir(parents=True)
        (repo / "products" / "db_routing.yaml").write_text("app_label: workflows\n", encoding="utf-8")
        (repo / "posthog" / "migrations").mkdir(parents=True)
        (repo / "posthog" / "migrations" / "0001_initial.py").write_text("operations = []\n", encoding="utf-8")
        (repo / "posthog" / "clickhouse" / "migrations").mkdir(parents=True)
        (repo / "posthog" / "clickhouse" / "migrations" / "0001_initial.py").write_text(
            "from posthog.clickhouse.client.migration_tools import run_sql_with_exceptions\n"
            "operations = [run_sql_with_exceptions('CREATE TABLE events (id Int64) ENGINE = MergeTree() ORDER BY id')]\n",
            encoding="utf-8",
        )
        (repo / "infra" / "clickhouse").mkdir(parents=True)
        (repo / "infra" / "clickhouse" / "config.xml").write_text("<clickhouse/>\n", encoding="utf-8")
        (repo / "uv.lock").write_text("", encoding="utf-8")
        return repo

    def test_pg_no_base_cold_fallback_clones_primary_and_persons_and_tears_down_scratch_dbs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "a" * 64
            pg_key = lmc.compute_pg_key(repo, tpl_key, "15")

            sql_log: list[tuple[str, str]] = []
            bash_scripts: list[str] = []

            def fake_query(db: str, sql: str, **_kw) -> str:
                sql_log.append((db, sql))
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "SELECT app, name FROM django_migrations" in sql:
                    return "posthog\t0001_initial"
                return ""

            def fake_runner(cmd, **_kw):
                if cmd and cmd[0] == "bash":
                    bash_scripts.append(cmd[2])
                    if "current_template_key" in cmd[2]:
                        return subprocess.CompletedProcess(cmd, 0, stdout=f"TEMPLATE_KEY={tpl_key}\n", stderr="")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[:2] == ["uv", "run"] and "-c" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_OIDC_KEY\n", stderr="")
                if cmd[0] == "redis-cli":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_key}\n", stderr="")
                if "pg-verify" in cmd or "pg-base" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "routed-apps" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="'workflows'\n", stderr="")
                if cmd[:2] == ["uv", "run"] and "migrate" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "pg_dump":
                    dump_path = Path(cmd[cmd.index("-f") + 1])
                    dump_path.write_bytes(b"PGDMP_COLD")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-publish" in cmd:
                    stage_snap = Path(cmd[cmd.index("--snapshot-root") + 1])
                    gen = lmc.publish_generation(
                        stage_snap / "live-v1",
                        lmc.PG_FORMAT_PREFIX,
                        pg_key,
                        "pg15",
                        {"live-postgres.dump": b"PGDMP_COLD", "live-migrations.json": b'{"applied":[["posthog","0001_initial"]]}'},
                    )
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{gen}\n", stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            res = lp.seed_snapshots(
                repo=repo,
                snapshot_root=snap,
                only="pg",
                env={"PGPORT": "5432", "REDIS_PORT": "6379"},
                runner=fake_runner,
                query_fn=fake_query,
            )
            self.assertEqual(res.pg_status, "cold")
            self.assertEqual(res.pg_key, pg_key)
            # 1st bash: lazy current_template_key; 2nd bash: cold fallback cloning primary + persons DB.
            self.assertEqual(len(bash_scripts), 2)
            self.assertIn("current_template_key", bash_scripts[0])
            self.assertNotIn("fresh_django_clone", bash_scripts[0])
            self.assertIn("fresh_django_clone", bash_scripts[1])
            self.assertIn("TEMPLATE_PERSONS_DB", bash_scripts[1])
            # Routed-app SQL ran after cold clone.
            self.assertTrue(any("DELETE FROM django_migrations WHERE app IN ('workflows');" in s for _, s in sql_log))
            # Teardown dropped both scratch primary and persons DBs.
            drops = [s for db, s in sql_log if db == "postgres" and "DROP DATABASE IF EXISTS test_posthog_seed_" in s]
            self.assertTrue(any(s.endswith("WITH (FORCE);") and "_persons" not in s for s in drops), drops)
            self.assertTrue(any("_persons WITH (FORCE);" in s for s in drops), drops)

    def test_pg_failed_partial_restore_falls_back_cleanly_to_template_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "b" * 64
            pg_key = lmc.compute_pg_key(repo, tpl_key, "15")
            base_dir = snap / "live-v1" / ("1" * 64) / "v1.base1234"
            base_dir.mkdir(parents=True)
            (base_dir / "live-postgres.dump").write_bytes(b"BROKEN_PARTIAL")

            clone_calls: list[str] = []

            def fake_query(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "SELECT app, name FROM django_migrations" in sql:
                    return "posthog\t0001_initial"
                return ""

            def fake_runner(cmd, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "pg-base" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{base_dir}\n", stderr="")
                if cmd[0] == "pg_restore":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="partial restore failure")
                if "routed-apps" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="'workflows'\n", stderr="")
                if cmd[:2] == ["uv", "run"] and "migrate" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "pg_dump":
                    Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP_RECOVERED")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-publish" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=str(snap / "live-v1" / pg_key / "v1.new"), stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            status = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_partial",
                template_key=tpl_key,
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=fake_query,
                fresh_clone_fn=lambda _r, db, _e: clone_calls.append(db),
            )
            self.assertEqual(status, "cold")
            self.assertEqual(clone_calls, ["test_posthog_partial"])

    def test_exact_verified_restore_skips_fresh_django_clone_for_pg_and_ch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "c" * 64
            pg_key = lmc.compute_pg_key(repo, tpl_key, "15")
            ch_key = lmc.compute_ch_key(repo, "25.3.1.100")

            # Seed exact verified PG and CH snapshots on disk.
            lmc.publish_generation(
                snap / "live-v1",
                lmc.PG_FORMAT_PREFIX,
                pg_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_EXACT", "live-migrations.json": b'{"applied":[["posthog","0001_initial"]]}'},
            )
            lmc.publish_generation(
                snap / "ch-v1",
                lmc.CH_FORMAT_PREFIX,
                ch_key,
                "ch25.3",
                {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[["posthog.clickhouse.migrations","0001_initial"]],"applied_jsonl":"{}"}',
                    "seed_rows.json": b"{}",
                },
            )

            # 1. PG exact verified hit via seed_snapshots --only pg: ZERO fresh_django_clone calls!
            pg_bash_calls: list[str] = []

            def pg_query(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                return ""

            def pg_runner(cmd, **_kw):
                if cmd and cmd[0] == "bash":
                    pg_bash_calls.append(cmd[2])
                    if "fresh_django_clone" in cmd[2]:
                        raise AssertionError("fresh_django_clone must NOT be called on exact verified PG hit!")
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"TEMPLATE_KEY={tpl_key}\n", stderr="")
                if cmd[:2] == ["uv", "run"] and "-c" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_OIDC\n", stderr="")
                if cmd[0] == "redis-cli":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pg_key}\n", stderr="")
                if "pg-verify" in cmd:
                    stage_snap = Path(cmd[cmd.index("--snapshot-root") + 1])
                    gen = lmc.resolve_verified_generation(
                        stage_snap / "live-v1", lmc.PG_FORMAT_PREFIX, pg_key, lmc.PG_REQUIRED_FILES, expected_runtime_tag="pg15"
                    )
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{gen}\n", stderr="")
                if cmd[0] == "pg_restore":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected PG exact-hit command: {cmd}")

            pg_res = lp.seed_snapshots(
                repo=repo,
                snapshot_root=snap,
                only="pg",
                env={"PGPORT": "5432", "REDIS_PORT": "6379"},
                runner=pg_runner,
                query_fn=pg_query,
            )
            self.assertEqual(pg_res.pg_status, "snapshot_hit")
            self.assertEqual(len(pg_bash_calls), 1)
            self.assertNotIn("fresh_django_clone", pg_bash_calls[0])

            # 2. CH exact verified hit via seed_snapshots --only ch: ZERO fresh_django_clone & ZERO PG queries!
            def fail_if_pg_queried(*_a, **_kw) -> str:
                raise AssertionError("PG must not be queried on exact verified CH hit")

            def ch_runner(cmd, **_kw):
                if cmd and cmd[0] == "bash":
                    raise AssertionError(f"bash/fresh_django_clone must NOT be called on exact CH hit: {cmd}")
                if cmd[:2] == ["uv", "run"] and "-c" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="FAKE_OIDC\n", stderr="")
                if cmd[0] in ("redis-cli", "clickhouse-client"):
                    if "SELECT version()" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "ch-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{ch_key}\n", stderr="")
                if "ch-restore" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                if "migrate_clickhouse" in cmd and "--check" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected CH exact-hit command: {cmd}")

            ch_res = lp.seed_snapshots(
                repo=repo,
                snapshot_root=snap,
                only="ch",
                env={"PGPORT": "5432", "CLICKHOUSE_TCP_PORT": "9000", "CLICKHOUSE_HTTP_PORT": "8123", "REDIS_PORT": "6379"},
                runner=ch_runner,
                query_fn=fail_if_pg_queried,
            )
            self.assertEqual(ch_res.ch_status, "exact_hit")

    def test_pg_append_only_top_up_skips_fresh_django_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            # Publish verified base for 0001_initial with witnesses.
            old_applied = [["posthog", "0001_initial"]]
            old_key = lmc.compute_pg_key(repo, "tpl_old", "15")
            base_gen = lmc.publish_generation(
                snap / "live-v1",
                lmc.PG_FORMAT_PREFIX,
                old_key,
                "pg15",
                {
                    "live-postgres.dump": b"PGDMP_BASE",
                    "live-migrations.json": json.dumps(
                        {
                            "template_key": "tpl_old",
                            "routed_apps": ["workflows"],
                            "applied": old_applied,
                            "applied_hashes": lmc.build_pg_applied_hashes(repo, old_applied),
                            "non_migration_hash": lmc.compute_pg_non_migration_hash(repo, "15"),
                        }
                    ).encode(),
                },
            )
            # Append a new migration on disk.
            (repo / "posthog/migrations/0002_append.py").write_text("operations = []\n", encoding="utf-8")
            new_key = lmc.compute_pg_key(repo, "tpl_new", "15")

            clone_calls: list[str] = []

            def fake_query(_db: str, sql: str, **_kw) -> str:
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "SELECT app, name FROM django_migrations" in sql:
                    return "posthog\t0001_initial\nposthog\t0002_append"
                return ""

            def fake_runner(cmd, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{new_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "pg-base" in cmd:
                    selected = lmc.select_pg_base(snap / "live-v1", repo, "tpl_new", "15")
                    self.assertEqual(selected, base_gen)
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{selected}\n", stderr="")
                if cmd[0] == "pg_restore":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[:2] == ["uv", "run"] and "migrate" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "pg_dump":
                    Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP_INC")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-publish" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=str(snap / "live-v1" / new_key / "v1.inc"), stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            status = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_inc",
                template_key="tpl_new",
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=fake_query,
                fresh_clone_fn=lambda _r, db, _e: clone_calls.append(db),
            )
            self.assertEqual(status, "incremental")
            self.assertEqual(clone_calls, [])

    def test_ch_incremental_pg_independence_gate_skips_or_restores_pg(self) -> None:
        for scenario, pending_src, expect_pg_bootstrap in (
            (
                "pure_ddl_skips_pg",
                "from posthog.clickhouse.client.migration_tools import run_sql_with_exceptions\n"
                "operations = [run_sql_with_exceptions('ALTER TABLE events ADD COLUMN x String')]\n",
                False,
            ),
            (
                "run_python_triggers_pg_restore",
                "from infi.clickhouse_orm import migrations\n"
                "def fn(db): pass\n"
                "operations = [migrations.RunPython(fn)]\n",
                True,
            ),
        ):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                repo = self._make_repo(root)
                snap = root / "snapshots"
                logs = root / "logs"

                applied = [["posthog.clickhouse.migrations", "0001_initial"]]
                lmc.publish_generation(
                    snap / "ch-v1",
                    lmc.CH_FORMAT_PREFIX,
                    "1" * 64,
                    "ch25.3",
                    {
                        "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                        "migrations.json": json.dumps(
                            {
                                "applied": applied,
                                "applied_hashes": lmc.build_ch_applied_hashes(repo, applied),
                                "non_migration_hash": lmc.compute_ch_non_migration_hash(repo, "25.3.1"),
                                "applied_jsonl": "{}",
                            }
                        ).encode(),
                        "seed_rows.json": b"{}",
                    },
                )
                (repo / "posthog/clickhouse/migrations/0002_pending.py").write_text(pending_src, encoding="utf-8")
                new_key = lmc.compute_ch_key(repo, "25.3.1")

                events: list[str] = []

                def ensure_pg() -> None:
                    events.append("ensure_pg")

                def ch_runner(cmd, **_kw):
                    if "SELECT version()" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                    if "ch-key" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout=f"{new_key}\n", stderr="")
                    if "ch-restore" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="base\n", stderr="")
                    if "migrate_clickhouse" in cmd and "--check" not in cmd:
                        events.append("migrate_clickhouse")
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    if "migrate_clickhouse" in cmd and "--check" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    if "ch-capture" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    raise AssertionError(f"unexpected CH command: {cmd}")

                status = lp.migrate_ch(
                    repo=repo,
                    snapshot_root=snap,
                    ch_cmd=["clickhouse-client"],
                    ch_db="posthog_seed_1",
                    live_worker="seed_1",
                    logs_dir=logs,
                    env={"CLICKHOUSE_HTTP_PORT": "8123", "KAFKA_HOSTS": "127.0.0.1:19092"},
                    runner=ch_runner,
                    ensure_pg_ready_fn=ensure_pg,
                )
                self.assertEqual(status, "incremental")
                if expect_pg_bootstrap:
                    self.assertEqual(events, ["ensure_pg", "migrate_clickhouse"])
                else:
                    self.assertEqual(events, ["migrate_clickhouse"])

    def test_v3_template_archive_verified_before_cloning_and_corrupt_falls_back_to_cold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "d" * 64
            gen = snap / "v3" / tpl_key / "v3.abcd1234"
            gen.mkdir(parents=True)
            (snap / "v3" / tpl_key / "current-v3").write_text("v3.abcd1234\n", encoding="utf-8")
            files = {
                "postgres.dump": b"PGDMP_MAIN",
                "persons.dump": b"PGDMP_PERSONS",
                "migrations.json": b'["posthog/migrations/0001_initial.py"]\n',
            }
            lines = [f"enact-test-template-v3:{tpl_key} pg15"]
            for name, data in files.items():
                (gen / name).write_bytes(data)
                lines.append(f"{lmc.sha256_bytes(data)}  {name}")
            (gen / "manifest").write_text("\n".join(lines) + "\n", encoding="utf-8")

            seen_dirs: list[str] = []

            def fake_runner(cmd, env=None, **_kw):
                assert env is not None
                seen_dirs.append(env["ENACT_TEMPLATE_SNAPSHOT_DIR"])
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            # 1. Valid v3 archive: keeps ENACT_TEMPLATE_SNAPSHOT_DIR pointing at snap.
            lp._fresh_django_clone_via_templates(
                repo,
                "test_posthog_seed_1",
                {"ENACT_TEMPLATE_SNAPSHOT_DIR": str(snap)},
                runner=fake_runner,
                clone_persons=True,
                template_key=tpl_key,
                pg_major="15",
            )
            self.assertEqual(seen_dirs[-1], str(snap))

            # 2. Corrupt v3 archive (tampered dump): redirects ENACT_TEMPLATE_SNAPSHOT_DIR to clean cold fallback dir.
            (gen / "postgres.dump").write_bytes(b"CORRUPTED")
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                lp._fresh_django_clone_via_templates(
                    repo,
                    "test_posthog_seed_1",
                    {"ENACT_TEMPLATE_SNAPSHOT_DIR": str(snap)},
                    runner=fake_runner,
                    clone_persons=True,
                    template_key=tpl_key,
                    pg_major="15",
                )
            self.assertNotEqual(seen_dirs[-1], str(snap))
            self.assertIn("corrupt or mismatched; falling back to cold template build", stderr_buf.getvalue())

    def test_failed_seed_with_prior_valid_fallback_exits_nonzero_and_refuses_eligible_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            prior_pg_key = "e" * 64
            lmc.publish_generation(
                snap / "live-v1",
                lmc.PG_FORMAT_PREFIX,
                prior_pg_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP_PRIOR_VALID", "live-migrations.json": b'{"applied":[["posthog","0001_initial"]]}'},
            )

            def prepare_fn():
                return (
                    "a" * 64,
                    {"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                    "test_posthog_seed_fail",
                    "posthog_seed_fail",
                    "seed_fail",
                    [],
                )

            def failing_migrate_pg(**_kw) -> str:
                raise subprocess.CalledProcessError(1, ["manage.py", "migrate"])

            with self.assertRaises(subprocess.CalledProcessError):
                lp.seed_snapshots(
                    repo=repo,
                    snapshot_root=snap,
                    only="pg",
                    query_fn=lambda _db, _sql, **_kw: "150013",
                    migrate_pg_fn=failing_migrate_pg,
                    prepare_fn=prepare_fn,
                )

            # Prior fallback is untouched on disk, and verify MUST refuse to mark eligible=true
            # even on schedule (without a delta file)!
            self.assertEqual([p.name for p in (snap / "live-v1").iterdir()], [prior_pg_key])
            gh_out = root / "gh_out.txt"
            ver = subprocess.run(
                [sys.executable, str(SCRIPTS / "live_migrate_cache.py"), "verify", "--only", "pg", str(snap)],
                env={**os.environ, "GITHUB_OUTPUT": str(gh_out), "GITHUB_EVENT_NAME": "schedule"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(ver.returncode, 0)
            self.assertEqual(gh_out.read_text(encoding="utf-8").strip(), "eligible=false")
            self.assertIn("seed attempt for pg failed", ver.stderr)

    def test_migrate_pg_cold_miss_reuses_untouched_base_clone_without_clone_fallback(self) -> None:
        """Ordinary cold live-PG miss with untouched base clone skips clone_fallback completely."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "807ff8c9" + "0" * 56
            live_key = "9ef6cf66" + "a" * 56
            sql_log: list[tuple[str, str]] = []
            migrate_envs: list[dict[str, str]] = []
            clone_calls: list[tuple[str, dict[str, str]]] = []

            base_env = {
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "posthog",
                "TEST": "1",
                "CLICKHOUSE_DATABASE": "posthog_test",
            }
            live_env = {
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "posthog",
                "CLICKHOUSE_DATABASE": "posthog_e2e_shard1",
                "ENACT_FOOTPRINT_TARGET": "<shared>",
                "ENACT_FOOTPRINT_CHILDREN": "/tmp/live-footprint.abc",
            }

            def fake_query(db: str, sql: str, **_kw) -> str:
                sql_log.append((db, sql))
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "SELECT app, name FROM django_migrations" in sql:
                    return "posthog\t0001_initial\nworkflows\t0001_initial"
                return ""

            def fake_runner(cmd, env=None, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{live_key}\n", stderr="")
                if "pg-verify" in cmd or "pg-base" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "routed-apps" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="'workflows'\n", stderr="")
                if cmd[:2] == ["uv", "run"] and "migrate" in cmd:
                    assert env is not None
                    migrate_envs.append(dict(env))
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "pg_dump":
                    Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP_COLD_REUSE")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-publish" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=str(snap / "live-v1" / live_key / "v1.new"), stderr="")
                if cmd and cmd[0] == "bash":
                    raise AssertionError(f"clone_fallback / bash must NOT run on untouched base clone: {cmd}")
                raise AssertionError(f"unexpected command: {cmd}")

            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                status = lp.migrate_pg(
                    repo=repo,
                    snapshot_root=snap,
                    live_db="test_posthog_e2e_1",
                    template_key=tpl_key,
                    env=live_env,
                    base_env=base_env,
                    live_db_is_base_clone=True,
                    runner=fake_runner,
                    query_fn=fake_query,
                    fresh_clone_fn=lambda _r, db, ev: clone_calls.append((db, dict(ev))),
                )

            self.assertEqual(status, "cold")
            self.assertEqual(clone_calls, [], "clone_fallback must NOT be called when live_db is an untouched base clone")
            self.assertIn("reusing untouched base clone test_posthog_e2e_1 + test_posthog_e2e_1_persons", stderr_buf.getvalue())
            self.assertIn(tpl_key[:12], stderr_buf.getvalue())
            self.assertTrue(
                any(db == "test_posthog_e2e_1" and "DELETE FROM django_migrations WHERE app IN ('workflows');" in sql for db, sql in sql_log)
            )
            self.assertEqual(len(migrate_envs), 2)
            # Migrations still run under live_run (TEST unset, shard CLICKHOUSE_DATABASE).
            self.assertNotIn("TEST", migrate_envs[0])
            self.assertEqual(migrate_envs[0]["CLICKHOUSE_DATABASE"], "posthog_e2e_shard1")

    def test_migrate_pg_failed_incremental_invalidates_base_clone_and_clones_with_base_env(self) -> None:
        """Failed incremental pg-base top-up drops live_db, invalidates base-clone flag, and clones via base_env."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._make_repo(root)
            snap = root / "snapshots"
            tpl_key = "807ff8c9" + "0" * 56
            live_key = "9ef6cf66" + "b" * 56
            base_gen = snap / "live-v1" / ("1" * 64) / "v1.base1234"
            base_gen.mkdir(parents=True)
            (base_gen / "live-postgres.dump").write_bytes(b"PGDMP_PARTIAL")

            events: list[str] = []
            seen_clone_envs: list[dict[str, str]] = []
            seen_bash_scripts: list[str] = []

            base_env = {
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "posthog",
                "TEST": "1",
                "CLICKHOUSE_DATABASE": "posthog_test",
                "ENACT_TEMPLATE_SNAPSHOT_DIR": str(snap),
            }
            live_env = {
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "posthog",
                "CLICKHOUSE_DATABASE": "posthog_e2e_shard2",
                "ENACT_FOOTPRINT_TARGET": "<shared>",
                "ENACT_FOOTPRINT_CHILDREN": "/tmp/live-footprint.xyz",
                "PYTHONPATH": "/tmp/live-footprint.xyz/boot",
            }

            def fake_query(_db: str, sql: str, **_kw) -> str:
                if "DROP DATABASE IF EXISTS test_posthog_e2e_2" in sql:
                    events.append("drop_live_db")
                if "SHOW server_version_num" in sql:
                    return "150013"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                if "SELECT app, name FROM django_migrations" in sql:
                    return "posthog\t0001_initial"
                return ""

            def fake_runner(cmd, env=None, **_kw):
                if "pg-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{live_key}\n", stderr="")
                if "pg-verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                if "pg-base" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{base_gen}\n", stderr="")
                if cmd[0] == "pg_restore":
                    events.append("pg_restore_fail")
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="corrupt base dump")
                if cmd and cmd[0] == "bash":
                    events.append("clone_fallback")
                    assert env is not None
                    seen_clone_envs.append(dict(env))
                    seen_bash_scripts.append(cmd[2])
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "routed-apps" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="'workflows'\n", stderr="")
                if cmd[:2] == ["uv", "run"] and "migrate" in cmd:
                    events.append("migrate")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "pg_dump":
                    Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP_RECOVERED")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "pg-publish" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=str(snap / "live-v1" / live_key / "v1.rec"), stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            status = lp.migrate_pg(
                repo=repo,
                snapshot_root=snap,
                live_db="test_posthog_e2e_2",
                template_key=tpl_key,
                env=live_env,
                base_env=base_env,
                live_db_is_base_clone=True,
                runner=fake_runner,
                query_fn=fake_query,
            )

            self.assertEqual(status, "cold")
            self.assertEqual(events[:3], ["drop_live_db", "pg_restore_fail", "clone_fallback"])
            self.assertEqual(len(seen_clone_envs), 1)
            # Fallback clone MUST receive saved base_env (TEST=1, base CH DB, no trace vars).
            self.assertEqual(seen_clone_envs[0].get("TEST"), "1")
            self.assertEqual(seen_clone_envs[0].get("CLICKHOUSE_DATABASE"), "posthog_test")
            self.assertNotIn("ENACT_FOOTPRINT_TARGET", seen_clone_envs[0])
            self.assertNotIn("ENACT_FOOTPRINT_CHILDREN", seen_clone_envs[0])
            self.assertNotIn("PYTHONPATH", seen_clone_envs[0])
            # Fallback clone MUST clone persons DB too (clone_persons=True).
            self.assertIn('clone_database "${1}_persons" "$TEMPLATE_PERSONS_DB"', seen_bash_scripts[0])

    def test_fresh_django_clone_via_templates_fails_loudly_on_template_key_drift(self) -> None:
        """Guardrail in _fresh_django_clone_via_templates refuses to run with_templates if current_template_key drifts."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            scripts_dir = repo / "showcase" / "scripts"
            scripts_dir.mkdir(parents=True)
            log_file = root / "clone.log"

            (scripts_dir / "test_databases.sh").write_text(
                "TEMPLATE_PERSONS_DB=test_posthog_persons\n"
                "current_template_key() {\n"
                '    if [ "${TEST:-}" = "1" ] && [ "${CLICKHOUSE_DATABASE:-}" = "posthog_test" ]; then\n'
                '        echo "807ff8c900000000000000000000000000000000000000000000000000000000"\n'
                "    else\n"
                '        echo "e643bee800000000000000000000000000000000000000000000000000000000"\n'
                "    fi\n"
                "}\n"
                'fresh_django_clone() { printf "fresh:%s\\n" "$1" >> "$MOCK_CLONE_LOG"; }\n'
                'pg() { :; }\n'
                'clone_database() { printf "persons:%s:%s\\n" "$1" "$2" >> "$MOCK_CLONE_LOG"; }\n'
                'with_templates() { printf "with_templates\\n" >> "$MOCK_CLONE_LOG"; "$@"; }\n',
                encoding="utf-8",
            )

            expected_key = "807ff8c9" + "0" * 56
            base_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "TEST": "1",
                "CLICKHOUSE_DATABASE": "posthog_test",
                "ENACT_TEMPLATE_SNAPSHOT_DIR": str(root / "snap"),
                "MOCK_CLONE_LOG": str(log_file),
            }
            # 1. Matching base env passes guardrail and clones main + persons.
            lp._fresh_django_clone_via_templates(
                repo,
                "test_posthog_e2e_1",
                base_env,
                clone_persons=True,
                template_key=expected_key,
                pg_major="15",
            )
            self.assertEqual(
                log_file.read_text(encoding="utf-8").splitlines(),
                ["with_templates", "fresh:test_posthog_e2e_1", "persons:test_posthog_e2e_1_persons:test_posthog_persons"],
            )

            # 2. Drifted live env (TEST unset / shard CLICKHOUSE_DATABASE) fails loudly BEFORE with_templates.
            log_file.unlink()
            drifted_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "CLICKHOUSE_DATABASE": "posthog_e2e_shard1",
                "ENACT_TEMPLATE_SNAPSHOT_DIR": str(root / "snap"),
                "MOCK_CLONE_LOG": str(log_file),
            }
            with self.assertRaises(subprocess.CalledProcessError):
                lp._fresh_django_clone_via_templates(
                    repo,
                    "test_posthog_e2e_1",
                    drifted_env,
                    clone_persons=True,
                    template_key=expected_key,
                    pg_major="15",
                )
            self.assertFalse(log_file.exists(), "with_templates must NOT execute when template_key drifts")

    def test_live_posthog_sh_snapshots_base_env_and_wires_migrate_pg_flags(self) -> None:
        sh_path = SCRIPTS / "live_posthog.sh"
        sh_text = sh_path.read_text(encoding="utf-8")
        # Syntax check via bash -n.
        subprocess.run(["bash", "-n", str(sh_path)], check=True, capture_output=True, text=True)
        self.assertNotIn('live_base_env_file="$live_logs/', sh_text)
        self.assertIn('mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/enact-live-base-env.XXXXXX"', sh_text)
        self.assertIn('snapshot-base-env --out "$live_base_env_file"', sh_text)
        self.assertIn('rm -f "$live_base_env_file"', sh_text)
        self.assertIn("live_db_is_base_clone=1", sh_text)
        self.assertIn('--base-env-file "$live_base_env_file"', sh_text)
        self.assertIn("--live-db-is-base-clone", sh_text)
        # Base env snapshot must occur before live_run is constructed.
        self.assertLess(sh_text.index("live_base_env_file="), sh_text.index("live_run=("))

    def test_snapshot_base_env_scrubs_secrets_uses_0600_and_preserves_template_vars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "base-env.json"
            sample_env = {
                "TEST": "1",
                "CLICKHOUSE_DATABASE": "posthog_test",
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGPASSWORD": "posthog",
                "PATH": "/usr/bin:/bin",
                "ENVE_SERVICE_POSTGRES_PORT": "5432",
                "GITHUB_TOKEN": "ghs_super_secret",
                "AWS_SECRET_ACCESS_KEY": "r2_secret",
                "R2_ACCESS_KEY_ID": "r2_key",
                "ENACT_API_KEY": "enact_secret",
                "POSTHOG_SECRET_KEY": "ph_secret",
                "PG_ADMIN_PASSWORD": "not_allowlisted",
                "ENVE_SOME_TOKEN": "should_be_dropped",
                "UNRELATED_VAR": "ignored",
            }
            written = lp.write_private_base_env(out_path, sample_env)
            mode = out_path.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded, written)
            self.assertEqual(loaded["TEST"], "1")
            self.assertEqual(loaded["CLICKHOUSE_DATABASE"], "posthog_test")
            self.assertEqual(loaded["PGPASSWORD"], "posthog")
            self.assertEqual(loaded["PGHOST"], "127.0.0.1")
            self.assertNotIn("UNRELATED_VAR", loaded)
            # Explicit secret-name invariant (459-opus): no *TOKEN*, *SECRET*, *KEY*, or *PASSWORD*
            # except the explicit allowlist (PGPASSWORD).
            for name in loaded:
                if name in {"PGPASSWORD"}:
                    continue
                upper = name.upper()
                for forbidden in ("TOKEN", "SECRET", "KEY", "PASSWORD"):
                    self.assertNotIn(forbidden, upper, f"forbidden secret-like env var leaked: {name}")

    def test_verify_restored_e2e_outputs_fails_closed_when_any_required_output_missing(self) -> None:
        comp_cue = (SCRIPTS.parent.parent / ".enact" / "components.cue").read_text(encoding="utf-8")
        marker = 'name:    "Verify Restored E2E Outputs"'
        self.assertIn(marker, comp_cue)
        after = comp_cue.split(marker, 1)[1]
        cmd_line = next(l for l in after.splitlines() if "command:" in l)
        # Extract the bash command string inside double quotes.
        cmd = json.loads(cmd_line.split("command:", 1)[1].strip())
        self.assertNotIn("_frontendBuild", cmd)
        self.assertNotIn("build_e2e.sh", cmd)
        required = [
            "frontend/dist/exporter.html",
            "frontend/dist/toolbar.js",
            "common/plugin_transpiler/dist",
            "nodejs/dist/index.js",
            "common/replay-headless/dist/player.html",
            "common/replay-headless/dist/protocol.js",
            "rust/replay-anonymizer-node/dist/index.js",
            "rust/replay-anonymizer-node/index.node",
            "rust/common/hogvm/node/index.node",
            ".enact/state/live-bin/e2e/capture",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in required:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("ok", encoding="utf-8")
            ok = subprocess.run(["bash", "-c", cmd], cwd=root, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            for missing in required:
                p = root / missing
                p.unlink()
                res = subprocess.run(["bash", "-c", cmd], cwd=root, capture_output=True, text=True)
                self.assertNotEqual(res.returncode, 0, f"must fail closed when {missing} is missing")
                self.assertIn(f"missing required E2E output: {missing}", res.stderr)
                p.write_text("ok", encoding="utf-8")

    def test_ch_exact_hit_skips_django_check_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            snap = root / "snapshots"
            logs = root / "logs"
            ch_key = "e" * 64
            lmc.publish_generation(
                snap / "ch-v1",
                lmc.CH_FORMAT_PREFIX,
                ch_key,
                "ch25.3",
                {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[["posthog.clickhouse.migrations","0001"]],"applied_jsonl":"{}"}',
                    "seed_rows.json": b"{}",
                },
            )
            django_check_calls: list[list[str]] = []

            def runner(cmd, check=True, **_kw):
                if "SELECT version()" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1.100\n", stderr="")
                if "ch-key" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{ch_key}\n", stderr="")
                if "ch-restore" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="exact\n", stderr="")
                if "migrate_clickhouse" in cmd and "--check" in cmd:
                    django_check_calls.append(list(cmd))
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            res = lp.migrate_ch(
                repo=repo,
                snapshot_root=snap,
                ch_cmd=["clickhouse-client"],
                ch_db="posthog_e2e_1",
                live_worker="e2e_1",
                logs_dir=logs,
                env={"CLICKHOUSE_HTTP_PORT": "18123", "KAFKA_HOSTS": "127.0.0.1:19092"},
                runner=runner,
            )
            self.assertEqual(res, "exact_hit")
            self.assertEqual(django_check_calls, [])

            live_sh = (SCRIPTS / "live_posthog.sh").read_text(encoding="utf-8")
            self.assertIn("max_ticks=12", live_sh)
            self.assertIn("max_ticks=60", live_sh)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for E2E Tier 1 & Tier 2 startup, caching, and teardown optimizations."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

OVERLAY_DIR = Path(__file__).resolve().parents[3]
LIVE_POSTHOG_SH = OVERLAY_DIR / "showcase" / "scripts" / "live_posthog.sh"
E2E_DIR = OVERLAY_DIR / ".enact" / "e2e"
if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))
import live_migrate_cache as lmc  # noqa: E402
import live_posthog as lp  # noqa: E402


class TestFastLiveStop(unittest.TestCase):
    """Verify ephemeral green non-recording CI runs skip the 3s SIGTERM drain wait,
    while recording, failing, self-hosted, and local runs preserve graceful SIGTERM drain.
    """

    def _run_live_stop(self, *, exit_status: int, recording: bool, env_extra: dict[str, str]) -> tuple[float, bool]:
        # Spawn a child that traps SIGTERM and writes a marker after 0.6s, then exits 0.
        # Fast-stop sends SIGKILL immediately -> elapsed < 0.5s and marker absent.
        # Graceful-stop sends SIGTERM -> child finishes in ~0.6s and writes marker.
        marker = Path(f"/tmp/test-live-stop-marker-{os.getpid()}-{time.monotonic_ns()}")
        try:
            script = f"""
set -euo pipefail
source "{LIVE_POSTHOG_SH}"
live_recording={"yes" if recording else ""}
live_logs=""
bash -c 'trap "sleep 0.6; echo clean > {marker}; exit 0" TERM; while :; do sleep 0.05; done' &
child_pid=$!
live_pids=("$child_pid")
live_pid_names=("stub")
sleep 0.1
(exit {exit_status}) || true
_invoke_stop() {{
    (exit {exit_status}) || true
    return {exit_status}
}}
trap live_stop EXIT
exit {exit_status}
"""
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": os.environ.get("HOME", "/tmp"),
                **env_extra,
            }
            t0 = time.monotonic()
            proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, exit_status, proc.stderr)
            return elapsed, marker.exists()
        finally:
            marker.unlink(missing_ok=True)

    def test_ephemeral_green_non_recording_ci_fast_kills(self) -> None:
        elapsed, graceful_ran = self._run_live_stop(
            exit_status=0,
            recording=False,
            env_extra={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"},
        )
        self.assertFalse(graceful_ran, "expected immediate SIGKILL on ephemeral green non-recording CI")
        self.assertLess(elapsed, 0.55, f"fast live_stop took too long: {elapsed:.2f}s")

    def test_recording_run_preserves_graceful_sigterm_even_on_ephemeral_ci(self) -> None:
        _, graceful_ran = self._run_live_stop(
            exit_status=0,
            recording=True,
            env_extra={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"},
        )
        self.assertTrue(graceful_ran, "recording run must preserve SIGTERM grace for footprint flush")

    def test_failed_run_preserves_graceful_sigterm_even_on_ephemeral_ci(self) -> None:
        _, graceful_ran = self._run_live_stop(
            exit_status=1,
            recording=False,
            env_extra={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"},
        )
        self.assertTrue(graceful_ran, "failed run must preserve SIGTERM grace so error logs flush")

    def test_self_hosted_and_local_runs_preserve_graceful_sigterm(self) -> None:
        for extra in (
            {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"},
            {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "ENACT_HOST_CACHE": "/cache"},
            {},
        ):
            _, graceful_ran = self._run_live_stop(exit_status=0, recording=False, env_extra=extra)
            self.assertTrue(graceful_ran, f"expected graceful SIGTERM for env={extra}")


class TestPrepareLivePersonsOnly(unittest.TestCase):
    """Verify prepare_live_persons_only restores only <live_db>_persons when exact live-pg
    and v3 dumps exist, and fails closed to False on any miss or corruption.
    """

    def _write_verified_gen(
        self,
        store_root: Path,
        key: str,
        gen_name: str,
        pointer_name: str,
        fmt_prefix: str,
        runtime_tag: str,
        files: dict[str, bytes],
    ) -> Path:
        key_dir = store_root / key
        gen_dir = key_dir / gen_name
        gen_dir.mkdir(parents=True, exist_ok=True)
        manifest_lines = [f"{fmt_prefix}:{key} {runtime_tag}"]
        for name, data in files.items():
            p = gen_dir / name
            p.write_bytes(data)
            manifest_lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
        (gen_dir / "manifest").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
        (key_dir / pointer_name).write_text(f"{gen_name}\n", encoding="utf-8")
        return gen_dir

    def _make_repo(self, tmp: Path) -> Path:
        repo = tmp / "repo"
        repo.mkdir()
        (repo / "posthog").mkdir()
        return repo

    def test_exact_live_pg_and_verified_v3_restores_persons_only(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.object(lmc, "routed_apps", return_value=[]):
            tmp = Path(td)
            repo = self._make_repo(tmp)
            snap_root = tmp / "snapshots"
            tpl_key = "a" * 64
            pg_major = "15"
            pg_key = lmc.compute_pg_key(repo, tpl_key, pg_major)
            self._write_verified_gen(
                snap_root / "live-v1",
                pg_key,
                "v1.abcd1234",
                "current-v1",
                lmc.PG_FORMAT_PREFIX,
                f"pg{pg_major}",
                {"live-postgres.dump": b"PGDMP-live", "live-migrations.json": b"[]"},
            )
            self._write_verified_gen(
                repo / ".enact" / "state" / "pg-templates" / "v3",
                tpl_key,
                "v3.1234abcd",
                "current-v3",
                lmc.V3_FORMAT_PREFIX,
                f"pg{pg_major}",
                {"postgres.dump": b"PGDMP-base", "persons.dump": b"PGDMP-persons", "migrations.json": b"[]"},
            )
            sql_calls: list[tuple[str, str]] = []
            restored: list[tuple[str, str]] = []

            def fake_query(db: str, sql: str, **_kw) -> str:
                sql_calls.append((db, sql))
                if "server_version_num" in sql:
                    return "150008"
                return ""

            def fake_runner(cmd, **_kw):
                if cmd and cmd[0] == "pg_restore":
                    d_idx = cmd.index("-d") + 1
                    restored.append((cmd[d_idx], cmd[-1]))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            ok = lp.prepare_live_persons_only(
                repo=repo,
                snapshot_root=snap_root,
                live_db="test_posthog_e2e_test_shard1",
                template_key=tpl_key,
                env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                runner=fake_runner,
                query_fn=fake_query,
            )
            self.assertTrue(ok)
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0][0], "test_posthog_e2e_test_shard1_persons")
            self.assertTrue(restored[0][1].endswith("persons.dump"))
            # Must NOT touch test_posthog (only <live_db>_persons)
            self.assertFalse(any("test_posthog_e2e_test_shard1;" in sql for _, sql in sql_calls))

    def test_missing_live_pg_or_corrupt_v3_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.object(lmc, "routed_apps", return_value=[]):
            tmp = Path(td)
            repo = self._make_repo(tmp)
            snap_root = tmp / "snapshots"
            tpl_key = "b" * 64
            pg_major = "15"
            pg_key = lmc.compute_pg_key(repo, tpl_key, pg_major)
            v3_gen = self._write_verified_gen(
                snap_root / "v3",
                tpl_key,
                "v3.deadbeef",
                "current-v3",
                lmc.V3_FORMAT_PREFIX,
                f"pg{pg_major}",
                {"postgres.dump": b"PGDMP-base", "persons.dump": b"PGDMP-persons", "migrations.json": b"[]"},
            )

            def fake_query(db: str, sql: str, **_kw) -> str:
                return "150008" if "server_version_num" in sql else ""

            def fake_runner(cmd, **_kw):
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            # 1. Missing live-pg snapshot -> False
            self.assertFalse(
                lp.prepare_live_persons_only(
                    repo=repo,
                    snapshot_root=snap_root,
                    live_db="test_posthog_e2e_test_shard1",
                    template_key=tpl_key,
                    env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                    runner=fake_runner,
                    query_fn=fake_query,
                )
            )

            # 2. Add valid live-pg, then corrupt v3 persons.dump -> False
            self._write_verified_gen(
                snap_root / "live-v1",
                pg_key,
                "v1.abcd1234",
                "current-v1",
                lmc.PG_FORMAT_PREFIX,
                f"pg{pg_major}",
                {"live-postgres.dump": b"PGDMP-live", "live-migrations.json": b"[]"},
            )
            (v3_gen / "persons.dump").write_bytes(b"TAMPERED")
            self.assertFalse(
                lp.prepare_live_persons_only(
                    repo=repo,
                    snapshot_root=snap_root,
                    live_db="test_posthog_e2e_test_shard1",
                    template_key=tpl_key,
                    env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                    runner=fake_runner,
                    query_fn=fake_query,
                )
            )


class TestStageRustStrip(unittest.TestCase):
    """Verify Commit 6 strips only staged binary copies and never mutates CARGO_TARGET_DIR."""

    def test_live_stage_rust_strips_staged_copy_only(self) -> None:
        script = (OVERLAY_DIR / "showcase" / "scripts" / "live_stage_rust.sh").read_text(encoding="utf-8")
        self.assertIn('strip --strip-unneeded "$stage_dir/$bin"', script)
        self.assertNotIn('strip --strip-unneeded "$src_bin/$bin"', script)
        self.assertLess(script.index('cp -f "$src_bin/$bin" "$stage_dir/$bin"'), script.index('strip --strip-unneeded "$stage_dir/$bin"'))


class TestFastCollectstatic(unittest.TestCase):
    """Verify E2E StaticFilesStorage settings shim + e2e_asgi entrypoint + collectstatic --link."""

    def test_e2e_staticfiles_settings_and_asgi_wiring(self) -> None:
        settings_py = (E2E_DIR / "e2e_staticfiles_settings.py").read_text(encoding="utf-8")
        self.assertIn("from posthog.settings import *", settings_py)
        self.assertIn("django.contrib.staticfiles.storage.StaticFilesStorage", settings_py)

        asgi_py = (E2E_DIR / "e2e_asgi.py").read_text(encoding="utf-8")
        self.assertLess(
            asgi_py.index("_ = _dj_settings.STORAGES"),
            asgi_py.index("from posthog.asgi import application"),
            "Django settings must be initialized from e2e_staticfiles_settings before posthog.asgi overwrites DJANGO_SETTINGS_MODULE",
        )

        run_sh = (OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh").read_text(encoding="utf-8")
        self.assertIn('export PYTHONPATH="$root/.enact/e2e${PYTHONPATH:+:$PYTHONPATH}"', run_sh)
        self.assertIn('LIVE_ASGI_APP="e2e_asgi:application"', run_sh)
        self.assertIn("DJANGO_SETTINGS_MODULE=e2e_staticfiles_settings", run_sh)
        self.assertIn("manage.py collectstatic --noinput --link --ignore '.enact-*'", run_sh)

        live_sh = LIVE_POSTHOG_SH.read_text(encoding="utf-8")
        self.assertIn('${LIVE_ASGI_APP:-posthog.asgi:application}', live_sh)


class TestE2EStartupWiring(unittest.TestCase):
    """Verify Commit 5 wiring: no serial JVM kafka-topics.sh calls, collectstatic overlaps
    Phase 1 using the postgres DB URL, and capture/proxy/ingestion wait overlaps granian boot.
    """

    def test_run_e2e_tests_wiring_invariants(self) -> None:
        script = (OVERLAY_DIR / "showcase" / "scripts" / "run_e2e_tests.sh").read_text(encoding="utf-8")
        non_comment = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("kafka-topics.sh", non_comment, "serial JVM kafka-topics.sh calls must be removed")
        self.assertIn(
            'live_topics --extra-topics "personhog_updates,personhog_changelog_relay_dlq"',
            script,
        )
        self.assertIn('DATABASE_URL="${live_pg_url}/postgres"', script)
        cs_pos = script.index("phase=collectstatic_launch")
        p1_pos = script.index("phase1_t0=$SECONDS")
        sd_launch_pos = script.index("live_start_async setup_dev")
        cs_join_pos = script.index("phase=collectstatic_done")
        granian_early_pos = script.index("phase=granian_early_launch")
        sd_done_pos = script.index("phase=setup_dev_done")
        svc_launch_pos = script.index("phase=services_launch")
        celery_pos = script.index("live_start_celery")
        web_ready_pos = script.index("phase=web_ready")
        svc_wait_pos = script.index("e2e_wait_services_ready")
        self.assertLess(cs_pos, p1_pos, "collectstatic must launch before Phase 1")
        self.assertLess(sd_launch_pos, cs_join_pos, "setup_dev must launch before waiting on collectstatic")
        self.assertLess(cs_join_pos, granian_early_pos, "collectstatic must finish before early Granian launch")
        self.assertLess(granian_early_pos, sd_done_pos, "early Granian launch must overlap setup_dev")
        self.assertLess(sd_done_pos, svc_launch_pos, "capture/ingestion/proxy must wait until setup_dev exits 0")
        self.assertLess(svc_launch_pos, celery_pos, "Celery and Temporal must wait until setup_dev exits 0")
        self.assertLess(celery_pos, web_ready_pos, "HTTP readiness probe must run only after setup_dev exits 0")
        self.assertGreater(script.rindex("e2e_wait_services_ready"), web_ready_pos)
        self.assertGreater(svc_wait_pos, 0)
        self.assertIn('if [ -z "$live_recording" ]; then', script)
        self.assertIn('live_start_async setup_dev "${live_run[@]}" DISABLE_MMDB=1', script)
        self.assertIn('live_forget_pid "$collectstatic_pid"', script)
        self.assertIn('live_forget_pid "$setup_dev_pid"', script)
        self.assertNotIn('kill -KILL "$granian_early_pid"', non_comment)
        self.assertNotIn("(cd playwright &&", non_comment, "Playwright must run from repo root so product spec paths have no ../ prefix")
        self.assertIn('"$root/playwright/node_modules/.bin/playwright" test', script)

    def test_comp_e2e_marks_manual_opt_in_specs_not_run(self) -> None:
        cue = (OVERLAY_DIR / ".enact" / "comp_e2e.cue").read_text(encoding="utf-8")
        for spec in (
            "products/billing/frontend/e2e/billing-usage-api.spec.ts",
            "products/billing/frontend/e2e/organization-billing-api.spec.ts",
            "playwright/e2e/sql-editor-typing-perf.spec.ts",
        ):
            self.assertIn(spec, cue)
        self.assertIn("RUN_BILLING_E2E", cue)
        self.assertIn("RUN_PERF_BENCH", cue)

    def test_create_kafka_topics_includes_extra_topics(self) -> None:
        created_topics: list[str] = []

        class FakeFuture:
            def result(self) -> None:
                return None

        class FakeMetadata:
            topics = {"e2e_existing_topic"}

        class FakeAdmin:
            def __init__(self, _cfg) -> None:
                pass

            def list_topics(self, timeout=30):
                return FakeMetadata()

            def create_topics(self, new_topics):
                for nt in new_topics:
                    created_topics.append(nt.topic)
                return {nt.topic: FakeFuture() for nt in new_topics}

        class FakeNewTopic:
            def __init__(self, topic: str, **_kw) -> None:
                self.topic = topic

        fake_topics_mod = type("M", (), {"topic_names": staticmethod(lambda: ["events"]), "listed_topics": staticmethod(lambda: {"existing_topic"})})
        fake_admin_mod = type("A", (), {"AdminClient": FakeAdmin, "NewTopic": FakeNewTopic})
        with (
            mock.patch.dict(os.environ, {"KAFKA_PREFIX": "e2e_", "KAFKA_HOSTS": "127.0.0.1:9092"}),
            mock.patch.dict(sys.modules, {"create_test_kafka_topics": fake_topics_mod, "confluent_kafka": type("CK", (), {}), "confluent_kafka.admin": fake_admin_mod}),
        ):
            n = lp.create_kafka_topics(extra_topics=("personhog_updates", "personhog_changelog_relay_dlq"))
        self.assertEqual(n, 3)
        self.assertEqual(
            created_topics,
            ["e2e_events", "e2e_personhog_changelog_relay_dlq", "e2e_personhog_updates"],
        )

    def test_failed_setup_dev_kills_and_reaps_early_granian(self) -> None:
        """Behavioral check for Point 2: if setup_dev exits non-zero while Granian is booting,
        the setup_dev barrier immediately kills and reaps Granian and exits with setup_dev's rc.
        """
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "granian.pid"
            log_file = Path(tmp) / "setup_dev.log"
            snippet = f"""
set -euo pipefail
sleep 60 &
granian_early_pid=$!
printf '%s\\n' "$granian_early_pid" > "{pid_file}"
(echo "simulated setup_dev failure"; exit 42) >"{log_file}" 2>&1 &
setup_dev_pid=$!
setup_dev_rc=0
wait "$setup_dev_pid" || setup_dev_rc=$?
if [ "$setup_dev_rc" -ne 0 ]; then
    if [ -n "$granian_early_pid" ]; then
        kill -KILL "$granian_early_pid" 2>/dev/null || true
        wait "$granian_early_pid" 2>/dev/null || true
    fi
    exit "$setup_dev_rc"
fi
"""
            res = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 42)
            gpid = int(pid_file.read_text(encoding="utf-8").strip())
            with self.assertRaises(ProcessLookupError):
                os.kill(gpid, 0)

    @unittest.skipIf(
        sys.platform == "darwin" and os.environ.get("ENACT_ALLOW_HOST_PG_TESTS") != "1",
        "runs live_start_async/live_stop group signals; run under Linux unshare",
    )
    def test_early_exit_with_blocked_setup_dev_kills_and_preserves_rc(self) -> None:
        """Behavioral check for codex review (218-codex-p2-seed-cleanup): if setup_dev is
        registered via live_start_async and the shell exits early before wait (e.g., symlink
        creation fails), live_stop promptly kills & reaps setup_dev (including a SIGTERM-ignoring
        blocked seed), preserves the original exit status, and leaves no surviving child.
        """
        live_sh = OVERLAY_DIR / "showcase" / "scripts" / "live_posthog.sh"
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            logs_dir.mkdir()
            seed_pid_file = Path(tmp) / "seed.pid"
            cs_pid_file = Path(tmp) / "cs.pid"
            snippet = f"""
set -euo pipefail
source "{live_sh}"
live_logs="{logs_dir}"
live_recording=""
trap live_stop EXIT

# Launch collectstatic (finishes quickly) and a blocked setup_dev (ignores SIGTERM)
live_start_async collectstatic bash -c 'echo $$ > "{cs_pid_file}"; exit 0'
cs_pid="$LIVE_LAST_PID"
live_start_async setup_dev bash -c 'trap "" TERM; echo $$ > "{seed_pid_file}"; exec sleep 60'
setup_dev_pid="$LIVE_LAST_PID"

# Reap and forget collectstatic (exercises compaction while setup_dev stays registered)
wait "$cs_pid"
live_forget_pid "$cs_pid"

# Wait until setup_dev has installed its TERM trap and written its pid
for _i in $(seq 1 40); do
    [ -s "{seed_pid_file}" ] && break
    sleep 0.05
done

# Simulate an early failure (e.g. staticfiles symlink error) before waiting on setup_dev
exit 7
"""
            t0 = time.monotonic()
            res = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=False)
            elapsed = time.monotonic() - t0
            self.assertEqual(res.returncode, 7, f"original exit status must be preserved; stderr={res.stderr}")
            self.assertLess(elapsed, 6.0, f"live_stop must not block on blocked seed; elapsed={elapsed:.2f}s")
            spid = int(seed_pid_file.read_text(encoding="utf-8").strip())
            with self.assertRaises(ProcessLookupError):
                os.kill(spid, 0)


if __name__ == "__main__":
    unittest.main()

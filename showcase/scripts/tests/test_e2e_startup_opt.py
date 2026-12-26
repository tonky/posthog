"""Unit tests for E2E startup optimizations (Kafka topic batching, CDP_API_URL/setup_dev, parallel boot)."""

from __future__ import annotations

import gzip
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_OVERLAY = Path(__file__).resolve().parents[3]
_SCRIPTS = _OVERLAY / "showcase" / "scripts"
_LIVE_PY = _OVERLAY / ".enact" / "e2e" / "live_posthog.py"
_LMC_PY = _OVERLAY / ".enact" / "e2e" / "live_migrate_cache.py"
_SPEC = importlib.util.spec_from_file_location("live_posthog_startup_opt_test", _LIVE_PY)
assert _SPEC and _SPEC.loader
_LP = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _LP
_SPEC.loader.exec_module(_LP)
_LMC_SPEC = importlib.util.spec_from_file_location("live_migrate_cache_startup_opt_test", _LMC_PY)
assert _LMC_SPEC and _LMC_SPEC.loader
_LMC = importlib.util.module_from_spec(_LMC_SPEC)
sys.modules[_LMC_SPEC.name] = _LMC
_LMC_SPEC.loader.exec_module(_LMC)


class E2EStartupKafkaTopicsTests(unittest.TestCase):
    def test_create_kafka_topics_includes_prefixed_extra_topics_and_skips_existing(self) -> None:
        created: list[str] = []

        class _FakeFuture:
            def result(self) -> None:
                return None

        class _FakeMeta:
            topics = {"e2e_1_already_exists": object()}

        class _FakeNewTopic:
            def __init__(self, topic: str, num_partitions: int = 1, replication_factor: int = 1) -> None:
                self.topic = topic

        class _FakeAdminClient:
            def __init__(self, cfg: dict) -> None:
                self.cfg = cfg

            def list_topics(self, timeout: int = 30):
                return _FakeMeta()

            def create_topics(self, new_topics):
                for nt in new_topics:
                    created.append(nt.topic)
                return {nt.topic: _FakeFuture() for nt in new_topics}

        fake_admin_mod = types.ModuleType("confluent_kafka.admin")
        fake_admin_mod.AdminClient = _FakeAdminClient  # type: ignore[attr-defined]
        fake_admin_mod.NewTopic = _FakeNewTopic  # type: ignore[attr-defined]
        fake_ck_mod = types.ModuleType("confluent_kafka")
        fake_ck_mod.admin = fake_admin_mod  # type: ignore[attr-defined]

        fake_topics_mod = types.ModuleType("create_test_kafka_topics")
        fake_topics_mod.topic_names = lambda: ["events_plugin_ingestion", "already_exists"]  # type: ignore[attr-defined]
        fake_topics_mod.listed_topics = lambda: {"clickhouse_person"}  # type: ignore[attr-defined]

        with mock.patch.dict(
            sys.modules,
            {
                "confluent_kafka": fake_ck_mod,
                "confluent_kafka.admin": fake_admin_mod,
                "create_test_kafka_topics": fake_topics_mod,
            },
        ), mock.patch.dict(
            os.environ,
            {"KAFKA_PREFIX": "e2e_1_", "KAFKA_HOSTS": "127.0.0.1:9092"},
            clear=False,
        ):
            count = _LP.create_kafka_topics(
                extra_topics=["personhog_updates,personhog_changelog_relay_dlq", "  "]
            )

        self.assertEqual(count, 4)
        self.assertEqual(
            created,
            [
                "e2e_1_clickhouse_person",
                "e2e_1_events_plugin_ingestion",
                "e2e_1_personhog_changelog_relay_dlq",
                "e2e_1_personhog_updates",
            ],
        )

    def test_run_e2e_tests_batches_personhog_topics_and_drops_kafka_topics_sh(self) -> None:
        e2e_sh = (_SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")
        self.assertIn("live_topics personhog_updates personhog_changelog_relay_dlq", e2e_sh)
        self.assertNotIn("kafka-topics.sh", e2e_sh)


class E2EStartupCdpSetupDevTests(unittest.TestCase):
    def test_cdp_api_and_setup_dev_env_isolation_and_ordering(self) -> None:
        e2e_sh = (_SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")

        # 1. need_cdp_api is computed before CDP_API_URL is conditionally added to live_run.
        idx_need = e2e_sh.index("need_cdp_api=0")
        idx_cdp_url = e2e_sh.index('live_run+=(CDP_API_URL="http://127.0.0.1:$cdp_api_port")')
        self.assertLess(idx_need, idx_cdp_url)

        # 2. DISABLE_MMDB must NEVER be added to live_run (must stay scoped to setup_dev only).
        self.assertNotIn("live_run+=(DISABLE_MMDB", e2e_sh)
        for line in e2e_sh.splitlines():
            if "live_run+=" in line:
                self.assertNotIn("DISABLE_MMDB", line)

        # 3. cdp-api starts early (before setup_dev) and is awaited in Phase 5 AFTER setup_dev
        #    (matching upstream ci-e2e-playwright.yml, which runs setup_dev before plugins boot).
        idx_cdp_start = e2e_sh.index("live_start_async cdp-api")
        idx_setup_dev = e2e_sh.index(
            '"${live_run[@]}" DISABLE_MMDB=1 uv run --no-sync python manage.py setup_dev >"$live_logs/setup_dev.log"'
        )
        idx_cdp_wait = e2e_sh.index('live_wait_ready cdp-api "$cdp_api_pid"')
        self.assertLess(idx_cdp_start, idx_setup_dev)
        self.assertLess(idx_setup_dev, idx_cdp_wait)

        # 4. DISABLE_MMDB=1 is passed ONLY to manage.py setup_dev on every shard (never live_run).
        self.assertNotIn("live_py manage.py setup_dev", e2e_sh)

        # 5. MMDB_FILE_LOCATION remains unconditionally exported in live_run.
        self.assertIn('MMDB_FILE_LOCATION="$root/share/GeoLite2-City.mmdb"', e2e_sh)


class E2EStartupParallelWaterfallTests(unittest.TestCase):
    def test_has_exact_ch_snapshot_and_exact_only_migrate_ch(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "snaps"
            (repo / "infra" / "clickhouse").mkdir(parents=True)
            (repo / "infra" / "clickhouse" / "config.xml").write_text("<clickhouse/>\n", encoding="utf-8")

            ch_cmd = ["clickhouse-client", "--port", "9000"]
            ch_version = "26.9.5.2"
            ch_key = _LMC.compute_ch_key(repo, ch_version)

            def _ver_runner(cmd, **kw):
                argv = list(cmd)
                if "SELECT version()" in argv:
                    return subprocess.CompletedProcess(argv, 0, stdout=f"{ch_version}\n", stderr="")
                raise AssertionError(f"unexpected command: {argv}")

            # 1. Missing snapshot -> False
            self.assertFalse(
                _LP.has_exact_ch_snapshot(
                    repo=repo, snapshot_root=snap_root, ch_cmd=ch_cmd, env={}, runner=_ver_runner
                )
            )

            # 2. Verified exact ch-v3 snapshot -> True (unless ENACT_CH_EXACT_DJANGO_CHECK=1)
            gen_dir = _LMC.publish_generation(
                snap_root / "ch-v1",
                _LMC.CH_FORMAT_PREFIX,
                ch_key,
                "ch26.9",
                {
                    "ddl.json": b'{"database_ddl":"CREATE DATABASE IF NOT EXISTS __ENACT_CH_DB__","statements":[]}',
                    "migrations.json": b'{"applied":[],"applied_jsonl":""}',
                    "seed_rows.json.gz": gzip.compress(b"{}"),
                },
            )
            self.assertTrue(
                _LP.has_exact_ch_snapshot(
                    repo=repo, snapshot_root=snap_root, ch_cmd=ch_cmd, env={}, runner=_ver_runner
                )
            )
            self.assertFalse(
                _LP.has_exact_ch_snapshot(
                    repo=repo,
                    snapshot_root=snap_root,
                    ch_cmd=ch_cmd,
                    env={"ENACT_CH_EXACT_DJANGO_CHECK": "1"},
                    runner=_ver_runner,
                )
            )

            # 3. Corrupt snapshot -> False
            (gen_dir / "ddl.json").write_bytes(b"CORRUPT")
            self.assertFalse(
                _LP.has_exact_ch_snapshot(
                    repo=repo, snapshot_root=snap_root, ch_cmd=ch_cmd, env={}, runner=_ver_runner
                )
            )

            # 4. migrate_ch(exact_only=True): exact hit succeeds without Django; miss raises without cold rebuild.
            seen_cmds: list[list[str]] = []

            def _exact_miss_runner(cmd, **kw):
                argv = list(cmd)
                seen_cmds.append(argv)
                if "SELECT version()" in argv:
                    return subprocess.CompletedProcess(argv, 0, stdout=f"{ch_version}\n", stderr="")
                if len(argv) >= 3 and "live_migrate_cache.py" in str(argv[1]):
                    if argv[2] == "ch-key":
                        return subprocess.CompletedProcess(argv, 0, stdout=f"{ch_key}\n", stderr="")
                    if argv[2] == "ch-restore":
                        self.assertIn("--exact-only", argv)
                        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="miss\n")
                raise AssertionError(f"exact_only=True must never run cold fallback cmd: {argv}")

            with self.assertRaises(FileNotFoundError):
                _LP.migrate_ch(
                    repo=repo,
                    snapshot_root=snap_root,
                    ch_cmd=ch_cmd,
                    ch_db="posthog_e2e_1",
                    live_worker="e2e_1",
                    logs_dir=tmp / "logs",
                    exact_only=True,
                    env={"CLICKHOUSE_HTTP_PORT": "8123", "KAFKA_HOSTS": "127.0.0.1:9092"},
                    runner=_exact_miss_runner,
                )
            self.assertFalse(any("manage.py" in " ".join(c) for c in seen_cmds))

    def test_run_e2e_tests_parallel_waterfall_and_footprint_invariants(self) -> None:
        e2e_sh = (_SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")

        # 1. collectstatic_env is still snapshotted BEFORE live_record.
        self.assertLess(e2e_sh.index('collectstatic_env=("${live_run[@]}")'), e2e_sh.index("\nlive_record\n"))

        # 2. Phase 1 tracks async geoip, topics, and exact-only ch-restore in live_pids.
        self.assertIn('live_track_pid geoip "$mmdb_pid"', e2e_sh)
        self.assertIn('live_track_pid kafka-topics "$topics_pid"', e2e_sh)
        self.assertIn('live_track_pid live-ch-exact "$ch_exact_pid"', e2e_sh)

        # 3. PersonHog Wave 1 launches replica, leader, and identity async before waiting any of them.
        idx_ph_rep = e2e_sh.index("live_start_async personhog-replica")
        idx_ph_lead = e2e_sh.index("live_start_async personhog-leader")
        idx_ph_id = e2e_sh.index("live_start_async personhog-identity")
        idx_ph_wait = e2e_sh.index('live_wait_ready personhog-replica "$ph_replica_pid"')
        self.assertLess(idx_ph_rep, idx_ph_wait)
        self.assertLess(idx_ph_lead, idx_ph_wait)
        self.assertLess(idx_ph_id, idx_ph_wait)

        # 4. capture, ingestion-*, and proxy start BEFORE collectstatic join and setup_dev,
        #    and are awaited AFTER setup_dev completes.
        idx_cap_start = e2e_sh.index('e2e_capture_async capture "$capture_port"')
        idx_ing_start = e2e_sh.index("live_start_async ingestion-analytics-processor")
        idx_proxy_start = e2e_sh.index("live_start_async proxy")
        idx_cs_wait = e2e_sh.index('wait "$collectstatic_pid"')
        idx_setup_dev = e2e_sh.index("setup_dev_t0=$SECONDS")
        idx_cap_wait = e2e_sh.index('live_wait_ready capture "$capture_pid"')
        idx_ing_wait = e2e_sh.index('live_wait_ready ingestion-analytics-processor "$ingestion_pid"')
        self.assertLess(idx_cap_start, idx_cs_wait)
        self.assertLess(idx_ing_start, idx_cs_wait)
        self.assertLess(idx_proxy_start, idx_cs_wait)
        self.assertLess(idx_cs_wait, idx_setup_dev)
        self.assertLess(idx_setup_dev, idx_cap_wait)
        self.assertLess(idx_setup_dev, idx_ing_wait)

        # 5. Per-phase timing instrumentation is emitted for benchmarking (setup_dev isolated from cdp-api wait).
        for label in ("phase1_pg_topics_geoip=", "personhog=", "collectstatic_wait=", "setup_dev=", "services_wait="):
            self.assertIn(label, e2e_sh)

    def test_live_stop_cleans_up_all_parallel_children_on_failed_start(self) -> None:
        """Real bash teardown test: a failed parallel startup must kill every tracked child with zero orphans."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            pid_file = tmp / "spawned.pids"
            logs_dir = tmp / "logs"
            logs_dir.mkdir()
            script = (
                f'set -euo pipefail\n'
                f'source "{_SCRIPTS / "live_posthog.sh"}"\n'
                f'live_logs="{logs_dir}"\n'
                f'trap live_stop EXIT\n'
                # Spawn 2 long-lived async services + 1 tracked background task, plus 1 short task that finishes and untracks.
                f'live_start_async fake-capture sleep 60\n'
                f'echo "$LIVE_LAST_PID" >> "{pid_file}"\n'
                f'live_start_async fake-ingestion sleep 60\n'
                f'echo "$LIVE_LAST_PID" >> "{pid_file}"\n'
                f'sleep 60 &\n'
                f'bg_pid=$!\n'
                f'live_track_pid fake-ch-exact "$bg_pid"\n'
                f'echo "$bg_pid" >> "{pid_file}"\n'
                f'true &\n'
                f'done_pid=$!\n'
                f'live_track_pid fake-done "$done_pid"\n'
                f'wait "$done_pid"\n'
                f'live_untrack_pid "$done_pid"\n'
                # Verify live_untrack_pid kept the 3 active PIDs intact.
                f'[ "${{#live_pids[@]}}" -eq 3 ] || {{ echo "unexpected live_pids count: ${{#live_pids[@]}}" >&2; exit 99; }}\n'
                # Simulate a failed parallel step triggering trap live_stop EXIT.
                f'exit 17\n'
            )
            t0 = time.monotonic()
            proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 17, proc.stderr)
            self.assertLess(elapsed, 5.0, f"live_stop hung on failed parallel start ({elapsed:.2f}s)")

            spawned = [int(line.strip()) for line in pid_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(spawned), 3)
            for pid in spawned:
                with self.assertRaises(ProcessLookupError, msg=f"orphan child PID {pid} survived live_stop"):
                    os.kill(pid, 0)

    def test_live_stop_and_cancel_reap_nested_child_of_child_and_preserve_exit_code(self) -> None:
        """Both early live_cancel_pid and EXIT live_stop must kill wrapper + child + grandchild,
        preserve original exit code, and never signal the caller's own process group."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            logs_dir = tmp / "logs"
            logs_dir.mkdir()

            # Case A: EXIT trap (`live_stop`) with a tracked bash background function that spawns
            # a child shell which spawns a grandchild `sleep 60` and signals readiness.
            ready_a = tmp / "ready_a"
            ready_svc = tmp / "ready_svc"
            pids_a = tmp / "pids_a"
            sentinel_pid_file = tmp / "sentinel_a.pid"
            script_a = (
                f'set -euo pipefail\n'
                f'source "{_SCRIPTS / "live_posthog.sh"}"\n'
                f'live_logs="{logs_dir}"\n'
                f'trap live_stop EXIT\n'
                # Untracked sibling in caller PGID (detached from captured pipes) to prove live_stop never signals caller's PGID.
                f'sleep 30 >/dev/null 2>&1 </dev/null &\n'
                f'sentinel_pid=$!\n'
                f'echo "$sentinel_pid" > "{sentinel_pid_file}"\n'
                # Tracked bash background function spawning a child -> grandchild (exact codex repro).
                f'nested_wrapper() {{\n'
                f'  bash -c \'sleep 60 & gpid=$!; echo "$$" >> "{pids_a}"; echo "$gpid" >> "{pids_a}"; touch "{ready_a}"; wait "$gpid"\'\n'
                f'}}\n'
                f'nested_wrapper &\n'
                f'wpid=$!\n'
                f'live_track_pid fake-ch-wrapper "$wpid"\n'
                f'echo "$wpid" >> "{pids_a}"\n'
                # Also test live_start_async runs in its own isolated PGID != caller PGID.
                f'live_start_async fake-svc bash -c \'sleep 60 & gpid=$!; echo "$gpid" >> "{pids_a}"; touch "{ready_svc}"; wait "$gpid"\'\n'
                f'svc_pid="$LIVE_LAST_PID"\n'
                f'echo "$svc_pid" >> "{pids_a}"\n'
                f'for _ in $(seq 1 100); do [ -f "{ready_a}" ] && [ -f "{ready_svc}" ] && break; sleep 0.05; done\n'
                f'[ -f "{ready_a}" ] && [ -f "{ready_svc}" ] || {{ echo "grandchildren never became ready" >&2; exit 97; }}\n'
                f'caller_pgid="$(ps -o pgid= -p "$$" | tr -d " ")"\n'
                f'svc_pgid="$(ps -o pgid= -p "$svc_pid" | tr -d " ")"\n'
                f'[ "$svc_pgid" = "$svc_pid" ] && [ "$svc_pgid" != "$caller_pgid" ] || {{ echo "svc not isolated: $svc_pgid vs $caller_pgid" >&2; exit 98; }}\n'
                f'exit 42\n'
            )
            t0 = time.monotonic()
            proc_a = subprocess.run(["bash", "-c", script_a], capture_output=True, text=True, check=False)
            elapsed_a = time.monotonic() - t0
            sentinel_pid = int(sentinel_pid_file.read_text(encoding="utf-8").strip())
            try:
                self.assertEqual(proc_a.returncode, 42, proc_a.stderr)
                self.assertLess(elapsed_a, 5.0, f"live_stop hung ({elapsed_a:.2f}s)")
                # Sibling in caller's PGID MUST still be alive (caller PGID was never targeted!).
                os.kill(sentinel_pid, 0)
                tracked_a = [int(x) for x in pids_a.read_text(encoding="utf-8").splitlines() if x.strip()]
                self.assertGreaterEqual(len(tracked_a), 5)
                for pid in tracked_a:
                    with self.assertRaises(ProcessLookupError, msg=f"descendant PID {pid} survived live_stop"):
                        os.kill(pid, 0)
            finally:
                try:
                    os.kill(sentinel_pid, 9)
                except ProcessLookupError:
                    pass

            # Case B: Early failure cancellation (`live_cancel_pid`) preserving original error code 37.
            ready_b = tmp / "ready_b"
            pids_b = tmp / "pids_b"
            script_b = (
                f'set -euo pipefail\n'
                f'source "{_SCRIPTS / "live_posthog.sh"}"\n'
                f'live_logs="{logs_dir}"\n'
                f'trap live_stop EXIT\n'
                f'ch_wrapper() {{\n'
                f'  bash -c \'sleep 60 & gpid=$!; echo "$$" >> "{pids_b}"; echo "$gpid" >> "{pids_b}"; touch "{ready_b}"; wait "$gpid"\'\n'
                f'}}\n'
                f'ch_wrapper &\n'
                f'ch_pid=$!\n'
                f'live_track_pid live-ch-exact "$ch_pid"\n'
                f'echo "$ch_pid" >> "{pids_b}"\n'
                f'for _ in $(seq 1 100); do [ -f "{ready_b}" ] && break; sleep 0.05; done\n'
                f'[ -f "{ready_b}" ] || {{ echo "ch grandchild never became ready" >&2; exit 97; }}\n'
                # Simulate PG failing with exit 37 -> cancel CH descendant tree and exit 37.
                f'pg_rc=37\n'
                f'live_cancel_pid "$ch_pid"\n'
                f'[ "${{#live_pids[@]}}" -eq 0 ] || {{ echo "ch_pid not untracked" >&2; exit 96; }}\n'
                f'exit "$pg_rc"\n'
            )
            t0 = time.monotonic()
            proc_b = subprocess.run(["bash", "-c", script_b], capture_output=True, text=True, check=False)
            elapsed_b = time.monotonic() - t0
            self.assertEqual(proc_b.returncode, 37, proc_b.stderr)
            self.assertLess(elapsed_b, 5.0, f"live_cancel_pid hung ({elapsed_b:.2f}s)")
            tracked_b = [int(x) for x in pids_b.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertEqual(len(tracked_b), 3)
            for pid in tracked_b:
                with self.assertRaises(ProcessLookupError, msg=f"descendant PID {pid} survived live_cancel_pid"):
                    os.kill(pid, 0)


    def test_run_e2e_tests_emits_per_phase_timestamps(self) -> None:
        script = (_SCRIPTS / "run_e2e_tests.sh").read_text(encoding="utf-8")
        for marker in (
            "phase=live_setup_done",
            "phase=phase1_done",
            "phase=collectstatic_launch",
            "phase=personhog_ready",
            "phase=services_launch",
            "phase=collectstatic_done",
            "collectstatic_total=",
            "phase=setup_dev_done",
            "phase=services_ready",
            "phase=e2e_app_start",
            "phase=web_ready",
            "phase=playwright_invoke",
        ):
            self.assertIn(marker, script, f"missing startup phase timestamp marker {marker}")


if __name__ == "__main__":
    unittest.main()

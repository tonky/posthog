"""Tests for ENVE_SERVICE_{CLICKHOUSE,KAFKA}_PORT gating in test_databases.sh and pytest_snapshot_worker.py."""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

OVERLAY = Path(__file__).resolve().parents[3]
SCRIPTS = OVERLAY / "showcase" / "scripts"
PLUGINS = OVERLAY / "showcase" / "pytest_plugins"


class ServicePruningGatingTest(unittest.TestCase):
    def _run_prepare(
        self,
        *,
        ch_port: str | None,
        kafka_port: str | None,
        ch_tcp_port: str = "9000",
    ) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            log = root / "calls.log"
            log.write_text("", encoding="utf-8")

            # Stub clickhouse-client to record invocations.
            ch_stub = bin_dir / "clickhouse-client"
            ch_stub.write_text(f'#!/usr/bin/env bash\necho "ch:$*" >> "{log}"\n', encoding="utf-8")
            ch_stub.chmod(ch_stub.stat().st_mode | stat.S_IXUSR)

            # Stub .venv/bin/python to record create_test_kafka_topics.py invocations.
            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            py_stub = venv_bin / "python"
            py_stub.write_text(f'#!/usr/bin/env bash\necho "py:$*" >> "{log}"\n', encoding="utf-8")
            py_stub.chmod(py_stub.stat().st_mode | stat.S_IXUSR)

            scripts_dir = root / "showcase" / "scripts"
            scripts_dir.mkdir(parents=True)
            (scripts_dir / "create_test_kafka_topics.py").write_text("", encoding="utf-8")

            script = f"""
set -euo pipefail
source "{SCRIPTS / 'snapshot_root.sh'}"
source "{SCRIPTS / 'test_databases.sh'}"
# Stub Postgres helpers so we isolate ClickHouse + Kafka gating.
pg() {{ echo "pg:$*" >> "{log}"; }}
product_databases() {{ :; }}
fresh_django_clone() {{ echo "clone_django:$1" >> "{log}"; }}
clone_database() {{ echo "clone_db:$1:$2" >> "{log}"; }}
with_templates() {{ "$@"; }}
prepare_worker_databases base_test_shard1
"""
            env = {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "HOME": str(root),
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "posthog",
                "REDIS_HOST": "127.0.0.1",
                "REDIS_PORT": "6379",
                "CLICKHOUSE_TCP_PORT": ch_tcp_port,
                "KAFKA_HOSTS": f"127.0.0.1:{kafka_port or ''}",
                "ENACT_COMPONENT": "base",
            }
            if ch_port is not None:
                env["ENVE_SERVICE_CLICKHOUSE_PORT"] = ch_port
            if kafka_port is not None:
                env["ENVE_SERVICE_KAFKA_PORT"] = kafka_port

            res = subprocess.run(
                ["bash", "-c", script],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, msg=f"stderr:\n{res.stderr}")
            return [line for line in log.read_text(encoding="utf-8").splitlines() if line]

    def test_unset_service_ports_skip_clickhouse_and_kafka(self) -> None:
        calls = self._run_prepare(ch_port=None, kafka_port=None)
        self.assertTrue(any(c.startswith("clone_django:") for c in calls), calls)
        self.assertFalse(any(c.startswith("ch:") for c in calls), f"unexpected clickhouse-client call: {calls}")
        self.assertFalse(any(c.startswith("py:") for c in calls), f"unexpected kafka topic call: {calls}")

    def test_set_service_ports_run_clickhouse_and_kafka(self) -> None:
        with socket.socket() as ch_sock, socket.socket() as kafka_sock:
            ch_sock.bind(("127.0.0.1", 0))
            ch_sock.listen(1)
            kafka_sock.bind(("127.0.0.1", 0))
            kafka_sock.listen(1)
            ch_tcp = str(ch_sock.getsockname()[1])
            kafka_p = str(kafka_sock.getsockname()[1])
            calls = self._run_prepare(ch_port="8123", kafka_port=kafka_p, ch_tcp_port=ch_tcp)
        ch_calls = [c for c in calls if c.startswith("ch:")]
        py_calls = [c for c in calls if c.startswith("py:")]
        self.assertEqual(len(ch_calls), 2, f"expected DROP + CREATE ClickHouse DB calls, got {ch_calls}")
        self.assertTrue(any("DROP DATABASE IF EXISTS posthog_test_base_test_shard1" in c for c in ch_calls))
        self.assertTrue(any("CREATE DATABASE IF NOT EXISTS posthog_test_base_test_shard1" in c for c in ch_calls))
        self.assertEqual(len(py_calls), 1, f"expected 1 create_test_kafka_topics.py call, got {py_calls}")
        self.assertIn("create_test_kafka_topics.py --worker base_test_shard1", py_calls[0])

    def test_set_but_closed_service_ports_skip_clickhouse_and_kafka(self) -> None:
        # Allocate and immediately close ephemeral ports so nothing is listening (simulating
        # enve's static ENVE_SERVICE_*_PORT exports when enact service-reach pruned the service).
        with socket.socket() as s1, socket.socket() as s2:
            s1.bind(("127.0.0.1", 0))
            s2.bind(("127.0.0.1", 0))
            closed_ch = str(s1.getsockname()[1])
            closed_kafka = str(s2.getsockname()[1])
        calls = self._run_prepare(ch_port="8123", kafka_port=closed_kafka, ch_tcp_port=closed_ch)
        self.assertTrue(any(c.startswith("clone_django:") for c in calls), calls)
        self.assertFalse(any(c.startswith("ch:") for c in calls), f"unexpected clickhouse-client call: {calls}")
        self.assertFalse(any(c.startswith("py:") for c in calls), f"unexpected kafka topic call: {calls}")

    def test_pytest_snapshot_worker_skips_clickhouse_sync_when_port_unset(self) -> None:
        sys.path.insert(0, str(PLUGINS))
        try:
            import pytest_snapshot_worker as psw  # type: ignore[import-not-found]
        finally:
            sys.path.remove(str(PLUGINS))

        with mock.patch.dict(os.environ, {"CLICKHOUSE_DATABASE": "posthog_test_s1"}, clear=False):
            os.environ.pop("ENVE_SERVICE_CLICKHOUSE_PORT", None)
            with mock.patch.object(psw, "_clickhouse_baseline_path", side_effect=AssertionError("should not run")):
                psw._sync_materialized_columns_via_django("start")
                psw._sync_materialized_columns_via_django("finish")
            self.assertEqual(psw.cleanup_clickhouse_via_cli("posthog_test_s1", "/nonexistent"), 0)

    def test_pytest_snapshot_worker_skips_clickhouse_sync_when_port_closed(self) -> None:
        sys.path.insert(0, str(PLUGINS))
        try:
            import pytest_snapshot_worker as psw  # type: ignore[import-not-found]
        finally:
            sys.path.remove(str(PLUGINS))

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed_ch = str(s.getsockname()[1])
        with mock.patch.dict(
            os.environ,
            {
                "CLICKHOUSE_DATABASE": "posthog_test_s1",
                "ENVE_SERVICE_CLICKHOUSE_PORT": "8123",
                "CLICKHOUSE_TCP_PORT": closed_ch,
            },
            clear=False,
        ):
            with mock.patch.object(psw, "_clickhouse_baseline_path", side_effect=AssertionError("should not run")):
                psw._sync_materialized_columns_via_django("start")
                psw._sync_materialized_columns_via_django("finish")
            self.assertEqual(psw.cleanup_clickhouse_via_cli("posthog_test_s1", "/nonexistent"), 0)


if __name__ == "__main__":
    unittest.main()

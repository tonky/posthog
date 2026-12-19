"""`prepare_xdist_worker_databases` Kafka and ClickHouse gating in test_databases.sh.

Run: `python3 -m unittest showcase/scripts/tests/test_xdist_clickhouse_prep.py`.
"""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]


def _listener(stack: ExitStack) -> str:
    sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return str(sock.getsockname()[1])


def _closed_port() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


class XdistClickhousePrepTest(unittest.TestCase):
    def _prepare(self, *, component: str, launched: str, kafka: str | None) -> tuple[int, list[str], str]:
        """Runs the prep for 2 workers; `kafka` is "ready", "refused" or None (not launched)."""
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            log = root / "calls.log"
            log.write_text("", encoding="utf-8")
            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            python = venv_bin / "python"
            python.write_text(f'#!/usr/bin/env bash\necho "py:$*" >> "{log}"\n', encoding="utf-8")
            python.chmod(python.stat().st_mode | stat.S_IXUSR)
            (root / "manage.py").write_text("", encoding="utf-8")
            topics = root / "showcase" / "scripts" / "create_test_kafka_topics.py"
            topics.parent.mkdir(parents=True)
            topics.write_text("", encoding="utf-8")

            ch_port = _listener(stack)
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(root),
                "REDIS_HOST": "127.0.0.1",
                "REDIS_PORT": "6379",
                "ENVE_SERVICE_CLICKHOUSE_PORT": ch_port,
                "CLICKHOUSE_TCP_PORT": ch_port,
                "ENACT_COMPONENT": component,
                "ENACT_LAUNCHED_SERVICES": launched,
            }
            if kafka is not None:
                port = _listener(stack) if kafka == "ready" else _closed_port()
                env["ENVE_SERVICE_KAFKA_PORT"] = port
                env["KAFKA_HOSTS"] = f"127.0.0.1:{port}"

            script = f"""
set -euo pipefail
source "{SCRIPTS / 'snapshot_root.sh'}"
source "{SCRIPTS / 'test_databases.sh'}"
with_templates() {{ "$@"; }}
clone_xdist_worker_databases() {{ :; }}
export_worker_database() {{ :; }}
prepare_xdist_worker_databases base_test_shard1 2
"""
            res = subprocess.run(
                ["bash", "-c", script], cwd=root, env=env, capture_output=True, text=True, check=False
            )
            calls = sorted(line for line in log.read_text(encoding="utf-8").splitlines() if line)
            return res.returncode, calls, res.stderr

    def test_launched_ready_kafka_creates_topics_and_clickhouse_schema(self) -> None:
        rc, calls, err = self._prepare(component="base_api", launched="clickhouse,kafka,postgres", kafka="ready")
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            calls,
            [
                "py:manage.py setup_test_environment --only-clickhouse",
                "py:manage.py setup_test_environment --only-clickhouse",
                "py:showcase/scripts/create_test_kafka_topics.py --worker gw0",
                "py:showcase/scripts/create_test_kafka_topics.py --worker gw1",
            ],
        )

    def test_launched_kafka_refusing_connections_fails_before_any_prep(self) -> None:
        rc, calls, err = self._prepare(component="base_api", launched="clickhouse,kafka,postgres", kafka="refused")
        self.assertNotEqual(rc, 0)
        self.assertIn("refuses connections", err)
        self.assertEqual(calls, [])

    def test_unlaunched_kafka_keeps_clickhouse_schema_prep(self) -> None:
        rc, calls, err = self._prepare(component="base_api", launched="clickhouse,postgres", kafka=None)
        self.assertEqual(rc, 0, err)
        self.assertEqual(calls, ["py:manage.py setup_test_environment --only-clickhouse"] * 2)

    def test_dagster_leaves_clickhouse_schema_to_its_conftest(self) -> None:
        rc, calls, err = self._prepare(component="dagster", launched="clickhouse,postgres", kafka=None)
        self.assertEqual(rc, 0, err)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

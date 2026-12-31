"""Unit tests for .enact/e2e/profile_setup_dev.py (Board 329)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_OVERLAY = Path(__file__).resolve().parents[3]
_PROFILE_PY = _OVERLAY / ".enact" / "e2e" / "profile_setup_dev.py"


def _load_profile_mod():
    spec = importlib.util.spec_from_file_location("profile_setup_dev_test", _PROFILE_PY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["profile_setup_dev_test"] = mod
    spec.loader.exec_module(mod)
    return mod


_PROF = _load_profile_mod()


def _parse_kv(line: str) -> dict[str, str]:
    assert line.startswith("[setup_dev_profile] "), line
    return dict(re.findall(r"([a-z0-9_]+)=([^\s]+)", line))


def _make_stub_modules(*, raise_in_demo: bool = False):
    seen: dict[str, object] = {}

    ch_exec = types.ModuleType("posthog.clickhouse.client.execute")

    def sync_execute(query: str, params=None):
        seen.setdefault("ch_queries", []).append(query)  # type: ignore[union-attr]
        return []

    ch_exec.sync_execute = sync_execute  # type: ignore[attr-defined]

    ch_pkg = types.ModuleType("posthog.clickhouse.client")
    ch_pkg.sync_execute = sync_execute  # type: ignore[attr-defined]

    kafka_client = types.ModuleType("posthog.kafka_client.client")

    class ProduceResult:
        def get(self, timeout=None):
            return None

    class _KafkaProducer:
        def produce(self, topic, data, **kw):
            return ProduceResult()

        def flush(self, timeout=None):
            return 0

    kafka_client.ProduceResult = ProduceResult  # type: ignore[attr-defined]
    kafka_client._KafkaProducer = _KafkaProducer  # type: ignore[attr-defined]

    setup_dev_mod = types.ModuleType("posthog.management.commands.setup_dev")

    class _FakeTx:
        @staticmethod
        @contextlib.contextmanager
        def atomic():
            yield

    def create_demo_data(team):
        ch_pkg.sync_execute("SELECT 1")
        ch_exec.sync_execute("SELECT 2")
        prod = _KafkaProducer()
        res = prod.produce("events", {"ok": True})
        res.get(timeout=1.0)
        prod.flush(timeout=1.0)
        if raise_in_demo:
            raise RuntimeError("boom in demo")

    setup_dev_mod.transaction = _FakeTx()  # type: ignore[attr-defined]
    setup_dev_mod.create_demo_data = create_demo_data  # type: ignore[attr-defined]

    class FakeCommand:
        __module__ = setup_dev_mod.__name__

        def handle(self, *args, **options):
            seen["args"] = args
            seen["options"] = options
            with setup_dev_mod.transaction.atomic():
                if not options.get("no_data"):
                    setup_dev_mod.create_demo_data("team")

    dj = types.ModuleType("django")
    dj_core = types.ModuleType("django.core")
    dj_mgmt = types.ModuleType("django.core.management")

    def load_command_class(app_name: str, name: str):
        assert name == "setup_dev"
        return FakeCommand()

    def execute_from_command_line(argv: list[str]):
        seen["argv"] = list(argv)
        cmd = dj_mgmt.load_command_class("posthog", "setup_dev")
        cmd.handle(no_data="--no-data" in argv)

    dj_mgmt.load_command_class = load_command_class  # type: ignore[attr-defined]
    dj_mgmt.execute_from_command_line = execute_from_command_line  # type: ignore[attr-defined]

    modules = {
        "django": dj,
        "django.core": dj_core,
        "django.core.management": dj_mgmt,
        "posthog.clickhouse.client": ch_pkg,
        "posthog.clickhouse.client.execute": ch_exec,
        "posthog.kafka_client.client": kafka_client,
        "posthog.management.commands.setup_dev": setup_dev_mod,
    }
    return modules, seen


class SetupDevProfileTests(unittest.TestCase):
    def test_emits_monotonic_timestamps_cpu_and_io_counts_and_forwards_args(self) -> None:
        modules, seen = _make_stub_modules()
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf):
            rc = _PROF.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["argv"], ["manage.py", "setup_dev"])
        kv = _parse_kv(buf.getvalue().strip())
        self.assertEqual(kv["status"], "ok")
        t_entry = float(kv["ts_entry_s"])
        t_before = float(kv["ts_before_demo_s"])
        t_after = float(kv["ts_after_demo_s"])
        t_after_tx = float(kv["ts_after_tx_s"])
        elapsed = float(kv["elapsed_s"])
        self.assertTrue(0.0 <= t_entry <= t_before <= t_after <= t_after_tx <= elapsed, kv)
        self.assertGreaterEqual(float(kv["cpu_s"]), 0.0)
        self.assertEqual(kv["ch_calls"], "2")
        self.assertEqual(kv["kafka_produce_calls"], "1")
        self.assertEqual(kv["kafka_flush_calls"], "1")
        self.assertEqual(kv["kafka_wait_calls"], "1")

        # Forwarding --no-data skips create_demo_data cleanly.
        buf2 = io.StringIO()
        with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf2):
            rc2 = _PROF.main(["--no-data"])
        self.assertEqual(rc2, 0)
        self.assertEqual(seen["argv"], ["manage.py", "setup_dev", "--no-data"])
        kv2 = _parse_kv(buf2.getvalue().strip())
        self.assertEqual(kv2["status"], "ok")
        self.assertEqual(kv2["ts_before_demo_s"], "-")
        self.assertEqual(kv2["ch_calls"], "0")

    def test_exception_emits_status_err_and_reraises(self) -> None:
        modules, _ = _make_stub_modules(raise_in_demo=True)
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf):
            with self.assertRaisesRegex(RuntimeError, "boom in demo"):
                _PROF.main([])
        kv = _parse_kv(buf.getvalue().strip())
        self.assertEqual(kv["status"], "err")
        self.assertNotEqual(kv["ts_before_demo_s"], "-")
        self.assertNotEqual(kv["ts_after_demo_s"], "-")
        self.assertNotEqual(kv["ts_after_tx_s"], "-")


if __name__ == "__main__":
    unittest.main()

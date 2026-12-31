"""Unit tests for .enact/e2e/profile_setup_dev.py and Granian log cap (Board 329)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_OVERLAY = Path(__file__).resolve().parents[3]
_PROFILE_PY = _OVERLAY / ".enact" / "e2e" / "profile_setup_dev.py"
_LIVE_SH = _OVERLAY / "showcase" / "scripts" / "live_posthog.sh"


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


def _make_stub_modules(*, raise_in_demo: bool = False, manage_exit_code: int | None = None):
    seen: dict[str, object] = {}

    # ClickHouse driver below posthog.clickhouse.client.sync_execute.
    ch_driver = types.ModuleType("clickhouse_driver")

    class Client:
        def execute(self, query: str, params=None):
            seen.setdefault("ch_queries", []).append(query)  # type: ignore[union-attr]
            return []

    ch_driver.Client = Client  # type: ignore[attr-defined]

    ch_pkg = types.ModuleType("posthog.clickhouse.client")
    _prebound_client = Client()

    def sync_execute(query: str, params=None):
        return _prebound_client.execute(query, params)

    ch_pkg.sync_execute = sync_execute  # type: ignore[attr-defined]
    # Simulate a module that bound sync_execute at import time BEFORE load_command_class ran.
    bound_sync_execute = ch_pkg.sync_execute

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

    class _FakeAtomic:
        def __init__(self, using=None):
            self.using = using

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __call__(self, fn):
            def wrapped(*args, **kwargs):
                with self:
                    return fn(*args, **kwargs)

            return wrapped

    class _FakeTx:
        @staticmethod
        def atomic(using=None):
            if callable(using):
                return _FakeAtomic()(using)
            return _FakeAtomic(using=using)

    def create_demo_data(team):
        # Calls the pre-bound sync_execute captured before load_command_class ran.
        bound_sync_execute("SELECT 1")
        bound_sync_execute("SELECT 2")
        prod = _KafkaProducer()
        res = prod.produce("events", {"ok": True})
        res.get(timeout=1.0)
        prod.flush(timeout=1.0)

        # Exercise bare @transaction.atomic (0-arg, 2-arg, method), @atomic(), and with atomic().
        @setup_dev_mod.transaction.atomic
        def zero_arg():
            return 7

        @setup_dev_mod.transaction.atomic
        def two_arg(a, b):
            return a + b

        class Holder:
            @setup_dev_mod.transaction.atomic
            def method(self, a, b):
                return a * b

        @setup_dev_mod.transaction.atomic()
        def called_decorator(x):
            return x + 1

        assert zero_arg() == 7
        assert two_arg(2, 3) == 5
        assert Holder().method(3, 4) == 12
        assert called_decorator(4) == 5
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
        if manage_exit_code is not None:
            raise SystemExit(manage_exit_code)

    dj_mgmt.load_command_class = load_command_class  # type: ignore[attr-defined]
    dj_mgmt.execute_from_command_line = execute_from_command_line  # type: ignore[attr-defined]

    modules = {
        "django": dj,
        "django.core": dj_core,
        "django.core.management": dj_mgmt,
        "clickhouse_driver": ch_driver,
        "posthog.clickhouse.client": ch_pkg,
        "posthog.kafka_client.client": kafka_client,
        "posthog.management.commands.setup_dev": setup_dev_mod,
    }
    return modules, seen


def _write_temp_manage_py(directory: Path) -> Path:
    manage = directory / "manage.py"
    manage.write_text(
        "import sys\n"
        "from django.core.management import execute_from_command_line\n"
        "if __name__ == '__main__':\n"
        "    execute_from_command_line(sys.argv)\n",
        encoding="utf-8",
    )
    return manage


class SetupDevProfileTests(unittest.TestCase):
    def test_delegates_to_manage_py_restores_argv_and_counts_driver_and_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            manage = _write_temp_manage_py(Path(d))
            modules, seen = _make_stub_modules()
            orig_argv = sys.argv[:]
            buf = io.StringIO()
            with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf):
                rc = _PROF.main([], manage_py=manage)
            self.assertEqual(rc, 0)
            self.assertEqual(sys.argv, orig_argv)
            self.assertEqual(seen["argv"], [str(manage.resolve()), "setup_dev"])
            kv = _parse_kv(buf.getvalue().strip())
            self.assertEqual(kv["status"], "ok")
            t_load_s = float(kv["ts_load_start_s"])
            t_load_e = float(kv["ts_load_end_s"])
            t_entry = float(kv["ts_entry_s"])
            t_before = float(kv["ts_before_demo_s"])
            t_after = float(kv["ts_after_demo_s"])
            t_after_tx = float(kv["ts_after_tx_s"])
            elapsed = float(kv["elapsed_s"])
            self.assertTrue(0.0 <= t_load_s <= t_load_e <= t_entry <= t_before <= t_after <= t_after_tx <= elapsed, kv)
            self.assertGreaterEqual(float(kv["django_setup_s"]), 0.0)
            self.assertGreaterEqual(float(kv["cmd_load_s"]), 0.0)
            self.assertGreaterEqual(float(kv["sys_checks_s"]), 0.0)
            self.assertEqual(kv["ch_calls"], "2")
            self.assertEqual(kv["kafka_produce_calls"], "1")
            self.assertEqual(kv["kafka_flush_calls"], "1")
            self.assertEqual(kv["kafka_wait_calls"], "1")

            # Forwarding --no-data skips create_demo_data cleanly.
            buf2 = io.StringIO()
            with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf2):
                rc2 = _PROF.main(["--no-data"], manage_py=manage)
            self.assertEqual(rc2, 0)
            self.assertEqual(seen["argv"], [str(manage.resolve()), "setup_dev", "--no-data"])
            kv2 = _parse_kv(buf2.getvalue().strip())
            self.assertEqual(kv2["status"], "ok")
            self.assertEqual(kv2["ts_before_demo_s"], "-")
            self.assertEqual(kv2["ch_calls"], "0")

    def test_system_exit_codes_and_exception_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            manage = _write_temp_manage_py(Path(d))

            # SystemExit(0) -> ok / rc 0
            m0, _ = _make_stub_modules(manage_exit_code=0)
            buf0 = io.StringIO()
            with mock.patch.dict(sys.modules, m0), contextlib.redirect_stderr(buf0):
                self.assertEqual(_PROF.main([], manage_py=manage), 0)
            self.assertEqual(_parse_kv(buf0.getvalue().strip())["status"], "ok")

            # SystemExit(2) -> err / rc 2
            m2, _ = _make_stub_modules(manage_exit_code=2)
            buf2 = io.StringIO()
            with mock.patch.dict(sys.modules, m2), contextlib.redirect_stderr(buf2):
                self.assertEqual(_PROF.main([], manage_py=manage), 2)
            self.assertEqual(_parse_kv(buf2.getvalue().strip())["status"], "err")

            # RuntimeError in create_demo_data -> err + reraise
            me, _ = _make_stub_modules(raise_in_demo=True)
            bufe = io.StringIO()
            with mock.patch.dict(sys.modules, me), contextlib.redirect_stderr(bufe):
                with self.assertRaisesRegex(RuntimeError, "boom in demo"):
                    _PROF.main([], manage_py=manage)
            kv = _parse_kv(bufe.getvalue().strip())
            self.assertEqual(kv["status"], "err")
            self.assertNotEqual(kv["ts_before_demo_s"], "-")
            self.assertNotEqual(kv["ts_after_demo_s"], "-")
            self.assertNotEqual(kv["ts_after_tx_s"], "-")

    def test_pyc_missing_counts_separate_repo_and_site_packages(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "repo"
            site = root / "venv" / "lib" / "python3.14" / "site-packages"
            repo.mkdir(parents=True)
            site.mkdir(parents=True)

            repo_cold = repo / "_prof_repo_cold.py"
            repo_warm = repo / "_prof_repo_warm.py"
            site_cold = site / "_prof_site_cold.py"
            site_warm = site / "_prof_site_warm.py"
            for p in (repo_cold, repo_warm, site_cold, site_warm):
                p.write_text("X = 1\n", encoding="utf-8")
            py_compile.compile(str(repo_warm), doraise=True)
            py_compile.compile(str(site_warm), doraise=True)

            manage = repo / "manage.py"
            manage.write_text(
                "import sys, _prof_repo_cold, _prof_repo_warm, _prof_site_cold, _prof_site_warm\n"
                "from django.core.management import execute_from_command_line\n"
                "if __name__ == '__main__':\n"
                "    execute_from_command_line(sys.argv)\n",
                encoding="utf-8",
            )
            modules, _ = _make_stub_modules()
            buf = io.StringIO()
            old_path = sys.path[:]
            sys.path.insert(0, str(site))
            try:
                with mock.patch.dict(sys.modules, modules), contextlib.redirect_stderr(buf):
                    rc = _PROF.main([], manage_py=manage)
            finally:
                sys.path[:] = old_path
                for name in ("_prof_repo_cold", "_prof_repo_warm", "_prof_site_cold", "_prof_site_warm"):
                    sys.modules.pop(name, None)

            self.assertEqual(rc, 0)
            kv = _parse_kv(buf.getvalue().strip())
            self.assertEqual(int(kv["repo_mods"]), 2, kv)
            self.assertEqual(int(kv["repo_no_pyc"]), 1, kv)
            self.assertEqual(int(kv["site_mods"]), 2, kv)
            self.assertEqual(int(kv["site_no_pyc"]), 1, kv)

    def test_live_stop_caps_green_granian_log_and_keeps_failure_whole(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            logs = tmp / "logs"
            svc_dir = tmp / ".enact" / "state" / "runs" / "run-1" / "services"
            logs.mkdir(parents=True)
            svc_dir.mkdir(parents=True)
            (logs / "setup_dev.log").write_text("seed ok\n", encoding="utf-8")
            head_marker = b"HEADER_START_MARKER\n"
            tail_marker = b"\nTAIL_END_MARKER\n"
            payload = head_marker + (b"X" * (3 * 1024 * 1024)) + tail_marker
            (logs / "server.log").write_bytes(payload)

            for exit_code in (0, 1):
                dst = svc_dir / "e2e-granian-s1.log"
                if dst.exists():
                    dst.unlink()
                script = (
                    f"cd {str(tmp)!r}\n"
                    f"source {str(_LIVE_SH)!r}\n"
                    f"live_logs={str(logs)!r}\n"
                    "live_pids=()\n"
                    "ENACT_SHARD_INDEX=1\n"
                    f"trigger_exit() {{ return {exit_code}; }}\n"
                    "trap live_stop EXIT\n"
                    "trigger_exit\n"
                )
                env = os.environ.copy()
                env["ENACT_SHARD_INDEX"] = "1"
                subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
                out = dst.read_bytes()
                if exit_code == 0:
                    self.assertLess(len(out), 1_200_000)
                    self.assertTrue(out.startswith(head_marker))
                    self.assertTrue(out.endswith(tail_marker))
                    self.assertIn(b"truncated middle of green server.log", out)
                else:
                    self.assertEqual(len(out), len(payload))
                    self.assertEqual(out, payload)
                self.assertEqual((svc_dir / "e2e-setup_dev-s1.log").read_text(encoding="utf-8"), "seed ok\n")


class InstallCompiledModulesTests(unittest.TestCase):
    @staticmethod
    def _load_live_posthog():
        lp_path = _OVERLAY / ".enact" / "e2e" / "live_posthog.py"
        spec = importlib.util.spec_from_file_location("live_posthog_cm_test", lp_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["live_posthog_cm_test"] = mod
        spec.loader.exec_module(mod)
        return mod

    def test_missing_valid_idempotent_and_corrupt_archive(self) -> None:
        lp = self._load_live_posthog()
        sys.path.insert(0, str(_OVERLAY / "showcase" / "scripts"))
        import compiled_modules as cm

        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            # 1. Missing archive logs absent and exits 0.
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                self.assertEqual(lp.main(["install-compiled-modules", "--repo", str(repo)]), 0)
            self.assertIn("e2e_compiled_modules: archive absent", buf.getvalue())

            # 2. Valid packed tar unpacks once, second call is idempotent.
            src = repo / "pkg" / "hello.py"
            src.parent.mkdir(parents=True)
            src.write_text("VALUE = 42\n", encoding="utf-8")
            tpl_dir = repo / cm.TEMPLATES / "key1"
            tpl_dir.mkdir(parents=True)
            cm.pack([Path("pkg/hello.py")], repo, tpl_dir / cm.ARCHIVE_NAME)

            buf2 = io.StringIO()
            with contextlib.redirect_stderr(buf2):
                self.assertEqual(lp.main(["install-compiled-modules", "--repo", str(repo)]), 0)
            self.assertIn("e2e_compiled_modules: unpacked 1 compiled modules in ", buf2.getvalue())
            self.assertTrue((repo / cm.cached_name(Path("pkg/hello.py"))).is_file())

            buf3 = io.StringIO()
            with contextlib.redirect_stderr(buf3):
                self.assertEqual(lp.main(["install-compiled-modules", "--repo", str(repo)]), 0)
            self.assertIn("e2e_compiled_modules: already installed", buf3.getvalue())

            # 3. Corrupt archive skips cleanly and returns 0.
            (repo / ".enact" / "state" / "compiled-modules").unlink()
            (tpl_dir / cm.ARCHIVE_NAME).write_bytes(b"not-a-tar-archive")
            buf4 = io.StringIO()
            with contextlib.redirect_stderr(buf4):
                self.assertEqual(lp.main(["install-compiled-modules", "--repo", str(repo)]), 0)
            self.assertIn("e2e_compiled_modules: skipped (", buf4.getvalue())


if __name__ == "__main__":
    unittest.main()

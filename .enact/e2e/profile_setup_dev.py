#!/usr/bin/env python3
"""Non-invasive timing and CPU profiler wrapper for ``manage.py setup_dev`` (Board 329).

Runs the repository's real ``manage.py`` entry point (preserving ``common/`` on ``sys.path``,
``gc.disable()/freeze()`` around ``django.setup()``, and ClickHouse management-command query
tags) without modifying ``posthog/management/commands/setup_dev.py`` or seed behavior.
Emits a single ``[setup_dev_profile] ...`` line to stderr on both success and failure.
"""

from __future__ import annotations

import functools
import importlib
import importlib.machinery
import importlib.util
import os
import runpy
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _fmt(val: float | None) -> str:
    return "-" if val is None else f"{val:.3f}"


def _diff(end: float | None, start: float | None) -> float | None:
    if end is None or start is None:
        return None
    return max(0.0, end - start)


class _ProfileState:
    def __init__(self, t0: float, c0: float, repo_root: Path) -> None:
        self.t0 = t0
        self.c0 = c0
        self.repo_root = repo_root.resolve()
        self.status = "err"
        self.ts_load_start_s: float | None = None
        self.cpu_load_start: float | None = None
        self.ts_load_end_s: float | None = None
        self.cpu_load_end: float | None = None
        self.ts_entry_s: float | None = None
        self.cpu_entry: float | None = None
        self.ts_before_demo_s: float | None = None
        self.cpu_before_demo: float | None = None
        self.ts_after_demo_s: float | None = None
        self.cpu_after_demo: float | None = None
        self.ts_tx_commit_start_s: float | None = None
        self.ts_after_tx_s: float | None = None
        self.cpu_after_tx: float | None = None
        self.tx_depth = 0
        self.ch_calls = 0
        self.ch_s = 0.0
        self.kafka_produce_calls = 0
        self.kafka_produce_s = 0.0
        self.kafka_flush_calls = 0
        self.kafka_flush_s = 0.0
        self.kafka_wait_calls = 0
        self.kafka_wait_s = 0.0
        self.repo_mods = 0
        self.repo_no_pyc = 0
        self.repo_pyc_written = 0
        self.site_mods = 0
        self.site_no_pyc = 0
        self.site_pyc_written = 0
        self.seen_sources: set[str] = set()
        self._lock = threading.Lock()
        self._tls = threading.local()

    def now_t(self) -> float:
        return time.monotonic() - self.t0

    def now_c(self) -> float:
        return time.process_time() - self.c0

    def classify_path(self, raw_path: str) -> str | None:
        if "site-packages" in raw_path or "dist-packages" in raw_path:
            return "site"
        try:
            resolved = Path(raw_path).resolve()
        except OSError:
            return None
        if ".venv" in resolved.parts:
            return None
        if resolved.is_relative_to(self.repo_root):
            return "repo"
        return None

    def note_source_before_load(self, src: str) -> None:
        if not src.endswith(".py"):
            return
        with self._lock:
            if src in self.seen_sources:
                return
            self.seen_sources.add(src)
        bucket = self.classify_path(src)
        if bucket is None:
            return
        try:
            has_pyc = os.path.isfile(importlib.util.cache_from_source(src))
        except Exception:
            has_pyc = False
        with self._lock:
            if bucket == "site":
                self.site_mods += 1
                if not has_pyc:
                    self.site_no_pyc += 1
            else:
                self.repo_mods += 1
                if not has_pyc:
                    self.repo_no_pyc += 1

    def note_pyc_written(self, path: str) -> None:
        if not path.endswith(".pyc"):
            return
        bucket = self.classify_path(path)
        if bucket is None:
            return
        with self._lock:
            if bucket == "site":
                self.site_pyc_written += 1
            else:
                self.repo_pyc_written += 1

    def timed_call(self, kind: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        depth_attr = f"{kind}_depth"
        depth = getattr(self._tls, depth_attr, 0)
        setattr(self._tls, depth_attr, depth + 1)
        start = time.monotonic() if depth == 0 else None
        try:
            return fn(*args, **kwargs)
        finally:
            setattr(self._tls, depth_attr, depth)
            if start is not None:
                dt = time.monotonic() - start
                with self._lock:
                    calls_attr = f"{kind}_calls"
                    secs_attr = f"{kind}_s"
                    setattr(self, calls_attr, getattr(self, calls_attr) + 1)
                    setattr(self, secs_attr, getattr(self, secs_attr) + dt)

    def format_line(self, elapsed_s: float, cpu_s: float) -> str:
        django_setup_s = self.ts_load_start_s
        django_setup_cpu_s = self.cpu_load_start
        cmd_load_s = _diff(self.ts_load_end_s, self.ts_load_start_s)
        cmd_load_cpu_s = _diff(self.cpu_load_end, self.cpu_load_start)
        sys_checks_s = _diff(self.ts_entry_s, self.ts_load_end_s)
        sys_checks_cpu_s = _diff(self.cpu_entry, self.cpu_load_end)
        init_s = self.ts_entry_s
        init_cpu_s = self.cpu_entry
        pre_demo_s = _diff(self.ts_before_demo_s, self.ts_entry_s)
        demo_data_s = _diff(self.ts_after_demo_s, self.ts_before_demo_s)
        demo_data_cpu_s = _diff(self.cpu_after_demo, self.cpu_before_demo)
        tx_commit_s = _diff(self.ts_after_tx_s, self.ts_tx_commit_start_s)
        post_tx_s = _diff(elapsed_s, self.ts_after_tx_s)
        return (
            f"[setup_dev_profile] status={self.status} "
            f"elapsed_s={_fmt(elapsed_s)} cpu_s={_fmt(cpu_s)} "
            f"ts_load_start_s={_fmt(self.ts_load_start_s)} "
            f"ts_load_end_s={_fmt(self.ts_load_end_s)} "
            f"ts_entry_s={_fmt(self.ts_entry_s)} "
            f"ts_before_demo_s={_fmt(self.ts_before_demo_s)} "
            f"ts_after_demo_s={_fmt(self.ts_after_demo_s)} "
            f"ts_after_tx_s={_fmt(self.ts_after_tx_s)} "
            f"django_setup_s={_fmt(django_setup_s)} django_setup_cpu_s={_fmt(django_setup_cpu_s)} "
            f"cmd_load_s={_fmt(cmd_load_s)} cmd_load_cpu_s={_fmt(cmd_load_cpu_s)} "
            f"sys_checks_s={_fmt(sys_checks_s)} sys_checks_cpu_s={_fmt(sys_checks_cpu_s)} "
            f"init_s={_fmt(init_s)} init_cpu_s={_fmt(init_cpu_s)} "
            f"pre_demo_s={_fmt(pre_demo_s)} "
            f"demo_data_s={_fmt(demo_data_s)} demo_data_cpu_s={_fmt(demo_data_cpu_s)} "
            f"tx_commit_s={_fmt(tx_commit_s)} post_tx_s={_fmt(post_tx_s)} "
            f"repo_mods={self.repo_mods} repo_no_pyc={self.repo_no_pyc} repo_pyc_written={self.repo_pyc_written} "
            f"site_mods={self.site_mods} site_no_pyc={self.site_no_pyc} site_pyc_written={self.site_pyc_written} "
            f"ch_calls={self.ch_calls} ch_s={_fmt(self.ch_s)} "
            f"kafka_produce_calls={self.kafka_produce_calls} kafka_produce_s={_fmt(self.kafka_produce_s)} "
            f"kafka_flush_calls={self.kafka_flush_calls} kafka_flush_s={_fmt(self.kafka_flush_s)} "
            f"kafka_wait_calls={self.kafka_wait_calls} kafka_wait_s={_fmt(self.kafka_wait_s)}"
        )


def _record_restore(restores: list[tuple[Any, str, Any]], target: Any, attr: str, new_val: Any) -> None:
    orig = getattr(target, attr)
    restores.append((target, attr, orig))
    setattr(target, attr, new_val)


def _import_optional(mod_name: str) -> Any | None:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def _install_pyc_probes(state: _ProfileState, restores: list[tuple[Any, str, Any]]) -> None:
    loader_cls = importlib.machinery.SourceFileLoader
    orig_get_code = loader_cls.get_code
    orig_set_data = loader_cls.set_data

    @functools.wraps(orig_get_code)
    def wrapped_get_code(self_obj: Any, fullname: str) -> Any:
        try:
            src = self_obj.get_filename(fullname)
            if isinstance(src, str):
                state.note_source_before_load(src)
        except Exception:
            pass
        return orig_get_code(self_obj, fullname)

    @functools.wraps(orig_set_data)
    def wrapped_set_data(self_obj: Any, path: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, str):
            state.note_pyc_written(path)
        return orig_set_data(self_obj, path, data, *args, **kwargs)

    _record_restore(restores, loader_cls, "get_code", wrapped_get_code)
    _record_restore(restores, loader_cls, "set_data", wrapped_set_data)


def _install_io_probes(state: _ProfileState, restores: list[tuple[Any, str, Any]]) -> None:
    # Patch below posthog.clickhouse.client.sync_execute so modules that imported sync_execute
    # at module load time are still counted accurately (Board 329).
    ch_driver = _import_optional("clickhouse_driver")
    client_cls = getattr(ch_driver, "Client", None) if ch_driver is not None else None
    if client_cls is not None:
        orig_execute = getattr(client_cls, "execute", None)
        if callable(orig_execute):

            @functools.wraps(orig_execute)
            def wrapped_execute(self_obj: Any, *args: Any, **kwargs: Any) -> Any:
                return state.timed_call("ch", orig_execute, self_obj, *args, **kwargs)

            _record_restore(restores, client_cls, "execute", wrapped_execute)

    kafka_mod = _import_optional("posthog.kafka_client.client")
    if kafka_mod is None:
        return

    producer_cls = getattr(kafka_mod, "_KafkaProducer", None)
    if producer_cls is not None:
        orig_produce = getattr(producer_cls, "produce", None)
        if callable(orig_produce):

            @functools.wraps(orig_produce)
            def wrapped_produce(self_obj: Any, *args: Any, **kwargs: Any) -> Any:
                return state.timed_call("kafka_produce", orig_produce, self_obj, *args, **kwargs)

            _record_restore(restores, producer_cls, "produce", wrapped_produce)

        orig_flush = getattr(producer_cls, "flush", None)
        if callable(orig_flush):

            @functools.wraps(orig_flush)
            def wrapped_flush(self_obj: Any, *args: Any, **kwargs: Any) -> Any:
                return state.timed_call("kafka_flush", orig_flush, self_obj, *args, **kwargs)

            _record_restore(restores, producer_cls, "flush", wrapped_flush)

    produce_result_cls = getattr(kafka_mod, "ProduceResult", None)
    if produce_result_cls is not None:
        orig_get = getattr(produce_result_cls, "get", None)
        if callable(orig_get):

            @functools.wraps(orig_get)
            def wrapped_get(self_obj: Any, *args: Any, **kwargs: Any) -> Any:
                return state.timed_call("kafka_wait", orig_get, self_obj, *args, **kwargs)

            _record_restore(restores, produce_result_cls, "get", wrapped_get)


def _install_command_probes(
    cmd: Any,
    state: _ProfileState,
    restores: list[tuple[Any, str, Any]],
) -> None:
    setup_dev_mod = sys.modules.get(cmd.__module__)
    if setup_dev_mod is not None:
        orig_create_demo = getattr(setup_dev_mod, "create_demo_data", None)
        if callable(orig_create_demo):

            @functools.wraps(orig_create_demo)
            def wrapped_create_demo_data(*args: Any, **kwargs: Any) -> Any:
                if state.ts_before_demo_s is None:
                    state.ts_before_demo_s = state.now_t()
                    state.cpu_before_demo = state.now_c()
                try:
                    return orig_create_demo(*args, **kwargs)
                finally:
                    state.ts_after_demo_s = state.now_t()
                    state.cpu_after_demo = state.now_c()

            _record_restore(restores, setup_dev_mod, "create_demo_data", wrapped_create_demo_data)

        tx_obj = getattr(setup_dev_mod, "transaction", None)
        orig_atomic = getattr(tx_obj, "atomic", None) if tx_obj is not None else None
        if callable(orig_atomic):

            class _TimedAtomic:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner
                    self._outer = False

                def __enter__(self) -> Any:
                    self._outer = state.tx_depth == 0
                    state.tx_depth += 1
                    try:
                        return self._inner.__enter__()
                    except BaseException:
                        state.tx_depth -= 1
                        raise

                def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
                    outer = self._outer
                    if outer:
                        state.ts_tx_commit_start_s = state.now_t()
                    try:
                        return self._inner.__exit__(exc_type, exc, tb)
                    finally:
                        state.tx_depth = max(0, state.tx_depth - 1)
                        if outer:
                            state.ts_after_tx_s = state.now_t()
                            state.cpu_after_tx = state.now_c()

                def __call__(self, fn: Any) -> Any:
                    return self._inner(fn)

                def __getattr__(self, name: str) -> Any:
                    return getattr(self._inner, name)

            @functools.wraps(orig_atomic)
            def wrapped_atomic(*args: Any, **kwargs: Any) -> Any:
                # Preserve bare @transaction.atomic on functions and methods (Board 329).
                if args and callable(args[0]) and not kwargs:
                    return orig_atomic(*args)
                return _TimedAtomic(orig_atomic(*args, **kwargs))

            _record_restore(restores, tx_obj, "atomic", wrapped_atomic)

    _install_io_probes(state, restores)

    orig_handle = cmd.handle

    @functools.wraps(orig_handle)
    def wrapped_handle(*args: Any, **kwargs: Any) -> Any:
        state.ts_entry_s = state.now_t()
        state.cpu_entry = state.now_c()
        return orig_handle(*args, **kwargs)

    cmd.handle = wrapped_handle


def main(argv: Sequence[str] | None = None, *, manage_py: Path | None = None) -> int:
    t0 = time.monotonic()
    c0 = time.process_time()
    manage_path = (manage_py or (Path(os.getcwd()) / "manage.py")).resolve()
    repo_root = manage_path.parent
    state = _ProfileState(t0, c0, repo_root)
    restores: list[tuple[Any, str, Any]] = []
    orig_argv = sys.argv[:]
    orig_sys_path = sys.path[:]

    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    _install_pyc_probes(state, restores)

    import django.core.management as dj_mgmt

    orig_load = dj_mgmt.load_command_class

    @functools.wraps(orig_load)
    def wrapped_load_command_class(app_name: str, name: str) -> Any:
        is_target = name == "setup_dev" and state.ts_load_start_s is None
        if is_target:
            state.ts_load_start_s = state.now_t()
            state.cpu_load_start = state.now_c()
        cmd = orig_load(app_name, name)
        if is_target:
            state.ts_load_end_s = state.now_t()
            state.cpu_load_end = state.now_c()
            _install_command_probes(cmd, state, restores)
        return cmd

    _record_restore(restores, dj_mgmt, "load_command_class", wrapped_load_command_class)

    extra = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.argv = [str(manage_path), "setup_dev", *extra]
        runpy.run_path(str(manage_path), run_name="__main__")
        state.status = "ok"
        return 0
    except SystemExit as exc:
        if exc.code in (None, 0):
            state.status = "ok"
            return 0
        if isinstance(exc.code, int):
            return exc.code
        print(exc.code, file=sys.stderr)
        return 1
    finally:
        elapsed_s = state.now_t()
        cpu_s = state.now_c()
        sys.argv[:] = orig_argv
        sys.path[:] = orig_sys_path
        for target, attr, orig in reversed(restores):
            try:
                setattr(target, attr, orig)
            except Exception:
                pass
        print(state.format_line(elapsed_s, cpu_s), file=sys.stderr, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

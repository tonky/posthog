#!/usr/bin/env python3
"""Non-invasive timing and CPU profiler wrapper for ``manage.py setup_dev`` (Board 329).

Records the 4 seed timestamps, process CPU seconds, and ClickHouse/Kafka wait totals
without modifying ``posthog/management/commands/setup_dev.py`` or seed behavior.
Emits a single ``[setup_dev_profile] ...`` line to stderr on both success and failure.
"""

from __future__ import annotations

import functools
import importlib
import os
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any


def _fmt(val: float | None) -> str:
    return "-" if val is None else f"{val:.3f}"


def _diff(end: float | None, start: float | None) -> float | None:
    if end is None or start is None:
        return None
    return max(0.0, end - start)


class _ProfileState:
    def __init__(self, t0: float, c0: float) -> None:
        self.t0 = t0
        self.c0 = c0
        self.status = "err"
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
        self._lock = threading.Lock()
        self._tls = threading.local()

    def now_t(self) -> float:
        return time.monotonic() - self.t0

    def now_c(self) -> float:
        return time.process_time() - self.c0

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
            f"ts_entry_s={_fmt(self.ts_entry_s)} "
            f"ts_before_demo_s={_fmt(self.ts_before_demo_s)} "
            f"ts_after_demo_s={_fmt(self.ts_after_demo_s)} "
            f"ts_after_tx_s={_fmt(self.ts_after_tx_s)} "
            f"init_s={_fmt(init_s)} init_cpu_s={_fmt(init_cpu_s)} "
            f"pre_demo_s={_fmt(pre_demo_s)} "
            f"demo_data_s={_fmt(demo_data_s)} demo_data_cpu_s={_fmt(demo_data_cpu_s)} "
            f"tx_commit_s={_fmt(tx_commit_s)} post_tx_s={_fmt(post_tx_s)} "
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


def _install_io_probes(state: _ProfileState, restores: list[tuple[Any, str, Any]]) -> None:
    ch_exec = _import_optional("posthog.clickhouse.client.execute")
    ch_pkg = _import_optional("posthog.clickhouse.client")
    orig_sync_exec = getattr(ch_exec, "sync_execute", None) if ch_exec is not None else None
    pkg_sync_exec = getattr(ch_pkg, "sync_execute", None) if ch_pkg is not None else None

    if callable(orig_sync_exec):

        @functools.wraps(orig_sync_exec)
        def wrapped_sync_execute(*args: Any, **kwargs: Any) -> Any:
            return state.timed_call("ch", orig_sync_exec, *args, **kwargs)

        _record_restore(restores, ch_exec, "sync_execute", wrapped_sync_execute)
        if ch_pkg is not None and pkg_sync_exec is orig_sync_exec:
            _record_restore(restores, ch_pkg, "sync_execute", wrapped_sync_execute)
    elif ch_pkg is not None and callable(pkg_sync_exec):

        @functools.wraps(pkg_sync_exec)
        def wrapped_pkg_sync_execute(*args: Any, **kwargs: Any) -> Any:
            return state.timed_call("ch", pkg_sync_exec, *args, **kwargs)

        _record_restore(restores, ch_pkg, "sync_execute", wrapped_pkg_sync_execute)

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


def main(argv: Sequence[str] | None = None) -> int:
    t0 = time.monotonic()
    c0 = time.process_time()
    state = _ProfileState(t0, c0)
    restores: list[tuple[Any, str, Any]] = []

    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")

    import django.core.management as dj_mgmt

    orig_load = dj_mgmt.load_command_class

    @functools.wraps(orig_load)
    def wrapped_load_command_class(app_name: str, name: str) -> Any:
        cmd = orig_load(app_name, name)
        if name == "setup_dev":
            _install_command_probes(cmd, state, restores)
        return cmd

    _record_restore(restores, dj_mgmt, "load_command_class", wrapped_load_command_class)

    extra = list(sys.argv[1:] if argv is None else argv)
    try:
        dj_mgmt.execute_from_command_line(["manage.py", "setup_dev", *extra])
        state.status = "ok"
        return 0
    finally:
        elapsed_s = state.now_t()
        cpu_s = state.now_c()
        for target, attr, orig in reversed(restores):
            try:
                setattr(target, attr, orig)
            except Exception:
                pass
        print(state.format_line(elapsed_s, cpu_s), file=sys.stderr, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

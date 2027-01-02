#!/usr/bin/env python3
"""Declarative sharded pytest runner with automatic database isolation.

Core Python orchestration for `run_sharded_pytest.sh`:
  - Resolves test targets from positional arguments, `@argfile`, `*.txt`, or `ENACT_TARGETS_FILE`.
  - Applies macOS `chdb` target exclusions (U31), returning `--ignore=...` for parent dirs.
  - Prepares runtime environment (TZDIR, Linux tzdir-shim, frontend stubs, GeoIP mmdb,
    per-shard DB provisioning via `run_sharded_pytest.sh --provision-db`, ephemeral RSA keys).
  - Plans per-product and core pytest invocations via `product_pytest.py`, executes them
    sequentially through `backend_runtime.py`, runs inter-product ClickHouse cleanup,
    and propagates exit codes (immediate stop on 2/3/4, fail on 5, last non-zero overall).
"""

from __future__ import annotations

import ast
import concurrent.futures
import dataclasses
import fcntl
import glob
import hashlib
import json
import math
import os
import platform
import re
import resource
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable, Mapping, Sequence

MACOS_CHDB_EXCLUDED: tuple[str, ...] = (
    "products/web_analytics/backend/hogql_queries/external/test/test_summary_query_runner.py",
    "products/web_analytics/dags/tests/test_web_preaggregated_asset_checks.py",
)

SIGNALS_PRELOAD_SNIPPET = (
    'import sys, pytest; '
    'P=type("P",(),{"pytest_collection":lambda self: '
    '(__import__("products.signals.backend.scout_harness.tools.emit"), None)[1]}); '
    'raise SystemExit(pytest.main(sys.argv[1:], plugins=[P()]))'
)

TZ_SHIM_C = r"""#define _GNU_SOURCE
#include <dlfcn.h>
#include <dirent.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static const char *enact_tz_remap(const char *p, char *b, size_t cap) {
    const char *pfx = "/usr/share/zoneinfo";
    if (!p || strncmp(p, pfx, 19) != 0 || (p[19] != '\0' && p[19] != '/')) return p;
    const char *tz = getenv("TZDIR");
    if (!tz || !*tz) return p;
    int n = snprintf(b, cap, "%s%s", tz, p + 19);
    return (n > 0 && (size_t)n < cap) ? b : p;
}
int __xstat(int v, const char *p, struct stat *s) {
    static int (*fn)(int, const char *, struct stat *);
    if (!fn) fn = dlsym(RTLD_NEXT, "__xstat");
    char b[4096]; return fn(v, enact_tz_remap(p, b, sizeof b), s);
}
int __xstat64(int v, const char *p, struct stat64 *s) {
    static int (*fn)(int, const char *, struct stat64 *);
    if (!fn) fn = dlsym(RTLD_NEXT, "__xstat64");
    char b[4096]; return fn(v, enact_tz_remap(p, b, sizeof b), s);
}
int stat(const char *p, struct stat *s) {
    static int (*fn)(const char *, struct stat *);
    if (!fn) fn = dlsym(RTLD_NEXT, "stat");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), s);
}
int stat64(const char *p, struct stat64 *s) {
    static int (*fn)(const char *, struct stat64 *);
    if (!fn) fn = dlsym(RTLD_NEXT, "stat64");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), s);
}
int newfstatat(int fd, const char *p, struct stat *s, int f) {
    static int (*fn)(int, const char *, struct stat *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "newfstatat");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
int fstatat(int fd, const char *p, struct stat *s, int f) {
    static int (*fn)(int, const char *, struct stat *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "fstatat");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
int fstatat64(int fd, const char *p, struct stat64 *s, int f) {
    static int (*fn)(int, const char *, struct stat64 *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "fstatat64");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
DIR *opendir(const char *p) {
    static DIR *(*fn)(const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "opendir");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b));
}
FILE *fopen(const char *p, const char *m) {
    static FILE *(*fn)(const char *, const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "fopen");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), m);
}
FILE *fopen64(const char *p, const char *m) {
    static FILE *(*fn)(const char *, const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "fopen64");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), m);
}
int open(const char *p, int f, ...) {
    static int (*fn)(const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "open");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), f, m);
}
int open64(const char *p, int f, ...) {
    static int (*fn)(const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "open64");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), f, m);
}
int openat(int fd, const char *p, int f, ...) {
    static int (*fn)(int, const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "openat");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), f, m);
}
"""


@dataclasses.dataclass(frozen=True)
class PlannedRun:
    group: str
    directory: str
    args: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class CollectionDisposition:
    """Validated per-group collection/deselection evidence for pytest exit code 5."""

    accepted: bool
    disposition: str
    collected: int = 0
    selected: int = 0
    deselected: int = 0
    expected_deselected: int = 0
    unexplained_deselected: int = 0
    reasons: dict[str, int] = dataclasses.field(default_factory=dict)
    error: str = ""


def _non_bool_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def evaluate_empty_collection_disposition(
    path: Path,
    *,
    expected_group: str = "",
) -> CollectionDisposition:
    """Fail-closed evaluation of `pytest_empty_operand_guard`'s disposition JSON on exit 5.

    Returns `accepted=True` ONLY when positive evidence proves `collected > 0`,
    `selected == 0`, `deselected == collected`, `testsfailed == 0`, and every deselected
    item was accounted for by an expected CI marker filter (e.g. `requires_vendor_credentials`
    or active `-m` mark expression). Any missing/malformed file, empty collection
    (`collected == 0`), or unexplained deselection returns `accepted=False` (fail closed).
    """
    if not path.is_file():
        return CollectionDisposition(accepted=False, disposition="missing", error="no disposition file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return CollectionDisposition(accepted=False, disposition="invalid", error=str(exc))
    if not isinstance(data, dict) or data.get("schema") != 1:
        return CollectionDisposition(accepted=False, disposition="invalid", error="unsupported schema")

    recorded_group = data.get("group", "")
    if expected_group and recorded_group and recorded_group != expected_group:
        return CollectionDisposition(
            accepted=False,
            disposition="group_mismatch",
            error=f"expected {expected_group!r}, got {recorded_group!r}",
        )

    disposition = data.get("disposition")
    collected = _non_bool_int(data.get("collected"))
    selected = _non_bool_int(data.get("selected"))
    deselected = _non_bool_int(data.get("deselected"))
    expected_deselected = _non_bool_int(data.get("expected_deselected"))
    unexplained_deselected = _non_bool_int(data.get("unexplained_deselected"))
    testsfailed = _non_bool_int(data.get("testsfailed"))
    raw_reasons = data.get("reasons")

    if (
        not isinstance(disposition, str)
        or None in (collected, selected, deselected, expected_deselected, unexplained_deselected, testsfailed)
        or not isinstance(raw_reasons, dict)
    ):
        return CollectionDisposition(accepted=False, disposition="invalid", error="malformed disposition fields")

    reasons: dict[str, int] = {}
    for key, val in raw_reasons.items():
        count = _non_bool_int(val)
        if not isinstance(key, str) or not key or count is None or count <= 0:
            return CollectionDisposition(accepted=False, disposition="invalid", error="malformed reasons map")
        reasons[key] = count

    assert collected is not None and selected is not None and deselected is not None
    assert expected_deselected is not None and unexplained_deselected is not None and testsfailed is not None

    accepted = (
        disposition == "expected_all_deselected"
        and testsfailed == 0
        and collected > 0
        and selected == 0
        and deselected == collected
        and expected_deselected == deselected
        and unexplained_deselected == 0
        and bool(reasons)
        and sum(reasons.values()) == expected_deselected
    )
    return CollectionDisposition(
        accepted=accepted,
        disposition=disposition,
        collected=collected,
        selected=selected,
        deselected=deselected,
        expected_deselected=expected_deselected,
        unexplained_deselected=unexplained_deselected,
        reasons=reasons,
    )


class TargetResolutionError(RuntimeError):
    """Raised when no valid targets are supplied to a shard."""


def _read_nonempty_lines(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def resolve_targets(argv: Sequence[str], env: Mapping[str, str], shard: str) -> list[str]:
    """Resolve test targets from positional args, `@argfile`, `*.txt`, or `ENACT_TARGETS_FILE`."""
    raw = list(argv)
    if len(raw) == 1 and raw[0] in ("", "@"):
        raw = []

    targets_file = env.get("ENACT_TARGETS_FILE", "")
    if not raw and not targets_file:
        raise TargetResolutionError(
            "✗ run_sharded_pytest.sh: no test targets (arguments, @file or ENACT_TARGETS_FILE)"
        )

    targets: list[str] = []
    if len(raw) == 1 and raw[0].startswith("@"):
        file_path = raw[0][1:]
        if not file_path or not Path(file_path).is_file():
            raise TargetResolutionError(f"✗ run_sharded_pytest.sh: no test targets in {file_path or raw[0]}")
        targets = _read_nonempty_lines(Path(file_path))
        if not targets:
            raise TargetResolutionError(f"✗ run_sharded_pytest.sh: no test targets in {file_path}")
    elif len(raw) == 1 and raw[0].endswith(".txt") and Path(raw[0]).is_file():
        targets = _read_nonempty_lines(Path(raw[0]))
        if not targets:
            raise TargetResolutionError(f"✗ run_sharded_pytest.sh: no test targets in {raw[0]}")
    elif raw:
        targets = raw
    elif targets_file and Path(targets_file).is_file():
        targets = _read_nonempty_lines(Path(targets_file))
        if not targets:
            raise TargetResolutionError(f"✗ run_sharded_pytest.sh: no test targets in {targets_file}")

    if not targets:
        raise TargetResolutionError(f"✗ run_sharded_pytest.sh: shard {shard} has no test targets")
    return targets


def filter_macos_targets(
    targets: Sequence[str],
    root: Path,
    os_name: str,
) -> tuple[list[str], list[str], list[str]]:
    """Filter out macOS chdb-importing targets (U31).

    Returns (kept_targets, left_out_ignore_flags, dropped_targets).
    """
    if os_name != "Darwin":
        return list(targets), [], []

    current = list(targets)
    left_out: list[str] = []
    dropped: list[str] = []
    for excluded in MACOS_CHDB_EXCLUDED:
        kept: list[str] = []
        held = False
        for target in current:
            if target.split("::", 1)[0] == excluded:
                dropped.append(target)
                continue
            kept.append(target)
            if target.startswith("-"):
                continue
            if target == "." or excluded.startswith(target.rstrip("/") + "/"):
                held = True
        current = kept
        if held:
            left_out.append(f"--ignore={root / excluded}")
    return current, left_out, dropped


def product_object_storage_endpoint(endpoint: str | None) -> str:
    """Rewrite http://localhost:<port> -> http://localhost.:<port> for product pytest runs."""
    if endpoint and endpoint.startswith("http://localhost:"):
        return "http://localhost.:" + endpoint[len("http://localhost:") :]
    return ""


def parse_planned_runs(output: str) -> list[PlannedRun]:
    """Parse tab-separated `group\\tdir\\tshlex_args` lines from `product_pytest.py`."""
    runs: list[PlannedRun] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            raise ValueError(f"Malformed product_pytest.py plan line: {line!r}")
        group, directory, raw_args = parts
        runs.append(PlannedRun(group=group, directory=directory, args=tuple(shlex.split(raw_args))))
    return runs


def resolve_engine_py_recorders_dir(env: Mapping[str, str]) -> str | None:
    """Resolve the engine-materialized Python recorder directory (for `pytest_footprint.py`).

    Prefers `$ENACT_RECORDERS_DIR/py`, falling back to `Path($ENACT_FOOTPRINT_CORE).parent`.
    Appended *after* `showcase/pytest_plugins` on `PYTHONPATH` so PostHog-specific plugin
    adapters (e.g. `pytest_empty_operand_guard.py`) always win while `pytest_footprint`
    resolves strictly from the single-source engine binary (`124-opus`, `125-sol`).
    """
    recorders_dir = env.get("ENACT_RECORDERS_DIR", "").strip()
    if recorders_dir:
        candidate = Path(recorders_dir) / "py"
        if (candidate / "pytest_footprint.py").is_file():
            return str(candidate)
    core_path = env.get("ENACT_FOOTPRINT_CORE", "").strip()
    if core_path:
        candidate = Path(core_path).parent
        if (candidate / "pytest_footprint.py").is_file():
            return str(candidate)
    return None


def build_pythonpath(root: Path, env: Mapping[str, str]) -> str:
    parts = [str(root / "showcase" / "pytest_plugins")]
    engine_py_dir = resolve_engine_py_recorders_dir(env)
    if engine_py_dir and engine_py_dir not in parts:
        parts.append(engine_py_dir)
    existing_pp = env.get("PYTHONPATH", "")
    if existing_pp:
        parts.append(existing_pp)
    return ":".join(parts)


def build_plugins(env: Mapping[str, str]) -> list[str]:
    plugins = [
        "-p",
        "pytest_timings",
        "-p",
        "pytest_snapshot_worker",
        "-p",
        "pytest_fail_early",
        "-p",
        "pytest_empty_operand_guard",
        "-p",
        "pytest_unmarked_db_setup",
        "-p",
        "pytest_console_staff_groups",
        "-p",
        "pytest_query_tags",
        "-p",
        "pytest_import_under_patch",
        "-p",
        "pytest_attested_exclusions",
    ]
    if env.get("ENACT_FOOTPRINT_DIR"):
        plugins.extend(["-p", "pytest_footprint"])
    if (
        env.get("ENACT_PY_IMPORT_REPORT")
        or env.get("ENACT_PY_SKIP_FILE")
        or Path(".enact/state/py-wheelhouse/.skipped-dists.txt").is_file()
    ):
        plugins.extend(["-p", "pytest_py_skip_guard"])
    return plugins


def is_services_active(env: Mapping[str, str]) -> bool:
    if not env.get("PGPORT"):
        return False
    if env.get("ENACT_SERVICES_ACTIVE", "1") == "0":
        return False
    if env.get("ENACT_COLLECT_ONLY", "0") == "1":
        return False
    return True


def detect_os_name(env: Mapping[str, str]) -> str:
    """Query `uname -s` (honoring PATH overrides in unit tests), falling back to platform.system()."""
    try:
        res = subprocess.run(
            ["uname", "-s"],
            env=dict(env),
            capture_output=True,
            text=True,
            close_fds=True,
            check=True,
        )
        name = res.stdout.strip()
        if name:
            return name
    except OSError:
        pass
    return platform.system()


def resolve_tzdir(root: Path, env: Mapping[str, str]) -> str | None:
    if env.get("TZDIR") or Path("/usr/share/zoneinfo/tzdata.zi").is_file():
        return None
    enve_store = env.get("ENVE_STORE_DIR", "")
    if not enve_store:
        py_bin = shutil.which("python3", path=env.get("PATH")) or ""
        parts = Path(py_bin).parts
        if len(parts) >= 4:
            enve_store = str(Path(*parts[:-3]))
    candidates: list[str] = []
    if enve_store:
        candidates.extend(glob.glob(f"{enve_store}/*-tzdata-*/share/zoneinfo"))
    candidates.extend(glob.glob("/nix/store/*-tzdata-*/share/zoneinfo"))
    candidates.extend(glob.glob(f"{root}/.venv/lib/python*/site-packages/tzdata/zoneinfo"))
    for marker in ("tzdata.zi", "UTC"):
        for tzdir in candidates:
            if (Path(tzdir) / marker).is_file():
                return tzdir
    return None


def maybe_build_tz_shim(root: Path, env: Mapping[str, str], os_name: str) -> str:
    if Path("/usr/share/zoneinfo").is_dir() or not env.get("TZDIR") or os_name != "Linux":
        return ""
    if not shutil.which("cc", path=env.get("PATH")):
        return ""
    state_dir = root / ".enact" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    hosttype = env.get("HOSTTYPE") or platform.machine() or "linux"
    tz_so = state_dir / f"tzdir-shim-v2-{hosttype}.so"
    if not (tz_so.is_file() and tz_so.stat().st_size > 0):
        tz_tmp = Path(f"{tz_so}.{os.getpid()}")
        try:
            res = subprocess.run(
                ["cc", "-shared", "-fPIC", "-O2", "-fno-stack-protector", "-x", "c", "-", "-o", str(tz_tmp)],
                input=TZ_SHIM_C,
                text=True,
                env=dict(env),
                stderr=subprocess.DEVNULL,
                close_fds=True,
                check=False,
            )
            if res.returncode == 0 and tz_tmp.is_file():
                tz_tmp.replace(tz_so)
            else:
                tz_tmp.unlink(missing_ok=True)
        except OSError:
            tz_tmp.unlink(missing_ok=True)
    return str(tz_so) if (tz_so.is_file() and tz_so.stat().st_size > 0) else ""


PINNED_GEOIP_SHA256 = "818a6606dbe8aadecf5fbd460e5989bd626e33ae06de1e387fe5ccc76b04dcaa"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


PYTEST_FRONTEND_DIST_REL = Path(".enact/state/pytest-frontend-dist")
PYTEST_PLACEHOLDER_HTML_PAGES: tuple[str, ...] = ("index", "layout", "exporter")
PYTEST_PLACEHOLDER_DIST_SETTINGS = "pytest_placeholder_dist_settings"


def resolve_placeholder_frontend_dist(root: Path, env: Mapping[str, str]) -> Path:
    configured = env.get("ENACT_PYTEST_FRONTEND_DIST", "").strip()
    return Path(configured) if configured else root / PYTEST_FRONTEND_DIST_REL


def ensure_placeholder_frontend_dist(root: Path, env: Mapping[str, str] | None = None) -> Path:
    dist_dir = resolve_placeholder_frontend_dist(root, env or {})
    dist_dir.mkdir(parents=True, exist_ok=True)
    for page in PYTEST_PLACEHOLDER_HTML_PAGES:
        stub = dist_dir / f"{page}.html"
        if not stub.exists():
            stub.touch()
    manifest = dist_dir / "stable-chunks-manifest.json"
    if manifest.exists():
        manifest.unlink(missing_ok=True)
    return dist_dir


def configure_placeholder_dist_env(root: Path, env: dict[str, str]) -> Path:
    dist_dir = resolve_placeholder_frontend_dist(root, env)
    env["ENACT_PYTEST_FRONTEND_DIST"] = str(dist_dir)
    current_settings = env.get("DJANGO_SETTINGS_MODULE", "").strip()
    if current_settings in ("", "posthog.settings", PYTEST_PLACEHOLDER_DIST_SETTINGS):
        env["DJANGO_SETTINGS_MODULE"] = PYTEST_PLACEHOLDER_DIST_SETTINGS
    return dist_dir


def ensure_needed_files(root: Path, env: Mapping[str, str]) -> None:
    ensure_placeholder_frontend_dist(root, env)

    mmdb = root / "share" / "GeoLite2-City.mmdb"
    mmdb_meta = root / "share" / "GeoLite2-City.json"
    expected_sha = (env.get("ENACT_GEOIP_SHA256") or PINNED_GEOIP_SHA256).strip().lower()
    host_cache = env.get("ENACT_HOST_CACHE", "")
    cached = (
        Path(host_cache) / "shared" / f"GeoLite2-City-{expected_sha[:16]}.mmdb"
        if host_cache
        else None
    )

    def _matches_pin(path: Path) -> bool:
        return path.is_file() and path.stat().st_size > 0 and _file_sha256(path) == expected_sha

    def _atomic_copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f"{dst.name}.tmp.", dir=str(dst.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copy2(src, tmp)
            tmp.replace(dst)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    lock_path = root / ".enact" / "state" / "locks" / "geoip.flock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as lock_fd:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        if mmdb.is_file():
            if _matches_pin(mmdb):
                return
            mmdb.unlink(missing_ok=True)
            mmdb_meta.unlink(missing_ok=True)
        if cached is not None and cached.is_file():
            if _matches_pin(cached):
                _atomic_copy(cached, mmdb)
                return
            cached.unlink(missing_ok=True)
        try:
            subprocess.run(
                ["./bin/download-mmdb"],
                cwd=str(root),
                env=dict(env),
                close_fds=True,
                check=True,
            )
        except BaseException:
            mmdb.unlink(missing_ok=True)
            raise
        if not _matches_pin(mmdb):
            actual_sha = (
                _file_sha256(mmdb)
                if (mmdb.is_file() and mmdb.stat().st_size > 0)
                else "<missing-or-empty>"
            )
            mmdb.unlink(missing_ok=True)
            mmdb_meta.unlink(missing_ok=True)
            raise RuntimeError(
                f"Downloaded GeoLite2-City.mmdb failed pin verification: got {actual_sha}, expected {expected_sha}"
            )
        if cached is not None:
            _atomic_copy(mmdb, cached)


def _bootstrap_postgres_if_unmanaged(env: Mapping[str, str]) -> None:
    if env.get("ENVE_SERVICE_POSTGRES_PORT"):
        return
    pg_host = env["PGHOST"]
    pg_port = env["PGPORT"]
    pg_user = env["PGUSER"]
    while True:
        res = subprocess.run(
            ["pg_isready", "-h", pg_host, "-p", pg_port, "-q"],
            env=dict(env),
            close_fds=True,
            check=False,
        )
        if res.returncode == 0:
            break
        time.sleep(0.1)

    whoami = ""
    try:
        whoami = subprocess.run(
            ["whoami"], env=dict(env), capture_output=True, text=True, close_fds=True, check=False
        ).stdout.strip()
    except OSError:
        pass
    for admin_user in ("postgres", env.get("USER", ""), "runner", whoami):
        if not admin_user:
            continue
        probe = subprocess.run(
            ["psql", "-h", pg_host, "-p", pg_port, "-U", admin_user, "-d", "postgres", "-c", "SELECT 1;"],
            env=dict(env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            check=False,
        )
        if probe.returncode == 0:
            role_sql = (
                f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{pg_user}') "
                f"THEN CREATE ROLE {pg_user} WITH SUPERUSER LOGIN CREATEDB PASSWORD 'posthog'; "
                f"ELSE ALTER ROLE {pg_user} WITH SUPERUSER CREATEDB; END IF; END $$;"
            )
            subprocess.run(
                ["psql", "-h", pg_host, "-p", pg_port, "-U", admin_user, "-d", "postgres", "-c", role_sql],
                env=dict(env),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                check=False,
            )
            subprocess.run(
                ["psql", "-h", pg_host, "-p", pg_port, "-U", admin_user, "-d", "postgres", "-c", f"CREATE DATABASE {pg_user} OWNER {pg_user};"],
                env=dict(env),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                check=False,
            )
            break


DEFAULT_PRODUCTS_XDIST_WORKERS = 2


def resolve_xdist_workers(env: Mapping[str, str]) -> int:
    """Resolve parallel worker count for this shard.

    - Always serial (`0`) for `--collect-only`.
    - Honors explicit `ENACT_PYTEST_XDIST_WORKERS` when set (values <= 1 disable parallelism).
    - Defaults to `2` for isolated per-shard CI `products:test` runs (`GITHUB_ACTIONS=true`),
      avoiding cgroup thrashing/OOMs on 9 GiB self-hosted containers (3 workers hit 9.1+ GiB),
      falling back to serial (`0`) on local hosts where shards share one ClickHouse instance.
    - When `ENACT_FOOTPRINT_DIR` is set, `execute_planned_runs` fans out across `N` parallel
      standalone `pytest` workers (`gw0..gw{N-1}`) over disjoint file partitions so
      `pytest_footprint` records complete per-file footprints without xdist split-file issues.
    """
    if env.get("ENACT_COLLECT_ONLY", "0") == "1":
        return 0
    explicit = env.get("ENACT_PYTEST_XDIST_WORKERS", "").strip()
    if explicit:
        try:
            count = int(explicit)
        except ValueError:
            return 0
        return count if count > 1 else 0
    if (
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("ENACT_COMPONENT") in {"products", "dagster"}
        and env.get("ENACT_JOB", "test") == "test"
    ):
        return DEFAULT_PRODUCTS_XDIST_WORKERS
    return 0


def _db_provision_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of `env` without the template-neutral placeholder-dist settings shim."""
    db_env = dict(env)
    if db_env.get("DJANGO_SETTINGS_MODULE") == PYTEST_PLACEHOLDER_DIST_SETTINGS:
        db_env.pop("DJANGO_SETTINGS_MODULE", None)
    return db_env


def provision_worker_databases(
    root: Path,
    env: dict[str, str],
    shard: str,
    *,
    provision_runner: Callable[[list[str], Path, Mapping[str, str]], subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Provision per-shard databases via `run_sharded_pytest.sh --provision-db` and merge exported env vars."""
    db_env = _db_provision_env(env)
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_json = Path(tmp_dir) / "db-env.json"
        cmd = [
            "bash",
            str(root / "showcase" / "scripts" / "run_sharded_pytest.sh"),
            "--provision-db",
            str(out_json),
            shard,
        ]
        if provision_runner is not None:
            res = provision_runner(cmd, root, db_env)
            if res.returncode != 0:
                raise subprocess.CalledProcessError(res.returncode, cmd)
        else:
            subprocess.run(cmd, cwd=str(root), env=db_env, close_fds=True, check=True)
        exported = json.loads(out_json.read_text(encoding="utf-8"))
        env.update({k: str(v) for k, v in exported.items()})
        return env["ENACT_WORKER_ID"]


def provision_xdist_databases(
    root: Path,
    env: dict[str, str],
    shard: str,
    num_workers: int,
    *,
    provision_runner: Callable[[list[str], Path, Mapping[str, str]], subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Provision per-xdist-worker databases (`gw0..gw{N-1}`) via `--provision-xdist-db`."""
    db_env = _db_provision_env(env)
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_json = Path(tmp_dir) / "xdist-db-env.json"
        cmd = [
            "bash",
            str(root / "showcase" / "scripts" / "run_sharded_pytest.sh"),
            "--provision-xdist-db",
            str(out_json),
            shard,
            str(num_workers),
        ]
        if provision_runner is not None:
            res = provision_runner(cmd, root, db_env)
            if res.returncode != 0:
                raise subprocess.CalledProcessError(res.returncode, cmd)
        else:
            subprocess.run(cmd, cwd=str(root), env=db_env, close_fds=True, check=True)
        exported = json.loads(out_json.read_text(encoding="utf-8"))
        env.update({k: str(v) for k, v in exported.items()})
        # Keep controller unset so pytest-xdist workers set gw0..gw{N-1} cleanly.
        env.pop("PYTEST_XDIST_WORKER", None)
        env.pop("CLICKHOUSE_DATABASE", None)
        return env["ENACT_WORKER_ID"]


def _maybe_generate_shard_rsa_keys(root: Path, env: dict[str, str]) -> None:
    if env.get("OIDC_RSA_PRIVATE_KEY") and env.get("SANDBOX_JWT_PRIVATE_KEY"):
        return
    venv_py = root / ".venv" / "bin" / "python"
    if not (venv_py.is_file() and os.access(venv_py, os.X_OK)):
        return
    code = (
        "from cryptography.hazmat.primitives import serialization as s\n"
        "from cryptography.hazmat.primitives.asymmetric import rsa\n"
        "key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
        "print(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.TraditionalOpenSSL, s.NoEncryption()).decode())"
    )
    res = subprocess.run(
        [str(venv_py), "-c", code],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        close_fds=True,
        check=False,
    )
    key = res.stdout.strip()
    if res.returncode == 0 and key:
        env.setdefault("OIDC_RSA_PRIVATE_KEY", key)
        env.setdefault("SANDBOX_JWT_PRIVATE_KEY", key)


def _args_may_collect(args: Sequence[str], file_path: str) -> bool:
    """Return True if pytest operands may collect `file_path` (directly, via an ancestor dir, or whole-suite)."""
    operands = [a for a in args if not a.startswith("-")]
    if not operands:
        return True
    target = Path(file_path)
    for op in operands:
        base = op.split("::", 1)[0].rstrip("/")
        if not base or base == "." or base == file_path:
            return True
        if not base.endswith(".py") and (target == Path(base) or Path(base) in target.parents):
            return True
    return False


DEFAULT_MAX_STACK_BYTES = 8 * 1024 * 1024


def clamp_stack_rlimit(
    max_bytes: int = DEFAULT_MAX_STACK_BYTES,
    *,
    getrlimit_fn: Callable[[int], tuple[int, int]] = resource.getrlimit,
    setrlimit_fn: Callable[[int, tuple[int, int]], None] = resource.setrlimit,
) -> tuple[int, int] | None:
    """Lower an oversized/unlimited RLIMIT_STACK soft limit before spawning pytest.

    CPython 3.14's `_json` checks actual C stack bytes against `RLIMIT_STACK` at process start.
    Hosts that grant >=14 MiB or unlimited stack (such as GitHub-hosted `ubuntu-26.04`) let
    100k-deep JSON parse without `RecursionError` and crash PyArrow 26.0.1 in C++ (`abort()`).
    Returns `(old_soft, new_soft)` when clamped, or `None` when already within `max_bytes`.
    """
    soft, hard = getrlimit_fn(resource.RLIMIT_STACK)
    if soft != resource.RLIM_INFINITY and soft <= max_bytes:
        return None
    new_soft = max_bytes if hard == resource.RLIM_INFINITY else min(max_bytes, hard)
    setrlimit_fn(resource.RLIMIT_STACK, (new_soft, hard))
    return (soft, new_soft)


TARGET_TIMING_PREFIX = "__ENACT_TARGET_MS__\t"
EARLY_FAILURE_ANNOTATION_LIMIT = 3
EARLY_FAILURE_MESSAGE_MAX_BYTES = 1024
EARLY_FAILURE_MAX_NODEIDS = 5
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _strip_control_sequences(value: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", value).replace("\x00", "")


def escape_gha_data(value: str) -> str:
    """Escape a GitHub Actions workflow-command message body."""
    cleaned = _strip_control_sequences(value)
    return cleaned.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_gha_property(value: str) -> str:
    """Escape a GitHub Actions workflow-command property value (e.g. `title=...`)."""
    return escape_gha_data(value).replace(":", "%3A").replace(",", "%2C")


def _truncate_utf8_escaped(
    raw: str,
    *,
    escape_fn: Callable[[str], str],
    max_bytes: int,
) -> str:
    """Escape `raw` with `escape_fn` and bound the result to `<= max_bytes` UTF-8 bytes without splitting escapes."""
    cleaned = _strip_control_sequences(raw)
    escaped = escape_fn(cleaned)
    if len(escaped.encode("utf-8")) <= max_bytes:
        return escaped
    suffix = "..."
    if max_bytes <= len(suffix):
        return ""
    lo, hi = 0, len(cleaned)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = escape_fn(cleaned[:mid].rstrip() + suffix)
        if len(candidate.encode("utf-8")) <= max_bytes:
            lo = mid
        else:
            hi = mid - 1
    return escape_fn(cleaned[:lo].rstrip() + suffix)


def _normalize_repo_nodeid(nodeid: str, directory: str) -> str:
    if "::" in nodeid:
        raw_file, rest = nodeid.split("::", 1)
        repo_file = _normalize_repo_test_file(raw_file, directory)
        return f"{repo_file}::{rest}" if repo_file else nodeid
    return _normalize_repo_test_file(nodeid, directory) or nodeid


@dataclasses.dataclass(frozen=True)
class FailedTestSummary:
    nodeid: str
    phases: tuple[str, ...]
    attempts: int = 1
    error: str = ""


def extract_final_failed_tests(
    report: Mapping[str, object],
    directory: str,
    *,
    expected_run_id: str | None = None,
) -> list[FailedTestSummary]:
    """Extract tests whose final outcome in `timings-*.json` is failed/error (excluding passing retries)."""
    if report.get("schema") != 1:
        return []
    if expected_run_id is not None and report.get("run_id") != expected_run_id:
        return []
    tests = report.get("tests")
    if not isinstance(tests, Mapping) or not tests:
        return []

    failed: list[FailedTestSummary] = []
    phase_order = ("setup", "call", "teardown")
    for nodeid in sorted(k for k in tests if isinstance(k, str)):
        phases = tests[nodeid]
        if not isinstance(phases, Mapping):
            continue
        ordered_keys = [p for p in phase_order if p in phases] + sorted(
            k for k in phases if isinstance(k, str) and k not in phase_order
        )
        failed_phases: list[str] = []
        max_attempts = 1
        first_error = ""
        for phase_name in ordered_keys:
            phase_data = phases.get(phase_name)
            if not isinstance(phase_data, Mapping):
                continue
            final_outcome = phase_data.get("final_outcome", phase_data.get("outcome"))
            if final_outcome not in ("failed", "error"):
                continue
            failed_phases.append(phase_name)
            attempts = phase_data.get("attempts", 1)
            if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > max_attempts:
                max_attempts = attempts
            err = phase_data.get("error")
            if not first_error and isinstance(err, str) and err.strip():
                first_error = err.strip()
        if failed_phases:
            failed.append(
                FailedTestSummary(
                    nodeid=_normalize_repo_nodeid(nodeid, directory),
                    phases=tuple(failed_phases),
                    attempts=max_attempts,
                    error=first_error,
                )
            )
    return failed


def format_early_group_failure(
    run: PlannedRun,
    *,
    exit_code: int,
    env: Mapping[str, str],
    failed_tests: Sequence[FailedTestSummary] = (),
    detail: str = "",
) -> tuple[str, str]:
    """Build `(title, raw_message)` for an immediate final-group-failure summary."""
    component = env.get("ENACT_COMPONENT", "").strip()
    job = env.get("ENACT_JOB", "").strip()
    if component and job:
        suite = f"{component}:{job}"
    else:
        suite = component or job or "pytest"
    shard_idx = (env.get("ENACT_SHARD_INDEX") or env.get("SHARD") or "1").strip()
    shard_total = env.get("ENACT_SHARD_TOTAL", "").strip()
    shard_label = f"{shard_idx}/{shard_total}" if shard_total else shard_idx

    title = f"{suite} shard {shard_label} [{run.group}] failed"
    parts = [f"suite={suite}", f"shard={shard_label}", f"group={run.group}", f"exit={exit_code}"]
    if failed_tests:
        shown: list[str] = []
        for ft in failed_tests[:EARLY_FAILURE_MAX_NODEIDS]:
            meta = "/".join(ft.phases)
            if ft.attempts > 1:
                meta = f"{meta}, attempts={ft.attempts}"
            shown.append(f"{ft.nodeid} ({meta})" if meta else ft.nodeid)
        if len(failed_tests) > EARLY_FAILURE_MAX_NODEIDS:
            shown.append(f"(+{len(failed_tests) - EARLY_FAILURE_MAX_NODEIDS} more)")
        parts.append("failed=" + ", ".join(shown))
    else:
        operands = [
            _normalize_repo_nodeid(arg, run.directory)
            for arg in run.args
            if arg and not arg.startswith("-")
        ]
        if operands:
            shown_targets = operands[:EARLY_FAILURE_MAX_NODEIDS]
            if len(operands) > EARLY_FAILURE_MAX_NODEIDS:
                shown_targets.append(f"(+{len(operands) - EARLY_FAILURE_MAX_NODEIDS} more)")
            parts.append("targets=" + ", ".join(shown_targets))

    lines = [" ".join(parts)]
    if detail.strip():
        lines.append(detail.strip())
    else:
        excerpts = [ft.error for ft in failed_tests if ft.error][:2]
        lines.extend(excerpts)
    return title, "\n".join(lines)


def emit_early_group_failure(
    run: PlannedRun,
    *,
    exit_code: int,
    env: Mapping[str, str],
    timings_path: Path | None = None,
    expected_run_id: str | None = None,
    detail: str = "",
    max_bytes: int = EARLY_FAILURE_MESSAGE_MAX_BYTES,
    stdout_write_fn: Callable[[str], None] | None = None,
    stderr_write_fn: Callable[[str], None] | None = None,
) -> str:
    """Immediately emit a bounded GHA `::error` annotation (or stderr line) for a final group failure."""
    failed_tests: list[FailedTestSummary] = []
    if timings_path is not None:
        try:
            report = json.loads(timings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            report = None
        if isinstance(report, Mapping):
            failed_tests = extract_final_failed_tests(report, run.directory, expected_run_id=expected_run_id)

    title, raw_message = format_early_group_failure(
        run,
        exit_code=exit_code,
        env=env,
        failed_tests=failed_tests,
        detail=detail,
    )
    if env.get("GITHUB_ACTIONS") == "true":
        escaped_title = escape_gha_property(title)
        escaped_message = _truncate_utf8_escaped(raw_message, escape_fn=escape_gha_data, max_bytes=max_bytes)
        line = f"::error title={escaped_title}::{escaped_message}"
        writer = stdout_write_fn or (lambda s: print(s, flush=True))
        writer(line)
        return line

    bounded_plain = _truncate_utf8_escaped(raw_message, escape_fn=lambda s: s, max_bytes=max_bytes)
    line = f"✗ early failure [{title}]: {bounded_plain}"
    writer = stderr_write_fn or (lambda s: print(s, file=sys.stderr, flush=True))
    writer(line)
    return line


def _normalize_repo_test_file(raw_file: str, directory: str) -> str:
    clean = raw_file.strip().lstrip("./")
    if not clean:
        return ""
    dir_clean = directory.strip().strip("/")
    if not dir_clean or dir_clean == ".":
        return clean
    if clean == dir_clean or clean.startswith(f"{dir_clean}/"):
        return clean
    return f"{dir_clean}/{clean}"


def extract_clean_target_ms(
    report: Mapping[str, object],
    directory: str,
    *,
    expected_run_id: str | None = None,
) -> list[tuple[str, int]]:
    """Extract `(repo_relative_file, total_ms)` for strictly clean-passing files from `timings-*.json`.

    Follows enact's clean-only contract (`050-sol`, `053-sol`, `217-sol`, `069`):
    - Requires `schema == 1`, `exit_code == 0`, matching `run_id` (when `expected_run_id` is set),
      and a mapping of `tests`.
    - Aggregates `setup + call + teardown` seconds per repo-relative file.
    - Requires at least 1 clean-passing node (`call.outcome == "passed"`, `attempts == 1`, no
      `wasxfail`) and allows ordinary `skipped` nodes alongside passing nodes (still excluding
      all-skipped files).
    - Excludes any file containing a failed, errored, rerun, retried (`attempts != 1`),
      xfailed, or `wasxfail` (including non-strict XPASS) node.
    - Never modifies `report` or synthesizes verdicts for missing/non-passing files.
    """
    if report.get("schema") != 1 or report.get("exit_code") != 0:
        return []
    if expected_run_id is not None and report.get("run_id") != expected_run_id:
        return []
    tests = report.get("tests")
    if not isinstance(tests, Mapping) or not tests:
        return []

    file_seconds: dict[str, float] = {}
    clean_passed_nodes: dict[str, int] = {}
    dirty_files: set[str] = set()

    for nodeid, phases in tests.items():
        if not isinstance(nodeid, str) or "::" not in nodeid:
            continue
        raw_file = nodeid.split("::", 1)[0]
        repo_file = _normalize_repo_test_file(raw_file, directory)
        if not repo_file or repo_file in dirty_files:
            continue
        if not isinstance(phases, Mapping) or not phases:
            dirty_files.add(repo_file)
            continue

        node_sec = 0.0
        node_clean = True
        has_skipped_phase = False
        for phase_data in phases.values():
            if not isinstance(phase_data, Mapping):
                node_clean = False
                break
            outcome = phase_data.get("outcome")
            if outcome not in ("passed", "skipped"):
                node_clean = False
                break
            if outcome == "skipped":
                has_skipped_phase = True
            if (
                phase_data.get("had_rerun")
                or phase_data.get("had_wasxfail")
                or phase_data.get("wasxfail") is not None
            ):
                node_clean = False
                break
            if outcome == "passed" and phase_data.get("had_non_passing"):
                node_clean = False
                break
            if "final_outcome" in phase_data and phase_data.get("final_outcome") != outcome:
                node_clean = False
                break
            attempts = phase_data.get("attempts", 1)
            if isinstance(attempts, bool) or attempts != 1:
                node_clean = False
                break
            sec = phase_data.get("seconds")
            if not isinstance(sec, (int, float)) or isinstance(sec, bool) or not (0.0 <= float(sec) < 1e9):
                node_clean = False
                break
            node_sec += float(sec)

        if not node_clean:
            dirty_files.add(repo_file)
            continue

        call_phase = phases.get("call")
        is_clean_pass = (
            not has_skipped_phase
            and isinstance(call_phase, Mapping)
            and call_phase.get("outcome") == "passed"
        )
        if not is_clean_pass and not has_skipped_phase:
            # Call-less node that wasn't skipped.
            dirty_files.add(repo_file)
            continue

        if is_clean_pass:
            clean_passed_nodes[repo_file] = clean_passed_nodes.get(repo_file, 0) + 1
        file_seconds[repo_file] = file_seconds.get(repo_file, 0.0) + node_sec

    out: list[tuple[str, int]] = []
    for repo_file in sorted(file_seconds):
        if repo_file in dirty_files or clean_passed_nodes.get(repo_file, 0) < 1:
            continue
        total_sec = file_seconds[repo_file]
        if total_sec <= 0.0:
            continue
        ms = max(1, int(round(total_sec * 1000.0)))
        out.append((repo_file, ms))
    return out


def emit_clean_target_ms(
    timings_path: Path,
    directory: str,
    *,
    expected_run_id: str | None = None,
    write_fn: Callable[[str], None] | None = None,
) -> int:
    """Read `timings_path` read-only and emit `__ENACT_TARGET_MS__\\t<file>\\t<ms>` lines."""
    try:
        report = json.loads(timings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 0
    if not isinstance(report, Mapping):
        return 0
    entries = extract_clean_target_ms(report, directory, expected_run_id=expected_run_id)
    writer = write_fn or (lambda line: print(line, flush=True))
    for repo_file, ms in entries:
        writer(f"{TARGET_TIMING_PREFIX}{repo_file}\t{ms}")
    return len(entries)


def _configure_venv_env(run_env: dict[str, str], root: Path) -> None:
    """Activate the repo-root `.venv` directly so `DYLD_*` survives on macOS (board 1520)."""
    venv_dir = root / ".venv"
    venv_bin = str(venv_dir / "bin")
    run_env["VIRTUAL_ENV"] = str(venv_dir)
    path_parts = [p for p in run_env.get("PATH", "").split(os.pathsep) if p]
    if not path_parts or path_parts[0] != venv_bin:
        run_env["PATH"] = os.pathsep.join([venv_bin, *path_parts])


def build_pytest_command(
    run: PlannedRun,
    *,
    plugins: Sequence[str],
    left_out: Sequence[str],
    reuse_db_arg: Sequence[str],
    xdist_workers: int = 0,
    python_exe: str = "python3",
    repo_root: Path | None = None,
) -> list[str]:
    del python_exe  # retained for signature compatibility; execs repo-root `.venv/bin/python` directly
    venv_python = str((repo_root or Path.cwd()) / ".venv" / "bin" / "python")
    xdist_args = ["-n", str(xdist_workers), "--dist=load"] if xdist_workers > 1 and run.group != "signals" else []
    tail = [*plugins, *left_out, "-o", "pythonhashseed=0", *reuse_db_arg, *xdist_args, *run.args]
    if run.directory == ".":
        return [venv_python, "-m", "pytest", *tail]
    if run.group == "signals":
        return [venv_python, "-c", SIGNALS_PRELOAD_SNIPPET, *tail]
    return [venv_python, "-m", "pytest", *tail]


def _configure_worker_db_env(run_env: dict[str, str], worker_name: str) -> None:
    """Bind a standalone pytest process to pre-provisioned `gwN` Postgres/ClickHouse/Kafka DBs."""
    run_env["PYTEST_XDIST_WORKER"] = worker_name
    run_env["CLICKHOUSE_DATABASE"] = f"posthog_test_{worker_name}"
    xdist_base = run_env.get("ENACT_XDIST_BASE_WORKER", "")
    if xdist_base:
        pg_user = run_env.get("PGUSER", "posthog")
        pg_pass = run_env.get("PGPASSWORD", pg_user)
        pg_host = run_env.get("PGHOST", "127.0.0.1")
        pg_port = run_env.get("PGPORT", "5432")
        run_env["PGDATABASE"] = f"posthog_{xdist_base}_{worker_name}"
        run_env["DATABASE_URL"] = (
            f"postgres://{pg_user}:{pg_pass}@{pg_host}:{pg_port}/posthog_{xdist_base}_{worker_name}"
        )


_PYTEST_FLAG_TAKES_VALUE = frozenset(
    {
        "-c",
        "--rootdir",
        "-m",
        "-k",
        "-p",
        "-o",
        "--override-ini",
        "--reruns",
        "--force-reruns",
        "--reruns-delay",
    }
)


_FORBIDDEN_CLASS_SPLIT_METHODS = frozenset(
    {"setUpClass", "tearDownClass", "setUpTestData", "setUpModule", "tearDownModule"}
)
_SHARED_FIXTURE_SCOPES = frozenset({"class", "module", "package", "session"})


def _fixture_has_shared_scope(decorator: ast.expr) -> bool:
    """Return True if a decorator is a pytest fixture with class/module/package/session scope."""
    if not isinstance(decorator, ast.Call):
        return False
    func = decorator.func
    is_fixture = (isinstance(func, ast.Name) and func.id == "fixture") or (
        isinstance(func, ast.Attribute) and func.attr == "fixture"
    )
    if not is_fixture:
        return False
    for kw in decorator.keywords:
        if kw.arg == "scope" and isinstance(kw.value, ast.Constant) and kw.value.value in _SHARED_FIXTURE_SCOPES:
            return True
    if decorator.args and isinstance(decorator.args[0], ast.Constant) and decorator.args[0].value in _SHARED_FIXTURE_SCOPES:
        return True
    return False


def _file_allows_class_split(path: Path) -> bool:
    """Return True only when a test file's AST shows no class/module shared setup or fixtures."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in _FORBIDDEN_CLASS_SPLIT_METHODS:
                return False
            if any(_fixture_has_shared_scope(dec) for dec in node.decorator_list):
                return False
    return True


def _require_per_worker_ch_dbs(worker_envs: Sequence[Mapping[str, str]]) -> None:
    """Fail closed if parallel workers would share a ClickHouse database."""
    seen: dict[str, int] = {}
    for idx, env in enumerate(worker_envs):
        db = (env.get("CLICKHOUSE_DATABASE") or "").strip()
        if not db:
            raise ValueError(f"worker gw{idx} is missing CLICKHOUSE_DATABASE; refusing parallel class split")
        if db in seen:
            raise ValueError(
                f"workers gw{seen[db]} and gw{idx} share CLICKHOUSE_DATABASE={db!r}; refusing parallel class split"
            )
        seen[db] = idx


_CLASS_SPLIT_ALLOWED_FILES = frozenset(
    {
        "posthog/session_recordings/queries/test/listing_recordings/test_session_recording_list_from_query.py",
        "products/session_replay/backend/queries/test/listing_recordings/test_session_recording_list_from_query.py",
    }
)


def _load_duration_cache_status(cache_path: Path) -> tuple[dict[str, int], str]:
    """Load read-only operand durations (ms) and return `(durations, status)`.

    `status` is one of `"ok"`, `"missing"`, `"unreadable"`, or `"invalid"`.
    """
    if not cache_path.is_file():
        return {}, "missing"
    try:
        text = cache_path.read_text(encoding="utf-8")
    except OSError:
        return {}, "unreadable"
    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        return {}, "invalid"
    if not isinstance(raw, Mapping):
        return {}, "invalid"
    out: dict[str, int] = {}
    for k, v in raw.items():
        if (
            isinstance(k, str)
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and math.isfinite(v)
            and v > 0
        ):
            out[k] = int(round(v))
    return out, "ok"


def _load_duration_cache(cache_path: Path | None) -> dict[str, int]:
    """Load read-only operand durations (ms); missing, corrupt, or non-finite entries are ignored."""
    if cache_path is None:
        return {}
    return _load_duration_cache_status(cache_path)[0]


def _resolve_duration_cache_path(env: Mapping[str, str]) -> Path | None:
    """Resolve an explicit read-only durations JSON path (never writes to shared host cache)."""
    explicit = (env.get("ENACT_PYTEST_TIMINGS_CACHE") or "").strip()
    if explicit:
        return Path(explicit)
    return None


def _unit_duration_ms(unit_key: str, operands: Sequence[str], durations_ms: Mapping[str, int]) -> int:
    """Look up duration (ms) for a partition unit, falling back from exact operands to file key."""
    if unit_key in durations_ms:
        return durations_ms[unit_key]
    total = 0
    for op in operands:
        if op in durations_ms:
            total += durations_ms[op]
    return total


def _group_operands_by_unit(
    operands: Sequence[str],
    *,
    group_by_class: bool = False,
    root: Path | None = None,
    allowed_class_split_files: frozenset[str] = _CLASS_SPLIT_ALLOWED_FILES,
) -> tuple[dict[str, list[str]], list[str]]:
    by_file_ops: dict[str, list[str]] = {}
    for op in operands:
        file_key = op.split("::", 1)[0]
        by_file_ops.setdefault(file_key, []).append(op)

    admitted_class_files: set[str] = set()
    if group_by_class:
        for file_key, ops in by_file_ops.items():
            if file_key not in allowed_class_split_files:
                continue
            if not all("::" in op for op in ops):
                continue
            if root is not None and not _file_allows_class_split(root / file_key):
                continue
            admitted_class_files.add(file_key)

    by_unit: dict[str, list[str]] = {}
    unit_order: list[str] = []
    for op in operands:
        parts = op.split("::")
        file_key = parts[0]
        if file_key in admitted_class_files and len(parts) >= 2:
            unit_key = f"{parts[0]}::{parts[1]}"
        else:
            unit_key = file_key
        if unit_key not in by_unit:
            by_unit[unit_key] = []
            unit_order.append(unit_key)
        by_unit[unit_key].append(op)
    return by_unit, unit_order


def _format_timings_cache_summary(
    cache_path: Path,
    status: str,
    durations_ms: Mapping[str, int],
    args: Sequence[str],
    *,
    group_by_class: bool = False,
    root: Path | None = None,
    allowed_class_split_files: frozenset[str] = _CLASS_SPLIT_ALLOWED_FILES,
) -> tuple[str, bool]:
    """Return `(message, is_warning)` describing timings cache load/match status for selected units."""
    if status != "ok":
        return (
            f"⚠ timings cache {cache_path}: {status}; falling back to input-order round-robin",
            True,
        )
    operands: list[str] = []
    value_next = False
    for arg in args:
        if value_next:
            value_next = False
        elif arg.startswith("-"):
            value_next = arg in _PYTEST_FLAG_TAKES_VALUE
        else:
            operands.append(arg)
    by_unit, unit_order = _group_operands_by_unit(
        operands,
        group_by_class=group_by_class,
        root=root,
        allowed_class_split_files=allowed_class_split_files,
    )
    total = len(unit_order)
    matched = sum(1 for k in unit_order if _unit_duration_ms(k, by_unit[k], durations_ms) > 0)
    if matched == 0:
        return (
            f"⚠ timings cache {cache_path}: 0/{total} selected units matched; falling back to input-order round-robin",
            True,
        )
    return (
        f"ℹ timings cache {cache_path}: {matched}/{total} selected units matched (LPT)",
        False,
    )


MIN_PARALLEL_BUCKET_ESTIMATED_MS = 4000


def _partition_args_with_loads(
    args: Sequence[str],
    num_workers: int,
    file_durations_ms: Mapping[str, int] | None = None,
    *,
    group_by_class: bool = False,
    root: Path | None = None,
    allowed_class_split_files: frozenset[str] = _CLASS_SPLIT_ALLOWED_FILES,
) -> tuple[list[tuple[str, ...]], list[int] | None]:
    """Partition pytest operands into `<= num_workers` disjoint buckets and estimated loads (ms).

    Returns `(buckets, bucket_loads_ms)`. `bucket_loads_ms` is `None` when no operands matched
    `file_durations_ms` (input-order round-robin fallback) or when partitioning is skipped.
    """
    if num_workers <= 1:
        return [tuple(args)], None
    flags: list[str] = []
    operands: list[str] = []
    value_next = False
    for arg in args:
        if value_next:
            flags.append(arg)
            value_next = False
        elif arg.startswith("-"):
            flags.append(arg)
            value_next = arg in _PYTEST_FLAG_TAKES_VALUE
        else:
            operands.append(arg)

    by_unit, unit_order = _group_operands_by_unit(
        operands,
        group_by_class=group_by_class,
        root=root,
        allowed_class_split_files=allowed_class_split_files,
    )

    if len(unit_order) <= 1:
        return [tuple(args)], None
    bucket_count = min(num_workers, len(unit_order))
    durations = file_durations_ms or {}
    known_values = {
        k: _unit_duration_ms(k, by_unit[k], durations)
        for k in unit_order
    }
    matched = sorted(v for v in known_values.values() if v > 0)
    buckets: list[list[str]] = [[] for _ in range(bucket_count)]
    if not matched:
        for i, unit_key in enumerate(unit_order):
            buckets[i % bucket_count].extend(by_unit[unit_key])
        return [(*flags, *bucket) for bucket in buckets if bucket], None

    median_ms = matched[len(matched) // 2]
    # Sort descending by duration (median for unmatched when history exists), then by unit key.
    ranked = sorted(
        ((known_values[k] if known_values[k] > 0 else median_ms, k) for k in unit_order),
        key=lambda item: (-item[0], item[1]),
    )
    bucket_load: list[int] = [0] * bucket_count
    bucket_units: list[int] = [0] * bucket_count
    for dur_ms, unit_key in ranked:
        target = min(range(bucket_count), key=lambda i: (bucket_load[i], bucket_units[i], i))
        buckets[target].extend(by_unit[unit_key])
        bucket_load[target] += dur_ms
        bucket_units[target] += 1
    out_buckets: list[tuple[str, ...]] = []
    out_loads: list[int] = []
    for bucket, load in zip(buckets, bucket_load):
        if bucket:
            out_buckets.append((*flags, *bucket))
            out_loads.append(load)
    return out_buckets, out_loads


def _partition_args_for_parallel_workers(
    args: Sequence[str],
    num_workers: int,
    file_durations_ms: Mapping[str, int] | None = None,
    *,
    group_by_class: bool = False,
    root: Path | None = None,
    allowed_class_split_files: frozenset[str] = _CLASS_SPLIT_ALLOWED_FILES,
) -> list[tuple[str, ...]]:
    """Partition pytest operands into `<= num_workers` disjoint buckets using deterministic LPT.

    When `file_durations_ms` is empty/None (or no operands match history), units are assigned
    deterministically in input order across balanced buckets. When some operands match history,
    unmatched units receive the median of matched durations.

    When `group_by_class=True`, class-level splitting is admitted only for files in
    `allowed_class_split_files`, only when every operand for that file includes a `::Class`
    component (no mixed whole-file + class operands), and (when `root` is provided) only when
    `_file_allows_class_split(root / file_key)` passes.
    """
    buckets, _ = _partition_args_with_loads(
        args,
        num_workers,
        file_durations_ms,
        group_by_class=group_by_class,
        root=root,
        allowed_class_split_files=allowed_class_split_files,
    )
    return buckets


def _timings_filename(shard: int | str, group: str = "", run_id: str = "") -> str:
    """Return the timings JSON filename, scoped by `run_id` when present to avoid concurrent clobbering."""
    name = f"shard-{shard}" + (f"-{group}" if group else "")
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]+", "_", run_id).strip("_-") if run_id else ""
    if safe_run_id:
        return f"timings-{name}-{safe_run_id}.json"
    return f"timings-{name}.json"


def _prepare_timings_path(run_env: Mapping[str, str], group: str) -> Path | None:
    results_dir = run_env.get("ENACT_REPLAY_RESULTS", "")
    if not results_dir:
        return None
    try:
        shard_num = int(run_env.get("ENACT_SHARD_INDEX") or "1")
    except ValueError:
        shard_num = 1
    timings_name = _timings_filename(shard_num, group, run_env.get("ENACT_TIMINGS_RUN_ID", ""))
    tpath = Path(results_dir) / timings_name
    try:
        tpath.unlink()
    except OSError:
        pass
    return tpath


def execute_planned_runs(
    runs: Sequence[PlannedRun],
    *,
    root: Path,
    base_env: Mapping[str, str],
    plugins: Sequence[str],
    left_out: Sequence[str],
    reuse_db_arg: Sequence[str],
    services_active: bool,
    tz_ld_preload: str,
    product_endpoint: str,
    xdist_workers: int = 0,
    run_cmd_fn: Callable[[list[str], Path, Mapping[str, str]], int] | None = None,
    early_failure_annotation_limit: int = EARLY_FAILURE_ANNOTATION_LIMIT,
) -> int:
    """Execute planned pytest runs (with parallel recording fan-out when applicable) and propagate exit codes."""

    def _default_run_cmd(cmd: list[str], cwd: Path, env: Mapping[str, str]) -> int:
        return subprocess.run(cmd, cwd=str(cwd), env=dict(env), close_fds=True, check=False).returncode

    def _run_captured(cmd: list[str], cwd: Path, env: Mapping[str, str], out_path: Path, err_path: Path) -> int:
        with out_path.open("wb") as out_f, err_path.open("wb") as err_f:
            return subprocess.run(
                cmd,
                cwd=str(cwd),
                env=dict(env),
                stdout=out_f,
                stderr=err_f,
                close_fds=True,
                check=False,
            ).returncode

    runner = run_cmd_fn or _default_run_cmd
    overall = 0
    emitted_early_failures = 0
    failed_group_recaps: list[str] = []
    with tempfile.TemporaryDirectory(prefix="enact-pytest-disp-") as disp_dir:
        def _handle_result(
            target_run: PlannedRun,
            code: int,
            run_env: Mapping[str, str],
            disposition_path: Path,
            timings_path: Path | None,
            timings_run_id: str,
        ) -> int:
            nonlocal emitted_early_failures
            try:
                if code == 0 and timings_path is not None:
                    emit_clean_target_ms(timings_path, target_run.directory, expected_run_id=timings_run_id)
                failure_detail = ""
                if code == 5:
                    disp = evaluate_empty_collection_disposition(disposition_path, expected_group=target_run.group)
                    if disp.accepted:
                        reasons_summary = ", ".join(f"{k}={v}" for k, v in sorted(disp.reasons.items()))
                        print(
                            f"⊘ pytest [{target_run.group}] in {target_run.directory}: expected CI exclusion "
                            f"(collected={disp.collected}, selected={disp.selected}, "
                            f"deselected={disp.deselected}, reasons={reasons_summary})",
                            flush=True,
                        )
                        code = 0
                    else:
                        detail = (
                            f" (disposition={disp.disposition}, collected={disp.collected}, "
                            f"selected={disp.selected}, deselected={disp.deselected}, "
                            f"unexplained={disp.unexplained_deselected})"
                            if disp.disposition not in ("missing", "invalid", "group_mismatch")
                            else ""
                        )
                        failure_detail = f"collected no tests from its targets{detail}"
                        print(
                            f"✗ pytest [{target_run.group}] in {target_run.directory} {failure_detail}",
                            file=sys.stderr,
                        )
                if code != 0:
                    failed_tests: list[FailedTestSummary] = []
                    if timings_path is not None:
                        try:
                            report = json.loads(timings_path.read_text(encoding="utf-8"))
                        except (OSError, ValueError, TypeError):
                            report = None
                        if isinstance(report, Mapping):
                            failed_tests = extract_final_failed_tests(report, target_run.directory, expected_run_id=timings_run_id)
                    recap_title, recap_msg = format_early_group_failure(
                        target_run,
                        exit_code=code,
                        env=run_env,
                        failed_tests=failed_tests,
                        detail=failure_detail,
                    )
                    first_line = _truncate_utf8_escaped(
                        recap_msg.splitlines()[0] if recap_msg else f"exit={code}",
                        escape_fn=lambda s: s,
                        max_bytes=EARLY_FAILURE_MESSAGE_MAX_BYTES,
                    )
                    failed_group_recaps.append(f"  - [{recap_title}]: {first_line}")
                    if emitted_early_failures < early_failure_annotation_limit:
                        emit_early_group_failure(
                            target_run,
                            exit_code=code,
                            env=run_env,
                            timings_path=timings_path,
                            expected_run_id=timings_run_id,
                            detail=failure_detail,
                        )
                        emitted_early_failures += 1
                return code
            finally:
                if timings_path is not None and timings_run_id:
                    try:
                        timings_path.unlink(missing_ok=True)
                    except OSError:
                        pass

        if run_cmd_fn is None:
            check_code = runner(
                ["python3", str(root / "showcase" / "scripts" / "backend_runtime.py"), "check"],
                root,
                base_env,
            )
            if check_code != 0:
                return check_code

        try:
            for idx, run in enumerate(runs):
                run_env = dict(base_env)
                if tz_ld_preload:
                    run_env["LD_PRELOAD"] = tz_ld_preload
                if (run.directory != "." or run.group in ("products", "products_load_all_sources")) and product_endpoint:
                    run_env["OBJECT_STORAGE_ENDPOINT"] = product_endpoint

                # Controller-less parallel bucket split: when xdist_workers > 1 (non-signals) and
                # either ENACT_FOOTPRINT_DIR is set (recording fan-out) or ENACT_PYTEST_TIMINGS_CACHE
                # is set (non-recording LPT split avoiding xdist controller RSS overhead), run N
                # standalone single-process pytest workers (gw0..gw{N-1}) over disjoint partitions.
                is_recording = bool(run_env.get("ENACT_FOOTPRINT_DIR"))
                timings_cache_path = _resolve_duration_cache_path(run_env)
                if xdist_workers > 1 and run.group != "signals" and (is_recording or timings_cache_path is not None):
                    class_split = run_env.get("ENACT_PYTEST_CLASS_SPLIT") == "1"
                    durations_ms: dict[str, int] = {}
                    if timings_cache_path is not None:
                        resolved_cache = (
                            timings_cache_path if timings_cache_path.is_absolute() else root / timings_cache_path
                        )
                        durations_ms, cache_status = _load_duration_cache_status(resolved_cache)
                        msg, is_warning = _format_timings_cache_summary(
                            timings_cache_path,
                            cache_status,
                            durations_ms,
                            run.args,
                            group_by_class=class_split,
                            root=root,
                        )
                        print(msg, file=sys.stderr if is_warning else sys.stdout, flush=True)
                    buckets, bucket_loads_ms = _partition_args_with_loads(
                        run.args,
                        xdist_workers,
                        durations_ms,
                        group_by_class=class_split,
                        root=root,
                    )
                    if (
                        len(buckets) > 1
                        and bucket_loads_ms is not None
                        and min(bucket_loads_ms) < MIN_PARALLEL_BUCKET_ESTIMATED_MS
                    ):
                        min_load_ms = min(bucket_loads_ms)
                        print(
                            f"ℹ pytest [{run.group}] in {run.directory}: lighter bucket estimated at "
                            f"{min_load_ms}ms (< {MIN_PARALLEL_BUCKET_ESTIMATED_MS}ms boot overhead); "
                            f"running with 1 worker",
                            flush=True,
                        )
                        buckets = [tuple(run.args)]
                    if len(buckets) > 1:
                        worker_kind = "parallel recording workers" if is_recording else "parallel workers"
                        print(
                            f"▶ pytest [{run.group}] in {run.directory}: {len(run.args)} arguments across "
                            f"{len(buckets)} {worker_kind} (gw0..gw{len(buckets) - 1})",
                            flush=True,
                        )
                        worker_specs: list[tuple[PlannedRun, list[str], dict[str, str], Path, Path | None, str, Path, Path]] = []
                        for w_idx, bucket_args in enumerate(buckets):
                            worker_name = f"gw{w_idx}"
                            w_group = f"{run.group}-{worker_name}" if run.group else worker_name
                            w_run = PlannedRun(w_group, run.directory, bucket_args)
                            w_env = dict(run_env)
                            w_env["ENACT_PYTEST_GROUP"] = w_group
                            w_disp = Path(disp_dir) / f"group-{idx}-{worker_name}.json"
                            w_tid = uuid.uuid4().hex
                            w_env["ENACT_PYTEST_DISPOSITION_FILE"] = str(w_disp)
                            w_env["ENACT_TIMINGS_RUN_ID"] = w_tid
                            _configure_worker_db_env(w_env, worker_name)
                            w_timings = _prepare_timings_path(w_env, w_group)
                            _configure_venv_env(w_env, root)
                            w_env["ENACT_PYTEST_STARTED_NS"] = str(time.time_ns())
                            w_cmd = build_pytest_command(
                                w_run,
                                plugins=plugins,
                                left_out=left_out,
                                reuse_db_arg=reuse_db_arg,
                                xdist_workers=0,
                                repo_root=root,
                            )
                            w_cwd = root if w_run.directory == "." else root / w_run.directory
                            w_out = Path(disp_dir) / f"group-{idx}-{worker_name}.stdout"
                            w_err = Path(disp_dir) / f"group-{idx}-{worker_name}.stderr"
                            worker_specs.append((w_run, w_cmd, w_cwd, w_env, w_disp, w_timings, w_tid, w_out, w_err))

                        if class_split:
                            _require_per_worker_ch_dbs([spec[3] for spec in worker_specs])
                        fatal_code = 0
                        with concurrent.futures.ThreadPoolExecutor(max_workers=len(worker_specs)) as pool:
                            futures = {}
                            for spec in worker_specs:
                                w_run, w_cmd, w_cwd, w_env, _w_disp, _w_timings, _w_tid, w_out, w_err = spec
                                if run_cmd_fn is not None:
                                    fut = pool.submit(run_cmd_fn, w_cmd, w_cwd, w_env)
                                else:
                                    fut = pool.submit(_run_captured, w_cmd, w_cwd, w_env, w_out, w_err)
                                futures[fut] = spec
                            for fut in concurrent.futures.as_completed(futures):
                                w_run, _w_cmd, _w_cwd, w_env, w_disp, w_timings, w_tid, w_out, w_err = futures[fut]
                                code = fut.result()
                                if run_cmd_fn is None:
                                    if w_out.is_file() and w_out.stat().st_size > 0:
                                        sys.stdout.flush()
                                        sys.stdout.buffer.write(w_out.read_bytes())
                                        sys.stdout.buffer.flush()
                                    if w_err.is_file() and w_err.stat().st_size > 0:
                                        sys.stderr.flush()
                                        sys.stderr.buffer.write(w_err.read_bytes())
                                        sys.stderr.buffer.flush()
                                code = _handle_result(w_run, code, w_env, w_disp, w_timings, w_tid)
                                if code in (2, 3, 4) and fatal_code == 0:
                                    fatal_code = code
                                elif code != 0:
                                    overall = code
                        if fatal_code:
                            return fatal_code
                        continue
                    # Single-worker fallback (single-file shard or lighter bucket < boot overhead).
                    if is_recording or services_active:
                        _configure_worker_db_env(run_env, "gw0")
                    effective_xdist = 0
                else:
                    effective_xdist = xdist_workers

                if len(runs) > 1:
                    print(f"▶ pytest [{run.group}] in {run.directory}: {len(run.args)} arguments", flush=True)
                disposition_path = Path(disp_dir) / f"group-{idx}.json"
                timings_run_id = uuid.uuid4().hex
                run_env["ENACT_PYTEST_GROUP"] = run.group
                run_env["ENACT_PYTEST_DISPOSITION_FILE"] = str(disposition_path)
                run_env["ENACT_TIMINGS_RUN_ID"] = timings_run_id
                if run.directory != "." and run.group == "signals":
                    existing_pp = run_env.get("PYTHONPATH", "")
                    run_env["PYTHONPATH"] = f"{root}:{existing_pp}" if existing_pp else str(root)
                    if xdist_workers > 1:
                        # signals runs serially for SIGNALS_PRELOAD_SNIPPET; reuse pre-provisioned gw0 DBs.
                        _configure_worker_db_env(run_env, "gw0")

                timings_path = _prepare_timings_path(run_env, run.group)
                _configure_venv_env(run_env, root)
                run_env["ENACT_PYTEST_STARTED_NS"] = str(time.time_ns())
                cmd = build_pytest_command(
                    run,
                    plugins=plugins,
                    left_out=left_out,
                    reuse_db_arg=reuse_db_arg,
                    xdist_workers=effective_xdist,
                    repo_root=root,
                )
                run_cwd = root if run.directory == "." else root / run.directory
                code = runner(cmd, run_cwd, run_env)

                if services_active and len(runs) > 1 and xdist_workers <= 1 and base_env.get("ENVE_SERVICE_CLICKHOUSE_PORT"):
                    ch_db = base_env.get("CLICKHOUSE_DATABASE", "")
                    baseline = base_env.get("ENACT_CH_MAT_BASELINE_FILE", "")
                    if ch_db and baseline and Path(baseline).is_file() and Path(baseline).stat().st_size > 0:
                        runner(
                            [
                                "python3",
                                str(root / "showcase" / "pytest_plugins" / "pytest_snapshot_worker.py"),
                                "cleanup-clickhouse",
                                ch_db,
                                baseline,
                            ],
                            root,
                            base_env,
                        )
                    else:
                        baseline_exists = "yes" if (baseline and Path(baseline).is_file() and Path(baseline).stat().st_size > 0) else "no"
                        print(
                            f"pytest_snapshot_worker: inter-product ClickHouse cleanup skipped in "
                            f"run_sharded_pytest.sh after [{run.group}]: "
                            f"CLICKHOUSE_DATABASE={ch_db or '<unset>'} "
                            f"baseline_exists={baseline_exists} ({baseline or '<unset>'})",
                            file=sys.stderr,
                        )

                code = _handle_result(run, code, run_env, disposition_path, timings_path, timings_run_id)
                if code in (2, 3, 4):
                    return code
                if code != 0:
                    overall = code
        finally:
            if len(runs) > 1 and failed_group_recaps:
                recap_lines = failed_group_recaps[:EARLY_FAILURE_ANNOTATION_LIMIT]
                extra = len(failed_group_recaps) - len(recap_lines)
                print("✗ failed pytest group(s):", file=sys.stderr, flush=True)
                for line in recap_lines:
                    print(line, file=sys.stderr, flush=True)
                if extra > 0:
                    print(f"  - (+{extra} more failed group(s))", file=sys.stderr, flush=True)
    return overall


def _install_compiled_modules(root: Path) -> None:
    # Tests load this file by its path, without its folder on `sys.path`.
    import compiled_modules

    started = time.monotonic()
    try:
        count = compiled_modules.install(root)
    except (OSError, EOFError, tarfile.TarError) as exc:
        print(f"run_sharded_pytest: compiled modules not used: {exc}", file=sys.stderr, flush=True)
        return
    if count is not None:
        took = time.monotonic() - started
        print(f"run_sharded_pytest: {count} compiled modules in {took:.1f}s", file=sys.stderr, flush=True)


def apply_pytest_unset_env(env: dict[str, str]) -> list[str]:
    """Unset env vars listed in `ENACT_PYTEST_UNSET_ENV` after DB provisioning.

    Lets a component (e.g. `py_cdp` unsetting `CDP_API_URL`) keep its declared
    enve.cue environment intact during `--provision-db` / `pg-template key` /
    cold bootstrap while ensuring pytest and Django see those variables unset.
    """
    raw = env.get("ENACT_PYTEST_UNSET_ENV", "").strip()
    if not raw:
        return []
    removed: list[str] = []
    for name in re.split(r"[,\s]+", raw):
        if name and env.pop(name, None) is not None:
            removed.append(name)
    return removed


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path.cwd()
    env = dict(os.environ)

    # Environment hygiene
    env.pop("LD_PRELOAD", None)
    env.pop("AWS_ENDPOINT_URL", None)
    env.pop("AWS_ENDPOINT_URL_S3", None)
    env["PATH"] = f"{root / 'bin'}:{env.get('PATH', '')}"

    shard = env.get("ENACT_SHARD_INDEX") or env.get("SHARD") or "1"
    env["PYTHONPATH"] = build_pythonpath(root, env)
    configure_placeholder_dist_env(root, env)
    env["POSTHOG_REPO_ROOT"] = str(root)
    env.setdefault("ENACT_REPLAY_RESULTS", str(root / ".enact" / "state" / "pytest"))

    tzdir = resolve_tzdir(root, env)
    if tzdir:
        env["TZDIR"] = tzdir

    plugins = build_plugins(env)

    # Validate target args early (before touching services/files)
    try:
        targets = resolve_targets(args, env, shard)
    except TargetResolutionError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    services_active = is_services_active(env)
    if services_active:
        pg_host = env.get("PGHOST") or "127.0.0.1"
        pg_port = env["PGPORT"]
        pg_user = env.get("PGUSER") or "posthog"
        env["PGHOST"] = pg_host
        env["PGPORT"] = pg_port
        env["PGUSER"] = pg_user
        env["PGPASSWORD"] = "posthog"
        env["POSTHOG_DB_USER"] = pg_user
        env["POSTHOG_DB_PASSWORD"] = "posthog"
        env["POSTHOG_POSTGRES_PORT"] = pg_port
        env["POSTHOG_POSTGRES_HOST"] = pg_host
        _bootstrap_postgres_if_unmanaged(env)

    ensure_needed_files(root, env)

    xdist_workers = resolve_xdist_workers(env)

    if services_active:
        if xdist_workers > 1:
            provision_xdist_databases(root, env, shard, xdist_workers)
        else:
            worker_id = provision_worker_databases(root, env, shard)
            baseline_file = root / ".enact" / "state" / f"ch-mat-baseline-{worker_id}.json"
            env["ENACT_CH_MAT_BASELINE_FILE"] = str(baseline_file)
            baseline_file.unlink(missing_ok=True)
            env["WAREHOUSE_SOURCES_DATABASE_URL"] = (
                f"postgres://{env['PGUSER']}:{env.get('PGPASSWORD', 'posthog')}"
                f"@{env['PGHOST']}:{env['PGPORT']}/test_posthog_{worker_id}"
            )
        _maybe_generate_shard_rsa_keys(root, env)

    apply_pytest_unset_env(env)

    env.pop("LD_PRELOAD", None)
    os_name = detect_os_name(env)
    tz_ld_preload = maybe_build_tz_shim(root, env, os_name)

    for key, default in (
        ("PYTHONNODEBUGRANGES", "1"),
        ("PYTHONDONTWRITEBYTECODE", "1"),
        ("MALLOC_ARENA_MAX", "2"),
        ("MALLOC_TRIM_THRESHOLD_", "131072"),
        ("MALLOC_MMAP_THRESHOLD_", "131072"),
        ("PYTHON_GC_THRESHOLD_0", "10000"),
        ("PYTHON_GC_THRESHOLD_1", "10"),
        ("PYTHON_GC_THRESHOLD_2", "10"),
        ("AWS_DEFAULT_REGION", "us-east-1"),
        ("AWS_REGION", "us-east-1"),
        ("AWS_S3_ADDRESSING_STYLE", "path"),
    ):
        env.setdefault(key, default)

    targets, left_out, dropped = filter_macos_targets(targets, root, os_name)
    for target in dropped:
        print(f"⊘ {target}: left out on macOS (chdb won't load there, U31)", file=sys.stderr)
    if not targets:
        print(f"⊘ run_sharded_pytest.sh: shard {shard}'s every target is left out on macOS", file=sys.stderr)
        return 0

    _install_compiled_modules(root)

    if env.get("ENACT_COLLECT_ONLY", "0") == "1":
        collect_env = dict(env)
        if tz_ld_preload:
            collect_env["LD_PRELOAD"] = tz_ld_preload
        cmd = [
            "python3",
            "showcase/scripts/backend_runtime.py",
            "exec",
            "uv",
            "run",
            "--no-sync",
            "python",
            "-m",
            "pytest",
            *plugins,
            *left_out,
            "-o",
            "pythonhashseed=0",
            "--collect-only",
            "-q",
            *targets,
        ]
        return subprocess.run(cmd, cwd=str(root), env=collect_env, close_fds=True, check=False).returncode

    plan_res = subprocess.run(
        ["python3", "showcase/scripts/product_pytest.py", "-"],
        input="\n".join(targets) + "\n",
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        close_fds=True,
        check=True,
    )
    runs = parse_planned_runs(plan_res.stdout)
    if not runs:
        print(
            f"✗ run_sharded_pytest.sh: product_pytest.py planned no pytest run for {len(targets)} target(s)",
            file=sys.stderr,
        )
        return 1

    clamped_stack = clamp_stack_rlimit()
    if clamped_stack is not None:
        old_soft, new_soft = clamped_stack
        old_label = "unlimited" if old_soft == resource.RLIM_INFINITY else f"{old_soft} bytes"
        print(
            f"run_sharded_pytest: clamped RLIMIT_STACK from {old_label} to {new_soft} bytes for Linux 8 MiB parity",
            file=sys.stderr,
            flush=True,
        )

    reuse_db_arg = ["--reuse-db"] if services_active else []
    product_endpoint = product_object_storage_endpoint(env.get("OBJECT_STORAGE_ENDPOINT"))
    return execute_planned_runs(
        runs,
        root=root,
        base_env=env,
        plugins=plugins,
        left_out=left_out,
        reuse_db_arg=reuse_db_arg,
        services_active=services_active,
        tz_ld_preload=tz_ld_preload,
        product_endpoint=product_endpoint,
        xdist_workers=xdist_workers,
    )


if __name__ == "__main__":
    raise SystemExit(main())

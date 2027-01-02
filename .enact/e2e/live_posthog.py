#!/usr/bin/env python3
# ruff: noqa: T201 -- CLI tool; the calling scripts read its stdout
"""Python orchestration for live PostHog stacks (run_e2e_tests.sh, run_mcp_integration.sh).

Replaces the bash flock / readiness / migration / worker-sizing logic that previously
lived in live_posthog.sh and run_e2e_tests.sh:
  - Uses fcntl.flock on O_CLOEXEC descriptors with subprocess(..., close_fds=True) so
    child processes and background daemons never inherit lock FDs (eliminating the bash
    FD-7 inheritance deadlock).
  - Preserves 100% of the ENACT_TEMPLATE_SNAPSHOT_DIR (1e85fa03a) and B4a per-key
    template_lock.sh contracts.
  - Caps Playwright E2E workers to PW=2 when effective CPUs <= 4, bounded by
    min(ENACT_WORKER_CPUS, live_cpus), and logs CPU inputs + chosen workers.
"""

from __future__ import annotations

import os
import re
import sys
import json
import math
import time
import fcntl
import random
import shutil
import socket
import hashlib
import argparse
import tempfile
import contextlib
import subprocess
import dataclasses
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
SHOWCASE_SCRIPTS_DIR = SCRIPTS_DIR.parent.parent / "showcase" / "scripts"
for _p in (SCRIPTS_DIR, SHOWCASE_SCRIPTS_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import live_migrate_cache as _lmc  # noqa: E402

# ---------------------------------------------------------------------------
# Snapshot root & file locking (no FD inheritance to children)
# ---------------------------------------------------------------------------


def resolve_snapshot_root(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the PostHog database snapshot root with the exact snapshot_root.sh precedence:

    1. Explicit SNAPSHOT_ROOT (if already set by caller)
    2. Explicit ENACT_TEMPLATE_SNAPSHOT_DIR
    3. Managed self-hosted runner with writable $ENACT_HOST_CACHE/repo:
         $ENACT_HOST_CACHE/repo/pg-templates
    4. Hosted / local fallback:
         $HOME/.cache/enact/snapshots
    """
    e = os.environ if env is None else env
    if e.get("SNAPSHOT_ROOT"):
        return Path(e["SNAPSHOT_ROOT"])
    if e.get("ENACT_TEMPLATE_SNAPSHOT_DIR"):
        return Path(e["ENACT_TEMPLATE_SNAPSHOT_DIR"])
    host = (e.get("ENACT_HOST_CACHE") or "").rstrip("/")
    if host:
        repo_dir = Path(host) / "repo"
        if repo_dir.is_dir() and os.access(repo_dir, os.W_OK):
            return repo_dir / "pg-templates"
    home = (e.get("HOME") or os.path.expanduser("~")).rstrip("/")
    return Path(home) / ".cache" / "enact" / "snapshots"


def _count_pointer_keys(root: Path, store: str) -> int:
    store_dir = root / store
    if not store_dir.is_dir():
        return 0
    return sum(
        1
        for entry in store_dir.iterdir()
        if entry.is_dir() and _lmc._parse_pointer(entry) is not None
    )


def _all_restored_keys_present(snapshot_root: Path, restored_root: Path) -> bool:
    if not restored_root.is_dir():
        return False
    saw_key = False
    for store in ("live-v1", "ch-v1"):
        source_store = restored_root / store
        for source in sorted(source_store.iterdir()) if source_store.is_dir() else ():
            generation = _lmc._parse_pointer(source) if source.is_dir() else None
            if generation is None:
                continue
            saw_key = True
            if not (snapshot_root / store / source.name).exists():
                return False
    return saw_key


def install_compiled_modules(repo: Path) -> int:
    """Unpack test_db:template's compiled-modules.tar once per checkout (best-effort)."""
    try:
        import compiled_modules as _cm  # noqa: PLC0415

        t0 = time.monotonic()
        archives = list((repo / _cm.TEMPLATES).glob(f"*/{_cm.ARCHIVE_NAME}"))
        if not archives:
            print("e2e_compiled_modules: archive absent", file=sys.stderr)
            return 0
        count = _cm.install(repo)
        elapsed = time.monotonic() - t0
        if count is None:
            print("e2e_compiled_modules: already installed", file=sys.stderr)
        else:
            print(f"e2e_compiled_modules: unpacked {count} compiled modules in {elapsed:.2f}s", file=sys.stderr)
    except Exception as exc:
        print(f"e2e_compiled_modules: skipped ({exc})", file=sys.stderr)
    return 0


def adopt_restored_snapshots(snapshot_root: Path, restored_root: Path) -> list[str]:
    """Copy the generations CI restored under ``restored_root`` into a host-owned root.

    actions/cache restores ``.enact/state/restored-live-snapshots`` relative to the checkout so
    both hosted and self-hosted runners unpack to the same checkout-relative path regardless of
    checkout depth (Board 353). Existing keys are never touched, and readers verify the manifest
    as for any other generation, so a bad copy only falls back to migrating.
    """
    adopted: list[str] = []
    if not restored_root.is_dir() or restored_root.resolve() == snapshot_root.resolve():
        return adopted
    for store in ("live-v1", "ch-v1"):
        source_store = restored_root / store
        for source in sorted(source_store.iterdir()) if source_store.is_dir() else ():
            generation = _lmc._parse_pointer(source) if source.is_dir() else None
            target = snapshot_root / store / source.name
            if generation is None or target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            # Staged beside the stores, where no reader looks for keys; the rename publishes it whole.
            stage = Path(tempfile.mkdtemp(prefix=".adopt-", dir=snapshot_root))
            try:
                stage.chmod(0o755)
                shutil.copytree(generation, stage / generation.name)
                shutil.copyfile(source / _lmc._POINTER_NAME, stage / _lmc._POINTER_NAME)
                stage.rename(target)
            except OSError as error:
                # Another job published the key first, or the copy failed: migrating still works.
                print(f"live-snapshots: did not adopt {store}/{source.name}: {error}", file=sys.stderr)
                continue
            finally:
                shutil.rmtree(stage, ignore_errors=True)
            _lmc.touch_generation_activity(target / generation.name)
            adopted.append(f"{store}/{source.name}")
    return adopted


@contextlib.contextmanager
def exclusive_file_lock(lock_path: Path) -> Iterator[int]:
    """Acquire an exclusive flock on lock_path with O_CLOEXEC set.

    Because O_CLOEXEC is set (and os.set_inheritable(fd, False) is enforced), child
    processes spawned via subprocess.run(..., close_fds=True) never inherit the lock FD.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(str(lock_path), flags, 0o644)
    try:
        os.set_inheritable(fd, False)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# GeoIP MMDB pin & sidecar validation
# ---------------------------------------------------------------------------

PINNED_GEOIP_SHA256 = "818a6606dbe8aadecf5fbd460e5989bd626e33ae06de1e387fe5ccc76b04dcaa"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_copy_file(src: Path, dst: Path) -> None:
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


def _ensure_geoip_sidecar(meta_path: Path, cached_meta: Path | None = None) -> None:
    if meta_path.is_file() and meta_path.stat().st_size > 0:
        return
    if cached_meta is not None and cached_meta.is_file() and cached_meta.stat().st_size > 0:
        _atomic_copy_file(cached_meta, meta_path)
        return
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{meta_path.name}.tmp.", dir=str(meta_path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write('{ "date": "pinned" }\n')
        os.chmod(tmp, 0o644)
        tmp.replace(meta_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ensure_geoip(
    repo: Path,
    env: Mapping[str, str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> Path:
    """Ensure share/GeoLite2-City.mmdb (pin-verified) and share/GeoLite2-City.json exist.

    Reuses an already-restored workspace copy or versioned `$ENACT_HOST_CACHE/shared` copy
    without invoking `bin/download-mmdb`. Fails closed if `bin/download-mmdb` omits either
    the MMDB file or its `.json` sidecar or produces a SHA-256 mismatch.
    """
    run_fn = _run if runner is None else runner
    e = os.environ if env is None else env
    mmdb = repo / "share" / "GeoLite2-City.mmdb"
    meta = repo / "share" / "GeoLite2-City.json"
    expected_sha = (e.get("ENACT_GEOIP_SHA256") or PINNED_GEOIP_SHA256).strip().lower()
    host_cache = (e.get("ENACT_HOST_CACHE") or "").strip()
    cached_mmdb = Path(host_cache) / "shared" / f"GeoLite2-City-{expected_sha[:16]}.mmdb" if host_cache else None
    cached_meta = Path(host_cache) / "shared" / f"GeoLite2-City-{expected_sha[:16]}.json" if host_cache else None

    def _matches_pin(path: Path) -> bool:
        return path.is_file() and path.stat().st_size > 0 and _sha256_file(path) == expected_sha

    lock_path = repo / ".enact" / "state" / "locks" / "geoip.flock"
    with exclusive_file_lock(lock_path):
        if mmdb.is_file():
            if _matches_pin(mmdb):
                _ensure_geoip_sidecar(meta, cached_meta)
                print(
                    f"live_posthog: geoip hit ({mmdb} + sidecar, pin {expected_sha[:12]})",
                    file=sys.stderr,
                )
                return mmdb
            mmdb.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)

        if cached_mmdb is not None and cached_mmdb.is_file():
            if _matches_pin(cached_mmdb):
                _atomic_copy_file(cached_mmdb, mmdb)
                _ensure_geoip_sidecar(meta, cached_meta)
                print(
                    f"live_posthog: geoip host-cache hit ({cached_mmdb} -> {mmdb}, pin {expected_sha[:12]})",
                    file=sys.stderr,
                )
                return mmdb
            cached_mmdb.unlink(missing_ok=True)
            if cached_meta is not None:
                cached_meta.unlink(missing_ok=True)

        try:
            run_fn(["bash", "bin/download-mmdb"], cwd=repo, env=e, check=True)
        except BaseException:
            mmdb.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise

        if not _matches_pin(mmdb):
            actual_sha = _sha256_file(mmdb) if (mmdb.is_file() and mmdb.stat().st_size > 0) else "<missing-or-empty>"
            mmdb.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise RuntimeError(f"GeoLite2-City.mmdb failed pin verification: got {actual_sha}, expected {expected_sha}")
        if not meta.is_file() or meta.stat().st_size == 0:
            mmdb.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise RuntimeError(f"GeoLite2-City.json sidecar missing or empty after bin/download-mmdb: {meta}")
        if cached_mmdb is not None:
            _atomic_copy_file(mmdb, cached_mmdb)
            if cached_meta is not None:
                _atomic_copy_file(meta, cached_meta)
        return mmdb


# Exact blobs pre-warmed by upstream Dockerfile:212-214 so restricted-egress E2E runs
# never fetch openaipublic.blob.core.windows.net at runtime (Board 358).
# Cache filenames are sha1(url).hexdigest() per tiktoken.load.read_file_cached.
PINNED_TIKTOKEN_BLOBS: tuple[tuple[str, str, str, str], ...] = (
    (
        "o200k_base",
        "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
        "fb374d419588a4632f3f557e76b4b70aebbca790",
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    ),
    (
        "cl100k_base",
        "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken",
        "9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ),
)


def _tiktoken_local_candidates(
    name: str,
    cache_key: str,
    env: Mapping[str, str],
) -> list[Path]:
    candidates: list[Path] = []
    host_cache = (env.get("ENACT_HOST_CACHE") or "").strip()
    if host_cache:
        candidates.append(Path(host_cache) / "shared" / "tiktoken-cache" / cache_key)
    candidates.append(Path.home() / ".cache" / "enact" / "tiktoken-cache" / cache_key)
    cargo_homes: list[Path] = []
    if env.get("CARGO_HOME"):
        cargo_homes.append(Path(env["CARGO_HOME"]))
    default_cargo = Path.home() / ".cargo"
    if default_cargo not in cargo_homes:
        cargo_homes.append(default_cargo)
    for ch in cargo_homes:
        reg_src = ch / "registry" / "src"
        if reg_src.is_dir():
            candidates.extend(sorted(reg_src.glob(f"*/tiktoken-rs-*/assets/{name}.tiktoken")))
    return candidates


def ensure_tiktoken(
    repo: Path,
    env: Mapping[str, str] | None = None,
    *,
    opener: Callable[..., bytes] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Path:
    """Ensure pin-verified o200k_base and cl100k_base blobs exist in TIKTOKEN_CACHE_DIR.

    Matches upstream Dockerfile:212-214. Reuses target dir, $ENACT_HOST_CACHE/shared,
    ~/.cache/enact/tiktoken-cache, or local Cargo tiktoken-rs assets before falling back
    to a SHA-256-verified download (3 tries with short pause; run strictly outside
    live_run's blocked proxy).
    """
    e = os.environ if env is None else env
    target_dir = Path(e.get("TIKTOKEN_CACHE_DIR") or (repo / ".enact" / "state" / "tiktoken-cache"))
    host_cache = (e.get("ENACT_HOST_CACHE") or "").strip()
    shared_dir = Path(host_cache) / "shared" / "tiktoken-cache" if host_cache else None
    user_cache_dir = Path.home() / ".cache" / "enact" / "tiktoken-cache"

    def _matches_pin(path: Path, expected_sha: str) -> bool:
        return path.is_file() and path.stat().st_size > 0 and _sha256_file(path) == expected_sha

    def _default_fetch(url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310
            return resp.read()

    fetch_fn = _default_fetch if opener is None else opener
    lock_path = repo / ".enact" / "state" / "locks" / "tiktoken.flock"
    target_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(lock_path):
        for name, url, cache_key, expected_sha in PINNED_TIKTOKEN_BLOBS:
            dest = target_dir / cache_key
            if dest.is_file():
                if _matches_pin(dest, expected_sha):
                    continue
                dest.unlink(missing_ok=True)

            copied = False
            for cand in _tiktoken_local_candidates(name, cache_key, e):
                if cand.is_file() and _matches_pin(cand, expected_sha):
                    _atomic_copy_file(cand, dest)
                    if shared_dir is not None and not (shared_dir / cache_key).is_file():
                        with contextlib.suppress(OSError):
                            _atomic_copy_file(dest, shared_dir / cache_key)
                    print(
                        f"live_posthog: tiktoken {name} local hit ({cand} -> {dest}, pin {expected_sha[:12]})",
                        file=sys.stderr,
                    )
                    copied = True
                    break
            if copied:
                continue

            data: bytes | None = None
            last_err: Exception | None = None
            for attempt in range(1, 4):
                try:
                    data = fetch_fn(url)
                    break
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    last_err = exc
                    if attempt < 3:
                        print(
                            f"live_posthog: tiktoken {name} fetch attempt {attempt}/3 failed ({exc}); retrying",
                            file=sys.stderr,
                        )
                        sleep_fn(float(attempt))
            if data is None:
                assert last_err is not None
                raise last_err
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise RuntimeError(
                    f"tiktoken blob {name} failed pin verification: got {actual_sha}, expected {expected_sha}"
                )
            fd, tmp_name = tempfile.mkstemp(prefix=f".{cache_key}.", dir=target_dir)
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp_path, dest)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            for mirror_dir in (shared_dir, user_cache_dir):
                if mirror_dir is not None:
                    with contextlib.suppress(OSError):
                        _atomic_copy_file(dest, mirror_dir / cache_key)
            print(
                f"live_posthog: tiktoken {name} downloaded & verified ({dest}, pin {expected_sha[:12]})",
                file=sys.stderr,
            )
    return target_dir


# ---------------------------------------------------------------------------
# E2E Playwright & Granian worker sizing (PW=2 cap on <= 4 effective CPUs)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class E2EWorkerPlan:
    reserved_cpus: str
    live_cpus: int
    effective_cpus: int
    pw_workers: int
    granian_workers: int

    def log_line(self) -> str:
        return (
            f"e2e: reserved_cpus={self.reserved_cpus} live_cpus={self.live_cpus} "
            f"effective_cpus={self.effective_cpus} PW_WORKERS={self.pw_workers} "
            f"GRANIAN_WORKERS={self.granian_workers}"
        )


def detect_live_cpus(
    cgroup_cpu_max_path: str | Path = "/sys/fs/cgroup/cpu.max",
    cpu_count_fn: Callable[[], int | None] = os.cpu_count,
) -> int:
    """Return the live available CPU count, respecting Linux cgroup v2 cpu.max."""
    raw = cpu_count_fn()
    cpus = raw if isinstance(raw, int) and raw >= 1 else 4
    try:
        text = Path(cgroup_cpu_max_path).read_text(encoding="utf-8").strip()
    except OSError:
        return cpus
    parts = text.split()
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        quota, period = int(parts[0]), int(parts[1])
        if period > 0:
            cg_cpus = max(1, quota // period)
            if cg_cpus < cpus:
                cpus = cg_cpus
    return cpus


_POSITIVE_NUM_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")


def compute_e2e_workers(
    reserved_cpus: str | int | float | None = None,
    live_cpus: int | None = None,
    playwright_override: str | int | None = None,
    granian_override: str | int | None = None,
) -> E2EWorkerPlan:
    """Compute Playwright and Granian worker counts for PostHog E2E.

    effective_cpus = min(ENACT_WORKER_CPUS, live_cpus) when ENACT_WORKER_CPUS is positive.
    When effective_cpus <= 4, Playwright workers are capped at 2 (1 on 1c) per G1 proof
    (229/230: PW=2 passes 37/37 under 4c/10GiB, PW=3 fails notebooks.spec.ts 0/3).
    """
    live = live_cpus if live_cpus is not None and live_cpus >= 1 else detect_live_cpus()
    reserved_str = "" if reserved_cpus is None else str(reserved_cpus).strip()
    effective = live
    reserved_label = "none"
    if reserved_str and _POSITIVE_NUM_RE.match(reserved_str):
        reserved_label = reserved_str
        reserved_int = int(reserved_str.split(".", 1)[0])
        if reserved_int >= 1 and reserved_int < effective:
            effective = reserved_int

    pw_override_str = "" if playwright_override is None else str(playwright_override).strip()
    if pw_override_str and pw_override_str.isdigit() and int(pw_override_str) >= 1:
        pw_workers = int(pw_override_str)
    elif effective <= 4:
        pw_workers = min(2, max(1, effective))
    else:
        pw_workers = min(6, max(1, (effective * 3) // 4))

    gr_override_str = "" if granian_override is None else str(granian_override).strip()
    if gr_override_str and gr_override_str.isdigit() and int(gr_override_str) >= 1:
        granian_workers = int(gr_override_str)
    else:
        granian_workers = min(4, max(1, effective // 2))

    return E2EWorkerPlan(
        reserved_cpus=reserved_label,
        live_cpus=live,
        effective_cpus=effective,
        pw_workers=pw_workers,
        granian_workers=granian_workers,
    )


# ---------------------------------------------------------------------------
# Ports & readiness probes
# ---------------------------------------------------------------------------


_LIVE_PORT_MIN = 20000
_LIVE_PORT_MAX = 28999
_LIVE_PORT_TTL_SEC = 7200.0


def _port_bindable(port: int) -> bool:
    for host in ("127.0.0.1", "0.0.0.0"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((host, port))
        except OSError:
            return False
    return True


def allocate_free_port(owner_pid: int | None = None, state_dir: Path | None = None) -> int:
    """Reserve a unique non-ephemeral TCP port in 20000..28999 across concurrent shards.

    Linux's ephemeral range (32768..60999) and macOS's (49152..65535) collide with
    outbound sockets and repeated `bind(0)` calls over the ~2 min E2E boot window.
    Locking a shared reservation table keyed by owner PID prevents both intra-shard
    and cross-shard collisions (e.g. concurrent E2E shards on ax102).
    """
    owner = owner_pid if owner_pid and owner_pid > 0 else os.getppid()
    root = state_dir or Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    lock_path = root / "enact-live-ports.lock"
    table_path = root / "enact-live-ports.json"
    now = time.time()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+") as lock_fd:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
            try:
                raw: dict[str, dict[str, float | int]] = {}
                if table_path.exists():
                    try:
                        loaded = json.loads(table_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            raw = loaded
                    except (OSError, json.JSONDecodeError):
                        raw = {}
                active: dict[str, dict[str, float | int]] = {}
                for k, v in raw.items():
                    if not isinstance(v, dict):
                        continue
                    pid = int(v.get("pid", 0) or 0)
                    ts = float(v.get("ts", 0.0) or 0.0)
                    if pid > 0 and (now - ts) < _LIVE_PORT_TTL_SEC and _default_pid_alive(pid):
                        active[str(k)] = {"pid": pid, "ts": ts}
                span = _LIVE_PORT_MAX - _LIVE_PORT_MIN + 1
                start = random.randrange(span)
                chosen: int | None = None
                for offset in range(span):
                    cand = _LIVE_PORT_MIN + ((start + offset) % span)
                    if str(cand) in active:
                        continue
                    if _port_bindable(cand):
                        chosen = cand
                        active[str(cand)] = {"pid": owner, "ts": now}
                        break
                tmp = table_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(active), encoding="utf-8")
                os.replace(tmp, table_path)
                if chosen is not None:
                    return chosen
            finally:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _default_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _default_http_probe(url: str, timeout: float = 2.0) -> bool:
    try:
        with _NO_REDIRECT_OPENER.open(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        # Matches `curl -s -o /dev/null <url>` (without -f or -L): any HTTP response (incl. 3xx) means ready.
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _default_tcp_probe(port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_ready(
    name: str,
    pid: int,
    port: int,
    url: str,
    tries: int = 480,
    interval: float = 0.25,
    *,
    timeout: float | None = None,
    pid_alive_fn: Callable[[int], bool] = _default_pid_alive,
    http_probe_fn: Callable[[str], bool] = _default_http_probe,
    tcp_probe_fn: Callable[[int], bool] = _default_tcp_probe,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait until <url> answers or <port> accepts, failing immediately if <pid> exits."""
    budget = float(timeout) if timeout is not None else float(max(1, tries)) * max(interval, 0.0)
    max_attempts = max(1, math.ceil(budget / interval)) if interval > 0 else max(1, tries)
    deadline = monotonic_fn() + budget
    for attempt in range(max_attempts):
        if attempt > 0 and monotonic_fn() >= deadline:
            break
        if not pid_alive_fn(pid):
            print(f"{name} exited unexpectedly", file=sys.stderr)
            return False
        remaining = deadline - monotonic_fn()
        probe_timeout = min(2.0, max(0.05, remaining))
        if url != "-":
            ready = (
                _default_http_probe(url, timeout=probe_timeout)
                if http_probe_fn is _default_http_probe
                else http_probe_fn(url)
            )
        else:
            ready = (
                _default_tcp_probe(port, timeout=min(1.0, probe_timeout))
                if tcp_probe_fn is _default_tcp_probe
                else tcp_probe_fn(port)
            )
        if ready:
            return True
        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            break
        sleep_fn(min(interval, remaining))
        if monotonic_fn() >= deadline:
            break
    print(f"{name} is not ready after {int(round(budget))} s", file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# Subprocess helpers (close_fds=True always)
# ---------------------------------------------------------------------------


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    capture_output: bool = False,
    check: bool = True,
    stdout=None,
    stderr=None,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict = {
        "cwd": str(cwd) if cwd is not None else None,
        "env": dict(env) if env is not None else None,
        "text": True,
        "close_fds": True,
        "check": check,
    }
    if capture_output:
        kwargs["capture_output"] = True
    else:
        if stdout is not None:
            kwargs["stdout"] = stdout
        if stderr is not None:
            kwargs["stderr"] = stderr
    return subprocess.run(list(cmd), **kwargs)


def pg_query(
    db: str,
    sql: str,
    *,
    env: Mapping[str, str] | None = None,
    field_sep: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> str:
    e = os.environ if env is None else env
    cmd = [
        "psql",
        "-h",
        e.get("PGHOST", "127.0.0.1"),
        "-p",
        e["PGPORT"],
        "-U",
        e.get("PGUSER", "posthog"),
        "-d",
        db,
        "-X",
        "-t",
        "-A",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    if field_sep is not None:
        cmd.extend(["-F", field_sep])
    cmd.extend(["-c", sql])
    res = runner(cmd, env=e, capture_output=True, check=True)
    return res.stdout.strip()


def wait_db_free(
    db: str,
    *,
    timeout: int | None = None,
    env: Mapping[str, str] | None = None,
    query_fn: Callable[..., str] = pg_query,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> bool:
    e = os.environ if env is None else env
    limit = timeout if timeout is not None else int(e.get("ENACT_TEMPLATE_FREE_TIMEOUT", "60"))
    deadline = monotonic_fn() + limit
    while True:
        sessions = query_fn("postgres", f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{db}'", env=e) or "0"
        if sessions == "0":
            return True
        if monotonic_fn() >= deadline:
            print(f"{db} still has {sessions} sessions", file=sys.stderr)
            return False
        sleep_fn(1.0)


def pg_template_ready(
    template_db: str,
    format_comment: str,
    *,
    env: Mapping[str, str] | None = None,
    query_fn: Callable[..., str] = pg_query,
) -> bool:
    count = query_fn(
        "postgres",
        f"SELECT count(*) FROM pg_database WHERE datname = '{template_db}' "
        f"AND shobj_description(oid, 'pg_database') = '{format_comment}'",
        env=env,
    )
    if count != "1":
        return False
    exists = query_fn(
        template_db,
        "SELECT to_regclass('public.posthog_organization') IS NOT NULL",
        env=env,
    )
    return exists == "t"


# ---------------------------------------------------------------------------
# Postgres & ClickHouse live migration orchestration
# ---------------------------------------------------------------------------


def _pg_restore(db: str, dump_file: str, env: Mapping[str, str], runner=_run) -> bool:
    cmd = [
        "pg_restore",
        "-h",
        env.get("PGHOST", "127.0.0.1"),
        "-p",
        env["PGPORT"],
        "-U",
        env.get("PGUSER", "posthog"),
        "--no-owner",
        "--no-privileges",
        "-d",
        db,
        dump_file,
    ]
    res = runner(cmd, env=env, stdout=subprocess.DEVNULL, check=False)
    return res.returncode == 0


def _pg_dump(db: str, dump_file: str, env: Mapping[str, str], runner=_run) -> None:
    cmd = [
        "pg_dump",
        "-h",
        env.get("PGHOST", "127.0.0.1"),
        "-p",
        env["PGPORT"],
        "-U",
        env.get("PGUSER", "posthog"),
        "-Fc",
        "-f",
        dump_file,
        db,
    ]
    runner(cmd, env=env, check=True)


def _compute_template_key(
    repo: Path,
    env: Mapping[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> str:
    """Compute ``TEMPLATE_KEY`` via ``test_databases.sh`` ``current_template_key`` without cloning templates."""
    script = (
        "set -euo pipefail; "
        "if [ -f showcase/scripts/snapshot_root.sh ]; then source showcase/scripts/snapshot_root.sh; fi; "
        "source showcase/scripts/test_databases.sh; "
        "if [ -f showcase/scripts/template_lock.sh ]; then source showcase/scripts/template_lock.sh; fi; "
        'printf "TEMPLATE_KEY=%s\\n" "$(current_template_key)"'
    )
    res = runner(["bash", "-c", script], cwd=repo, env=env, capture_output=True, check=True)
    for line in (res.stdout or "").splitlines():
        if line.startswith("TEMPLATE_KEY="):
            key = line.split("=", 1)[1].strip()
            if key:
                return key
    raise RuntimeError("failed to resolve TEMPLATE_KEY from test_databases.sh current_template_key")


_BASE_TEMPLATE_ENV_EXACT = frozenset(
    {
        "TEST",
        "PYTEST_XDIST_WORKER",
        "DATABASE_URL",
        "PERSONS_DB_WRITER_URL",
        "POSTHOG_PERSONS_DB_NAME",
        "REDIS_URL",
        "KAFKA_PREFIX",
        "VIRTUAL_ENV",
        "ENACT_HOST_CACHE",
        "SNAPSHOT_ROOT",
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "USER",
        "LOGNAME",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "PGHOST",
        "PGPORT",
        "PGUSER",
        "PGDATABASE",
        "PGPASSWORD",
    }
)
_BASE_TEMPLATE_ENV_PREFIXES = (
    "CLICKHOUSE_",
    "PG",
    "ENVE_",
    "UV_",
    "ENACT_PG_TEMPLATE_",
    "ENACT_TEMPLATE_",
    "TEMPLATE_",
    "NIX_",
)
_BASE_TEMPLATE_SECRET_ALLOWLIST = frozenset({"PGPASSWORD"})
_BASE_TEMPLATE_SECRET_SUBSTRINGS = ("TOKEN", "SECRET", "KEY", "PASSWORD")


def filter_base_template_env(env: Mapping[str, str]) -> dict[str, str]:
    """Keep only allowlisted non-secret variables needed by template-key / cold-clone fallback."""
    out: dict[str, str] = {}
    for k, v in env.items():
        if k not in _BASE_TEMPLATE_ENV_EXACT and not k.startswith(_BASE_TEMPLATE_ENV_PREFIXES):
            continue
        upper = k.upper()
        if k not in _BASE_TEMPLATE_SECRET_ALLOWLIST and any(sub in upper for sub in _BASE_TEMPLATE_SECRET_SUBSTRINGS):
            continue
        out[k] = v
    return out


def write_private_base_env(path: Path, env: Mapping[str, str]) -> dict[str, str]:
    """Write allowlisted base-template env JSON with mode 0600 at creation."""
    filtered = filter_base_template_env(env)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    try:
        os.chmod(str(path), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(filtered, fh, sort_keys=True)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return filtered


def _fresh_django_clone_via_templates(
    repo: Path,
    live_db: str,
    env: Mapping[str, str],
    runner=_run,
    *,
    clone_persons: bool = True,
    template_key: str = "",
    pg_major: str = "",
) -> None:
    """Verified cold fallback via ``test_databases.sh`` + ``template_lock.sh`` (``with_templates``).

    When a restored ``backend-templates/v3/<template_key>`` archive is present on disk, verifies
    both dumps (``postgres.dump``, ``persons.dump``), exact manifest, runtime-major, and routing
    checks before cloning; falls back to cold build cleanly if missing, corrupt, or mismatched.
    """
    clone_env = dict(env)
    tpl_root = resolve_snapshot_root(clone_env)
    clone_env["ENACT_TEMPLATE_SNAPSHOT_DIR"] = str(tpl_root)
    fallback_tmp: tempfile.TemporaryDirectory[str] | None = None
    try:
        if template_key and pg_major:
            v3_pointer = tpl_root / "v3" / template_key / "current-v3"
            if v3_pointer.exists():
                verified_v3 = _lmc.verify_v3_template_generation(tpl_root / "v3", template_key, pg_major)
                if verified_v3 is None:
                    print(
                        f"backend-templates/v3 archive for {template_key} (pg{pg_major}) is corrupt or mismatched; "
                        "falling back to cold template build",
                        file=sys.stderr,
                    )
                    fallback_tmp = tempfile.TemporaryDirectory(prefix="enact-v3-cold-")
                    clone_env["ENACT_TEMPLATE_SNAPSHOT_DIR"] = fallback_tmp.name

        if clone_persons:
            clone_body = (
                "_enact_live_clone() { "
                'fresh_django_clone "$1" || return 1; '
                'pg -d postgres -c "DROP DATABASE IF EXISTS ${1}_persons WITH (FORCE);" >/dev/null || return 1; '
                'clone_database "${1}_persons" "$TEMPLATE_PERSONS_DB"; '
                "}; "
                'with_templates _enact_live_clone "$1"'
            )
        else:
            clone_body = 'with_templates fresh_django_clone "$1"'

        script = (
            "set -euo pipefail; "
            "if [ -f showcase/scripts/snapshot_root.sh ]; then source showcase/scripts/snapshot_root.sh; fi; "
            "source showcase/scripts/test_databases.sh; "
            "if [ -f showcase/scripts/template_lock.sh ]; then source showcase/scripts/template_lock.sh; fi; "
            'if [ -n "$2" ]; then '
            '_enact_actual_key="$(current_template_key)"; '
            'if [ "$_enact_actual_key" != "$2" ]; then '
            'echo "live_posthog: template_key drift in fallback clone env (expected=$2 actual=$_enact_actual_key)" >&2; '
            "exit 1; "
            "fi; "
            "fi; "
            f"{clone_body}"
        )
        runner(["bash", "-c", script, "_", live_db, template_key], cwd=repo, env=clone_env, check=True)
    finally:
        if fallback_tmp is not None:
            fallback_tmp.cleanup()


def _should_publish_live_pg_snapshot(env: Mapping[str, str]) -> bool:
    """Skip dumping & publishing live-pg snapshots on throwaway hosted PR VMs that discard them."""
    if env.get("ENACT_LIVE_PG_FORCE_PUBLISH") == "1":
        return True
    if (
        env.get("GITHUB_ACTIONS") == "true"
        and not env.get("ENACT_HOST_CACHE", "").strip()
        and env.get("ENACT_SAVE_EVENT") != "true"
    ):
        return False
    return True


_ROUTED_APP_SQL_LITERAL_RE = re.compile(r"'[a-z_][a-z0-9_]*'", re.ASCII)


def _validate_routed_apps_sql(apps_sql: str) -> str:
    """Validate comma-separated SQL string literals returned by ``live_migrate_cache.py routed-apps``."""
    tokens = [tok.strip() for tok in apps_sql.split(",")]
    if not tokens or any(not _ROUTED_APP_SQL_LITERAL_RE.fullmatch(tok) for tok in tokens):
        raise ValueError(
            f"Refusing invalid routed-apps SQL list {apps_sql!r}: expected single-quoted [a-z_][a-z0-9_]* labels"
        )
    return ",".join(tokens)


def prepare_live_persons_only(
    *,
    repo: Path,
    snapshot_root: Path,
    live_db: str,
    template_key: str,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
    query_fn: Callable[..., str] | None = None,
) -> bool:
    """Restore only ``<live_db>_persons`` directly from a verified v3 template dump when
    an exact verified ``live-pg`` snapshot (or cluster template) is already present.

    Skips restoring and cloning ``test_posthog`` in ``live_setup`` since ``live_migrate_pg``
    immediately drops and replaces ``<live_db>`` from ``live-postgres.dump``. Returns ``False``
    (fail-closed) whenever the exact ``live-pg`` snapshot or v3 ``persons.dump`` is absent,
    stale, or corrupt so callers fall back to ``with_templates live_clone_databases``.
    """
    e = dict(os.environ if env is None else env)
    q = query_fn or (lambda db, sql, **kw: pg_query(db, sql, env=kw.pop("env", e), runner=runner, **kw))
    version_num = int(q("postgres", "SHOW server_version_num").split()[0])
    pg_major = str(version_num // 10000)
    pg_key = _lmc.compute_pg_key(repo, template_key, pg_major)
    tpl = f"posthog_live_template_{pg_key[:12]}"
    fmt = f"{_lmc.PG_FORMAT_PREFIX}:{pg_key}"

    has_live_pg = pg_template_ready(tpl, fmt, env=e, query_fn=q) or (
        _lmc.resolve_verified_generation(
            snapshot_root / "live-v1",
            _lmc.PG_FORMAT_PREFIX,
            pg_key,
            _lmc.PG_REQUIRED_FILES,
            expected_runtime_tag=f"pg{pg_major}",
        )
        is not None
    )
    if not has_live_pg:
        return False

    v3_gen: Path | None = None
    for v3_root in (snapshot_root / "v3", repo / ".enact" / "state" / "pg-templates" / "v3"):
        candidate = _lmc.verify_v3_template_generation(v3_root, template_key, pg_major)
        if candidate is not None:
            v3_gen = candidate
            break
    if v3_gen is None:
        return False

    persons_db = f"{live_db}_persons"
    q("postgres", f"DROP DATABASE IF EXISTS {persons_db} WITH (FORCE);")
    q("postgres", f"CREATE DATABASE {persons_db};")
    if not _pg_restore(persons_db, str(v3_gen / "persons.dump"), e, runner=runner):
        try:
            q("postgres", f"DROP DATABASE IF EXISTS {persons_db} WITH (FORCE);")
        except Exception:
            pass
        return False

    print(
        f"live_posthog: live-pg exact hit (key={pg_key[:12]}) — restored {persons_db} directly from {v3_gen.name} (skipped test_posthog clone)",
        file=sys.stderr,
    )
    return True


def migrate_pg(
    *,
    repo: Path,
    snapshot_root: Path,
    live_db: str,
    template_key: str,
    env: Mapping[str, str] | None = None,
    base_env: Mapping[str, str] | None = None,
    live_db_is_base_clone: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
    query_fn: Callable[..., str] | None = None,
    fresh_clone_fn: Callable[[Path, str, Mapping[str, str]], None] | None = None,
) -> str:
    """Run live Postgres migrations with cluster template + snapshot caching under an O_CLOEXEC lock.

    Returns a status tag: "cluster_hit", "snapshot_hit", "incremental", or "cold".
    """
    e = dict(os.environ if env is None else env)
    clone_env = dict(e if base_env is None else base_env)
    live_db_fresh_base_clone = bool(live_db_is_base_clone)
    q = query_fn or (lambda db, sql, **kw: pg_query(db, sql, env=kw.pop("env", e), runner=runner, **kw))
    cache_script = str(SCRIPTS_DIR / "live_migrate_cache.py")

    version_num = int(q("postgres", "SHOW server_version_num").split()[0])
    pg_major = str(version_num // 10000)
    clone_fallback = fresh_clone_fn or (
        lambda r, d, ev: _fresh_django_clone_via_templates(
            r, d, ev, runner=runner, clone_persons=True, template_key=template_key, pg_major=pg_major
        )
    )

    key = runner(
        [sys.executable, cache_script, "pg-key", "--repo", ".", "--template-key", template_key, "--pg-major", pg_major],
        cwd=repo,
        env=e,
        capture_output=True,
        check=True,
    ).stdout.strip()
    tpl = f"posthog_live_template_{key[:12]}"
    fmt = f"enact-live-pg-v1:{key}"
    lock_path = snapshot_root / "live-v1" / f"{key}.migrate.lock"

    with exclusive_file_lock(lock_path):
        if pg_template_ready(tpl, fmt, env=e, query_fn=q):
            if not wait_db_free(tpl, env=e, query_fn=q):
                raise RuntimeError(f"template {tpl} remained busy")
            q("postgres", f"DROP DATABASE IF EXISTS {live_db} WITH (FORCE);")
            q("postgres", f"CREATE DATABASE {live_db} TEMPLATE {tpl};")
            _lmc.touch_verified_generation(
                snapshot_root / "live-v1",
                _lmc.PG_FORMAT_PREFIX,
                key,
                _lmc.PG_REQUIRED_FILES,
                expected_runtime_tag=f"pg{pg_major}",
            )
            print(f"live-pg cluster hit: {tpl}", file=sys.stderr)
            return "cluster_hit"

        verify_res = runner(
            [
                sys.executable,
                cache_script,
                "pg-verify",
                "--snapshot-root",
                str(snapshot_root),
                "--key",
                key,
                "--pg-major",
                pg_major,
            ],
            cwd=repo,
            env=e,
            capture_output=True,
            check=False,
        )
        pg_miss_reason = ""
        if verify_res.returncode == 0 and verify_res.stdout.strip():
            gen_dir = verify_res.stdout.strip()
            if not wait_db_free(tpl, env=e, query_fn=q):
                raise RuntimeError(f"template {tpl} remained busy")
            q("postgres", f"DROP DATABASE IF EXISTS {tpl} WITH (FORCE);")
            q("postgres", f"CREATE DATABASE {tpl};")
            if _pg_restore(tpl, os.path.join(gen_dir, "live-postgres.dump"), e, runner=runner):
                q("postgres", f"COMMENT ON DATABASE {tpl} IS '{fmt}';")
                if not wait_db_free(tpl, env=e, query_fn=q):
                    raise RuntimeError(f"template {tpl} remained busy")
                q("postgres", f"DROP DATABASE IF EXISTS {live_db} WITH (FORCE);")
                q("postgres", f"CREATE DATABASE {live_db} TEMPLATE {tpl};")
                _lmc.touch_generation_activity(Path(gen_dir))
                print(f"live-pg snapshot hit: {gen_dir}", file=sys.stderr)
                return "snapshot_hit"
            pg_miss_reason = "restore_failed"
            try:
                q("postgres", f"DROP DATABASE IF EXISTS {tpl} WITH (FORCE);")
            except Exception:
                pass
        else:
            pg_miss_reason = _lmc.diagnose_snapshot_miss(
                snapshot_root / "live-v1",
                _lmc.PG_FORMAT_PREFIX,
                key,
                _lmc.PG_REQUIRED_FILES,
                expected_runtime_tag=f"pg{pg_major}",
            )

        print(
            f"live_posthog: snapshot miss (pg, {pg_miss_reason}) — falling back to local migrations",
            file=sys.stderr,
        )

        migrated = False
        base_res = runner(
            [
                sys.executable,
                cache_script,
                "pg-base",
                "--snapshot-root",
                str(snapshot_root),
                "--repo",
                ".",
                "--template-key",
                template_key,
                "--pg-major",
                pg_major,
            ],
            cwd=repo,
            env=e,
            capture_output=True,
            check=False,
        )
        base_dir = base_res.stdout.strip() if base_res.returncode == 0 else ""
        if base_dir:
            # Invalidate the untouched-base-clone proof BEFORE mutating live_db.
            live_db_fresh_base_clone = False
            q("postgres", f"DROP DATABASE IF EXISTS {live_db} WITH (FORCE);")
            q("postgres", f"CREATE DATABASE {live_db};")
            if _pg_restore(live_db, os.path.join(base_dir, "live-postgres.dump"), e, runner=runner):
                mig_res = runner(
                    ["uv", "run", "--no-sync", "python", "manage.py", "migrate", "--noinput"],
                    cwd=repo,
                    env=e,
                    check=False,
                )
                if mig_res.returncode == 0:
                    migrated = True
                    print(f"live-pg incremental top-up succeeded from {base_dir}", file=sys.stderr)
            if not migrated:
                print(
                    f"live-pg incremental top-up failed from {base_dir}; falling back to template clone",
                    file=sys.stderr,
                )

        if not migrated:
            if live_db_fresh_base_clone:
                print(
                    f"live-pg cold miss: reusing untouched base clone {live_db} + {live_db}_persons "
                    f"from template {template_key[:12]}",
                    file=sys.stderr,
                )
            else:
                clone_fallback(repo, live_db, clone_env)
            apps = runner(
                [sys.executable, cache_script, "routed-apps", "--repo", "."],
                cwd=repo,
                env=e,
                capture_output=True,
                check=True,
            ).stdout.strip()
            if apps:
                validated_apps = _validate_routed_apps_sql(apps)
                q(live_db, f"DELETE FROM django_migrations WHERE app IN ({validated_apps});")
            runner(
                ["uv", "run", "--no-sync", "python", "manage.py", "migrate", "--noinput"],
                cwd=repo,
                env=e,
                check=True,
            )

        runner(
            ["uv", "run", "--no-sync", "python", "manage.py", "migrate", "--check", "--noinput"],
            cwd=repo,
            env=e,
            stdout=subprocess.DEVNULL,
            check=True,
        )

        if _should_publish_live_pg_snapshot(e):
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_dump = os.path.join(tmp_dir, "live-postgres.dump")
                tmp_applied = os.path.join(tmp_dir, "applied.tsv")
                _pg_dump(live_db, tmp_dump, e, runner=runner)
                applied_text = q(
                    live_db,
                    "SELECT app, name FROM django_migrations ORDER BY app, name",
                    field_sep="\t",
                )
                Path(tmp_applied).write_text(applied_text + ("\n" if applied_text else ""), encoding="utf-8")
                published_dir = runner(
                    [
                        sys.executable,
                        cache_script,
                        "pg-publish",
                        "--snapshot-root",
                        str(snapshot_root),
                        "--repo",
                        ".",
                        "--key",
                        key,
                        "--pg-major",
                        pg_major,
                        "--template-key",
                        template_key,
                        "--dump-file",
                        tmp_dump,
                        "--applied-file",
                        tmp_applied,
                    ],
                    cwd=repo,
                    env=e,
                    capture_output=True,
                    check=True,
                ).stdout.strip()
                print(f"live-pg published snapshot: {published_dir}", file=sys.stderr)
        else:
            print("live-pg snapshot publish skipped on ephemeral PR runner", file=sys.stderr)

        if not wait_db_free(live_db, env=e, query_fn=q):
            raise RuntimeError(f"database {live_db} remained busy")
        if not wait_db_free(tpl, env=e, query_fn=q):
            raise RuntimeError(f"template {tpl} remained busy")
        q("postgres", f"DROP DATABASE IF EXISTS {tpl} WITH (FORCE);")
        q("postgres", f"CREATE DATABASE {tpl} TEMPLATE {live_db};")
        q("postgres", f"COMMENT ON DATABASE {tpl} IS '{fmt}';")
        return "incremental" if migrated else "cold"


def clean_ch_keeper(
    ch_db: str,
    *,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> None:
    e = os.environ if env is None else env
    keeper_port = e.get("ENVE_SERVICE_CLICKHOUSE_PORT_KEEPER")
    if keeper_port and shutil.which("clickhouse", path=e.get("PATH")):
        runner(
            [
                "clickhouse",
                "keeper-client",
                "--port",
                keeper_port,
                "-q",
                f"rmr /clickhouse/prod/tables/noshard/{ch_db}",
            ],
            env=e,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _default_ch_pg_independent(repo: Path, snapshot_root: Path, ch_version: str) -> tuple[bool, list[str]]:
    base_dir = _lmc.select_ch_base(snapshot_root / "ch-v1", repo, ch_version)
    if base_dir is None:
        return False, ["unknown_base"]
    return _lmc.pending_ch_migrations_pg_independent(repo, base_dir)


def migrate_ch(
    *,
    repo: Path,
    snapshot_root: Path,
    ch_cmd: Sequence[str],
    ch_db: str,
    live_worker: str,
    logs_dir: Path,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
    ensure_pg_ready_fn: Callable[[], None] | None = None,
    ch_pg_independent_fn: Callable[[Path, Path, str], tuple[bool, list[str]]] | None = None,
) -> str:
    """Run ClickHouse live migrations with snapshot caching under an O_CLOEXEC lock.

    Returns a status tag: "exact_hit", "locked_hit", "incremental", or "cold".
    """
    e = dict(os.environ if env is None else env)
    cache_script = str(SCRIPTS_DIR / "live_migrate_cache.py")
    logs_dir.mkdir(parents=True, exist_ok=True)
    ch_restore_log = logs_dir / "ch-restore.log"
    pg_bootstrapped = False

    def _ensure_pg() -> None:
        nonlocal pg_bootstrapped
        if not pg_bootstrapped and ensure_pg_ready_fn is not None:
            ensure_pg_ready_fn()
            pg_bootstrapped = True

    pg_indep_check = ch_pg_independent_fn or _default_ch_pg_independent

    ch_version = "".join(
        runner([*ch_cmd, "-q", "SELECT version()"], cwd=repo, env=e, capture_output=True, check=True).stdout.split()
    )
    ch_http_port = e.get("CLICKHOUSE_HTTP_PORT")
    if not ch_http_port:
        raise RuntimeError("CLICKHOUSE_HTTP_PORT: the env ClickHouse HTTP port is required")
    kafka_hosts = e.get("KAFKA_HOSTS")
    if not kafka_hosts:
        raise RuntimeError("KAFKA_HOSTS: the env Kafka bootstrap is required")
    ch_http_url = f"http://{e.get('CLICKHOUSE_HOST', '127.0.0.1')}:{ch_http_port}"
    ch_user = e.get("CLICKHOUSE_USER", "default")
    ch_password = e.get("CLICKHOUSE_PASSWORD", "")

    ch_key = runner(
        [sys.executable, cache_script, "ch-key", "--repo", ".", "--ch-version", ch_version],
        cwd=repo,
        env=e,
        capture_output=True,
        check=True,
    ).stdout.strip()

    restore_common = [
        sys.executable,
        cache_script,
        "ch-restore",
        "--snapshot-root",
        str(snapshot_root),
        "--repo",
        ".",
        "--key",
        ch_key,
        "--ch-version",
        ch_version,
        "--http-url",
        ch_http_url,
        "--ch-db",
        ch_db,
        "--kafka-prefix",
        f"{live_worker}_",
        "--kafka-broker",
        kafka_hosts,
        "--user",
        ch_user,
        "--password",
        ch_password,
    ]

    mode = ""
    res = runner(restore_common, cwd=repo, env=e, capture_output=True, check=False)
    ch_restore_log.write_text(res.stderr or "", encoding="utf-8")
    if res.returncode == 0:
        mode = (res.stdout or "").strip()
    else:
        ch_v1_dir = snapshot_root / "ch-v1"
        if ch_v1_dir.is_dir() and any(ch_v1_dir.iterdir()):
            print(f"live-ch restore miss/failed (see {ch_restore_log})", file=sys.stderr)

    lock_path = snapshot_root / "ch-v1" / f"{ch_key}.migrate.lock"
    ch_runtime_tag = f"ch{_lmc.parse_ch_major_minor(ch_version)}"
    run_exact_django_check = e.get("ENACT_CH_EXACT_DJANGO_CHECK") == "1"

    def _exact_check_ok() -> bool:
        if not run_exact_django_check:
            return True
        chk = runner(
            ["uv", "run", "--no-sync", "python", "manage.py", "migrate_clickhouse", "--check"],
            cwd=repo,
            env=e,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return chk.returncode == 0

    ch_miss_reason = ""
    if mode == "exact":
        if _exact_check_ok():
            try:
                with exclusive_file_lock(lock_path):
                    _lmc.touch_verified_generation(
                        snapshot_root / "ch-v1",
                        _lmc.CH_FORMAT_PREFIX,
                        ch_key,
                        _lmc.CH_REQUIRED_FILES,
                        expected_runtime_tag=ch_runtime_tag,
                    )
            except OSError as exc:
                print(f"live-ch activity refresh skipped for {ch_key}: {exc}", file=sys.stderr)
            print(f"live-ch snapshot hit: {ch_key}", file=sys.stderr)
            return "exact_hit"
        print("live-ch snapshot failed migrate_clickhouse --check; rebuilding cold", file=sys.stderr)
        ch_miss_reason = "check_failed"
        mode = ""

    with exclusive_file_lock(lock_path):
        if mode != "base":
            res2 = runner([*restore_common, "--exact-only"], cwd=repo, env=e, capture_output=True, check=False)
            if res2.stderr:
                with ch_restore_log.open("a", encoding="utf-8") as fh:
                    fh.write(res2.stderr)
            if res2.returncode == 0:
                if _exact_check_ok():
                    _lmc.touch_verified_generation(
                        snapshot_root / "ch-v1",
                        _lmc.CH_FORMAT_PREFIX,
                        ch_key,
                        _lmc.CH_REQUIRED_FILES,
                        expected_runtime_tag=ch_runtime_tag,
                    )
                    print(f"live-ch snapshot hit after lock: {ch_key}", file=sys.stderr)
                    return "locked_hit"
                ch_miss_reason = "check_failed"

        if not ch_miss_reason:
            if mode == "base":
                ch_miss_reason = "stale"
            else:
                ch_miss_reason = _lmc.diagnose_snapshot_miss(
                    snapshot_root / "ch-v1",
                    _lmc.CH_FORMAT_PREFIX,
                    ch_key,
                    _lmc.CH_REQUIRED_FILES,
                    expected_runtime_tag=ch_runtime_tag,
                )
        print(
            f"live_posthog: snapshot miss (ch, {ch_miss_reason}) — falling back to local migrations",
            file=sys.stderr,
        )

        def _cold_rebuild() -> None:
            _ensure_pg()
            runner(
                [*ch_cmd, "-q", f"DROP DATABASE IF EXISTS {ch_db} SYNC"],
                cwd=repo,
                env=e,
                stdout=subprocess.DEVNULL,
                check=True,
            )
            clean_ch_keeper(ch_db, env=e, runner=runner)
            runner([*ch_cmd, "-q", "SYSTEM FLUSH LOGS"], cwd=repo, env=e, stdout=subprocess.DEVNULL, check=True)
            runner(["uv", "run", "--no-sync", "python", "manage.py", "migrate_clickhouse"], cwd=repo, env=e, check=True)

        result_tag = "cold"
        if mode == "base":
            pg_independent, reasons = pg_indep_check(repo, snapshot_root, ch_version)
            if not pg_independent:
                print(
                    f"live-ch pending migrations require PG bootstrap ({'; '.join(reasons)}); restoring PG template",
                    file=sys.stderr,
                )
                _ensure_pg()
            print("live-ch incremental top-up from subset base", file=sys.stderr)
            inc = runner(
                ["uv", "run", "--no-sync", "python", "manage.py", "migrate_clickhouse"], cwd=repo, env=e, check=False
            )
            if inc.returncode == 0:
                result_tag = "incremental"
            else:
                print("live-ch incremental top-up failed; rebuilding cold", file=sys.stderr)
                _cold_rebuild()
        else:
            _cold_rebuild()

        runner(
            ["uv", "run", "--no-sync", "python", "manage.py", "migrate_clickhouse", "--check"],
            cwd=repo,
            env=e,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        runner(
            [
                sys.executable,
                cache_script,
                "ch-capture",
                "--snapshot-root",
                str(snapshot_root),
                "--repo",
                ".",
                "--key",
                ch_key,
                "--ch-version",
                ch_version,
                "--http-url",
                ch_http_url,
                "--ch-db",
                ch_db,
                "--kafka-prefix",
                f"{live_worker}_",
                "--kafka-broker",
                kafka_hosts,
                "--user",
                ch_user,
                "--password",
                ch_password,
            ],
            cwd=repo,
            env=e,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        return result_tag


# ---------------------------------------------------------------------------
# Protected x64 live-migrations seed publisher (both PG + CH required)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SeedSnapshotsResult:
    pg_key: str = ""
    pg_gen_name: str = ""
    pg_bytes: int = 0
    pg_status: str = ""
    ch_key: str = ""
    ch_gen_name: str = ""
    ch_bytes: int = 0
    ch_status: str = ""


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for root_dir, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += (Path(root_dir) / fname).stat().st_size
            except OSError:
                pass
    return total


def _copy_single_verified_generation(
    src_gen_dir: Path,
    dst_store_root: Path,
    key: str,
) -> Path:
    """Replace ``dst_store_root`` with a clean directory holding ONLY ``key/<gen>`` + ``current-v1``."""
    dst_store_root.parent.mkdir(parents=True, exist_ok=True)
    tmp_store = dst_store_root.parent / f".{dst_store_root.name}.seed-{os.getpid()}"
    if tmp_store.exists():
        shutil.rmtree(tmp_store)
    key_dir = tmp_store / key
    key_dir.mkdir(parents=True, exist_ok=True)
    gen_name = src_gen_dir.name
    shutil.copytree(src_gen_dir, key_dir / gen_name)
    (key_dir / _lmc._POINTER_NAME).write_text(f"{gen_name}\n", encoding="utf-8")
    if dst_store_root.exists():
        shutil.rmtree(dst_store_root)
    tmp_store.rename(dst_store_root)
    return dst_store_root / key / gen_name


def _parse_celery_queues_env(repo: Path) -> str:
    env_file = repo / "bin" / "celery-queues.env"
    if not env_file.is_file():
        return ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
        if stripped.startswith("CELERY_WORKER_QUEUES="):
            val = stripped.split("=", 1)[1].strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
                val = val[1:-1]
            return val
    return ""


def _prepare_seed_runtime(
    *,
    repo: Path,
    snapshot_root: Path,
    env: Mapping[str, str],
    only: str = "both",
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> tuple[str, dict[str, str], str, str, str, list[str]]:
    """Bootstrap databases and live environment variables for ``seed-snapshots``."""
    want_pg = only in ("both", "pg")
    want_ch = only in ("both", "ch")
    e = dict(env)
    pg_host = e.get("PGHOST", "127.0.0.1")
    pg_port = e.get("PGPORT") or e.get("ENVE_SERVICE_POSTGRES_PORT")
    if not pg_port:
        raise RuntimeError("PGPORT / ENVE_SERVICE_POSTGRES_PORT is required for seed-snapshots")
    pg_user = e.get("PGUSER", "posthog")
    pg_pass = e.get("PGPASSWORD", "posthog")
    e["PGHOST"] = pg_host
    e["PGPORT"] = pg_port
    e["PGUSER"] = pg_user
    e["PGPASSWORD"] = pg_pass

    ch_tcp_port = e.get("CLICKHOUSE_TCP_PORT") or e.get("ENVE_SERVICE_CLICKHOUSE_PORT_NATIVE")
    ch_http_port = e.get("CLICKHOUSE_HTTP_PORT") or e.get("ENVE_SERVICE_CLICKHOUSE_PORT")
    if want_ch and (not ch_tcp_port or not ch_http_port):
        raise RuntimeError("CLICKHOUSE_TCP_PORT and CLICKHOUSE_HTTP_PORT are required for seed-snapshots")
    if ch_tcp_port:
        e["CLICKHOUSE_TCP_PORT"] = ch_tcp_port
    if ch_http_port:
        e["CLICKHOUSE_HTTP_PORT"] = ch_http_port

    redis_port = e.get("ENVE_SERVICE_REDIS_PORT") or e.get("REDIS_PORT")
    if not redis_port:
        raise RuntimeError("ENVE_SERVICE_REDIS_PORT / REDIS_PORT is required for seed-snapshots")

    live_worker = f"seed_{os.getpid()}"
    live_db = f"test_posthog_{live_worker}"
    live_ch_db = f"posthog_{live_worker}"

    # Lazy runtime setup: compute TEMPLATE_KEY via `current_template_key` (<1s) without
    # eagerly calling `with_templates fresh_django_clone`. Verified template restore /
    # cold build is deferred to the cold fallback path in `migrate_pg` / `migrate_ch`.
    template_key = ""
    boot_env = dict(e)
    boot_env["ENACT_TEMPLATE_SNAPSHOT_DIR"] = str(snapshot_root)
    if want_pg:
        template_key = _compute_template_key(repo, boot_env, runner=runner)
        if not template_key:
            raise RuntimeError("seed-snapshots: failed to resolve TEMPLATE_KEY from test_databases.sh")

    download_mmdb = repo / "bin" / "download-mmdb"
    if download_mmdb.is_file():
        ensure_geoip(repo, e, runner=runner)

    ch_cmd: list[str] = []
    if want_ch:
        ch_cmd = ["clickhouse-client", "--port", e["CLICKHOUSE_TCP_PORT"]]
        runner(
            [*ch_cmd, "-q", f"DROP DATABASE IF EXISTS {live_ch_db} SYNC"],
            cwd=repo,
            env=e,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        clean_ch_keeper(live_ch_db, env=e, runner=runner)
        runner([*ch_cmd, "-q", "SYSTEM FLUSH LOGS"], cwd=repo, env=e, stdout=subprocess.DEVNULL, check=True)

    live_redis = f"redis://127.0.0.1:{redis_port}/15"
    runner(["redis-cli", "-u", live_redis, "flushdb"], cwd=repo, env=e, stdout=subprocess.DEVNULL, check=True)

    oidc_key = runner(
        [
            "uv",
            "run",
            "--no-sync",
            "python",
            "-c",
            (
                "from cryptography.hazmat.primitives import serialization as s; "
                "from cryptography.hazmat.primitives.asymmetric import rsa; "
                "key = rsa.generate_private_key(public_exponent=65537, key_size=2048); "
                "print(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.TraditionalOpenSSL, s.NoEncryption()).decode())"
            ),
        ],
        cwd=repo,
        env=e,
        capture_output=True,
        check=True,
    ).stdout

    live_env = dict(e)
    live_env.pop("TEST", None)
    live_env.pop("PYTEST_XDIST_WORKER", None)
    kafka_hosts = (live_env.get("KAFKA_HOSTS") or "").strip()
    if not kafka_hosts or kafka_hosts.endswith(":"):
        kafka_hosts = "127.0.0.1:19092"
    pg_url = f"postgres://{pg_user}:{pg_pass}@{pg_host}:{pg_port}"
    live_env.update(
        {
            "ENACT_TEMPLATE_SNAPSHOT_DIR": str(snapshot_root),
            "DATABASE_URL": f"{pg_url}/{live_db}",
            "PERSONS_DB_WRITER_URL": f"{pg_url}/{live_db}_persons",
            "POSTHOG_PERSONS_DB_NAME": f"{live_db}_persons",
            "REDIS_URL": live_redis,
            "CLICKHOUSE_DATABASE": live_ch_db,
            "CLICKHOUSE_SECURE": "False",
            "CLICKHOUSE_VERIFY": "False",
            "CLICKHOUSE_LOGS_CLUSTER_SECURE": "False",
            "KAFKA_HOSTS": kafka_hosts,
            "KAFKA_URL": kafka_hosts,
            "KAFKA_PREFIX": f"{live_worker}_",
            "SKIP_SERVICE_VERSION_REQUIREMENTS": "1",
            "NO_RESTART_LOOP": "1",
            "DISABLE_SECURE_SSL_REDIRECT": "True",
            "INTERNAL_API_SECRET": "posthog123",
            "CDP_API_URL": "http://127.0.0.1:1",
            "EMBEDDING_API_URL": "http://127.0.0.1:1",
            "OIDC_RSA_PRIVATE_KEY": oidc_key,
            "CELERY_WORKER_QUEUES": _parse_celery_queues_env(repo),
        }
    )
    return template_key, live_env, live_db, live_ch_db, live_worker, ch_cmd


def _resolve_seed_protected_snapshot_dir(repo: Path, env: Mapping[str, str]) -> str | None:
    """Return an absolute protected snapshot root for ``seed-snapshots`` when available.

    Respects an explicit ``ENACT_PROTECTED_SNAPSHOT_DIR`` override; otherwise uses
    ``<repo>/.enact/state/pg-templates`` (where ``test_db:template`` restores its
    published ``v3/<TEMPLATE_KEY>`` archive) only when that directory exists.
    Always returns an absolute path so subprocess ``cd`` calls cannot break rehydration.
    """
    explicit = (env.get("ENACT_PROTECTED_SNAPSHOT_DIR") or "").strip()
    if explicit:
        p = Path(explicit)
        return str((repo.resolve() / p).resolve() if not p.is_absolute() else p.resolve())
    published = repo.resolve() / ".enact" / "state" / "pg-templates"
    if published.is_dir():
        return str(published)
    return None


def seed_snapshots(
    *,
    repo: Path,
    snapshot_root: Path | None = None,
    only: str = "both",
    env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run,
    query_fn: Callable[..., str] | None = None,
    migrate_pg_fn: Callable[..., str] = migrate_pg,
    migrate_ch_fn: Callable[..., str] = migrate_ch,
    prepare_fn: Callable[..., tuple[str, dict[str, str], str, str, str, list[str]]] | None = None,
) -> SeedSnapshotsResult:
    """Build, strictly verify, and publish clean live migration snapshot(s).

    ``only`` selects which snapshot store(s) to seed: ``"both"`` (default), ``"pg"``,
    or ``"ch"``. All work runs in an isolated staging snapshot root so that on failure,
    ``snapshot_root`` is never left with a partial publication. Only after every
    requested exact generation passes integrity verification are the corresponding
    target store directory/directories replaced with the single current exact
    generation (non-accumulating).
    """
    if only not in ("both", "pg", "ch"):
        raise ValueError(f"unsupported seed-snapshots --only mode: {only!r}")
    want_pg = only in ("both", "pg")
    want_ch = only in ("both", "ch")

    base_env = dict(os.environ if env is None else env)
    target_root = (snapshot_root if snapshot_root is not None else resolve_snapshot_root(base_env)).resolve()
    prep = prepare_fn or (
        lambda: _prepare_seed_runtime(repo=repo, snapshot_root=target_root, env=base_env, only=only, runner=runner)
    )
    template_key, live_env, live_db, live_ch_db, live_worker, ch_cmd = prep()
    q = query_fn or (lambda db, sql, **kw: pg_query(db, sql, env=kw.pop("env", live_env), runner=runner, **kw))

    requested_stores: list[str] = []
    if want_pg:
        requested_stores.append("pg")
    if want_ch:
        requested_stores.append("ch")
    for store_label in requested_stores:
        _lmc.write_seed_attempt(target_root, store_label, "in_progress")

    stage_root = Path(tempfile.mkdtemp(prefix="enact-live-seed-"))
    pg_bootstrapped = False
    try:
        # Copy any restored fallback bases into staging so incremental top-up can reuse them
        # without mutating target_root before requested store(s) succeed.
        staged_subs: list[str] = []
        if want_pg:
            staged_subs.append("live-v1")
        if want_ch:
            staged_subs.append("ch-v1")
        for sub_name in staged_subs:
            src_sub = target_root / sub_name
            if src_sub.is_dir():
                shutil.copytree(src_sub, stage_root / sub_name)

        seed_base_env = dict(base_env)
        for k in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "ENACT_TEMPLATE_SNAPSHOT_DIR"):
            if k in live_env:
                seed_base_env[k] = live_env[k]
        seed_base_env["SNAPSHOT_ROOT"] = str(target_root)
        seed_base_env["ENACT_STRICT_PROTECTED_REHYDRATE"] = "1"
        protected_snapshot_dir = _resolve_seed_protected_snapshot_dir(repo, base_env)
        if protected_snapshot_dir is not None:
            seed_base_env["ENACT_PROTECTED_SNAPSHOT_DIR"] = protected_snapshot_dir

        pg_status = ""
        pg_key = ""
        pg_major = ""
        pg_stage_gen: Path | None = None
        if want_pg:
            pg_kwargs: dict = {
                "repo": repo,
                "snapshot_root": stage_root,
                "live_db": live_db,
                "template_key": template_key,
                "env": live_env,
                "runner": runner,
                "query_fn": q,
            }
            if migrate_pg_fn is migrate_pg:
                pg_kwargs["base_env"] = seed_base_env
            pg_kwargs["env"] = {**pg_kwargs["env"], "ENACT_LIVE_PG_FORCE_PUBLISH": "1"}
            pg_status = migrate_pg_fn(**pg_kwargs)

        ch_status = ""
        ch_key = ""
        ch_major_minor = ""
        ch_stage_gen: Path | None = None
        if want_ch:

            def _lazy_ensure_pg_for_ch() -> None:
                nonlocal pg_bootstrapped, template_key
                if want_pg or pg_bootstrapped:
                    return
                tpl_key = template_key or _compute_template_key(repo, seed_base_env, runner=runner)
                template_key = tpl_key
                ver_num = int(q("postgres", "SHOW server_version_num").split()[0])
                _fresh_django_clone_via_templates(
                    repo,
                    live_db,
                    seed_base_env,
                    runner=runner,
                    clone_persons=False,
                    template_key=tpl_key,
                    pg_major=str(ver_num // 10000),
                )
                pg_bootstrapped = True

            ch_kwargs: dict = {
                "repo": repo,
                "snapshot_root": stage_root,
                "ch_cmd": ch_cmd,
                "ch_db": live_ch_db,
                "live_worker": live_worker,
                "logs_dir": stage_root / "logs",
                "env": live_env,
                "runner": runner,
            }
            if migrate_ch_fn is migrate_ch:
                ch_kwargs["ensure_pg_ready_fn"] = _lazy_ensure_pg_for_ch
            ch_status = migrate_ch_fn(**ch_kwargs)

        if want_pg:
            version_num = int(q("postgres", "SHOW server_version_num").split()[0])
            pg_major = str(version_num // 10000)
            pg_key = _lmc.compute_pg_key(repo, template_key, pg_major)
            pg_stage_gen = _lmc.resolve_verified_generation(
                stage_root / "live-v1",
                _lmc.PG_FORMAT_PREFIX,
                pg_key,
                _lmc.PG_REQUIRED_FILES,
                expected_runtime_tag=f"pg{pg_major}",
            )
            if pg_stage_gen is None:
                raise RuntimeError(
                    f"seed-snapshots: missing or unverified live Postgres snapshot for key={pg_key} (pg{pg_major})"
                )

        if want_ch:
            ch_version = "".join(
                runner(
                    [*ch_cmd, "-q", "SELECT version()"], cwd=repo, env=live_env, capture_output=True, check=True
                ).stdout.split()
            )
            ch_major_minor = _lmc.parse_ch_major_minor(ch_version)
            ch_key = _lmc.compute_ch_key(repo, ch_version)
            ch_stage_gen = _lmc.resolve_verified_generation(
                stage_root / "ch-v1",
                _lmc.CH_FORMAT_PREFIX,
                ch_key,
                _lmc.CH_REQUIRED_FILES,
                expected_runtime_tag=f"ch{ch_major_minor}",
            )
            if ch_stage_gen is None:
                raise RuntimeError(
                    f"seed-snapshots: missing or unverified live ClickHouse snapshot for key={ch_key} (ch{ch_major_minor})"
                )

        pg_gen_name = ""
        pg_bytes = 0
        live_ok = True
        live_errs: list[str] = []
        if want_pg and pg_stage_gen is not None:
            pg_final_gen = _copy_single_verified_generation(pg_stage_gen, target_root / "live-v1", pg_key)
            live_ok, live_errs = _lmc.verify_store(
                target_root / "live-v1", _lmc.PG_FORMAT_PREFIX, _lmc.PG_REQUIRED_FILES
            )
            pg_gen_name = pg_final_gen.name
            pg_bytes = _dir_size_bytes(target_root / "live-v1" / pg_key)

        ch_gen_name = ""
        ch_bytes = 0
        ch_ok = True
        ch_errs: list[str] = []
        if want_ch and ch_stage_gen is not None:
            ch_final_gen = _copy_single_verified_generation(ch_stage_gen, target_root / "ch-v1", ch_key)
            ch_ok, ch_errs = _lmc.verify_store(
                target_root / "ch-v1",
                _lmc.CH_FORMAT_PREFIX,
                _lmc.CH_REQUIRED_FILES,
                retired_prefixes=_lmc._RETIRED_CH_FORMAT_PREFIXES,
            )
            ch_gen_name = ch_final_gen.name
            ch_bytes = _dir_size_bytes(target_root / "ch-v1" / ch_key)

        if not (live_ok and ch_ok) or live_errs or ch_errs:
            raise RuntimeError(
                f"seed-snapshots: final store verification failed "
                f"(live_ok={live_ok}, ch_ok={ch_ok}, errors={live_errs + ch_errs})"
            )

        if want_pg:
            _lmc.write_seed_attempt(target_root, "pg", "ok", key=pg_key, runtime_tag=f"pg{pg_major}")
        if want_ch:
            _lmc.write_seed_attempt(target_root, "ch", "ok", key=ch_key, runtime_tag=f"ch{ch_major_minor}")

        result = SeedSnapshotsResult(
            pg_key=pg_key,
            pg_gen_name=pg_gen_name,
            pg_bytes=pg_bytes,
            pg_status=pg_status,
            ch_key=ch_key,
            ch_gen_name=ch_gen_name,
            ch_bytes=ch_bytes,
            ch_status=ch_status,
        )
        lines = [f"live-migrations seed-snapshots ({only}) verified in {target_root}:"]
        if want_pg:
            lines.append(
                f"  pg: key={result.pg_key} gen={result.pg_gen_name} status={result.pg_status} "
                f"size={result.pg_bytes}B ({result.pg_bytes / (1024 * 1024):.2f} MiB)"
            )
        if want_ch:
            lines.append(
                f"  ch: key={result.ch_key} gen={result.ch_gen_name} status={result.ch_status} "
                f"size={result.ch_bytes}B ({result.ch_bytes / (1024 * 1024):.2f} MiB)"
            )
        print("\n".join(lines), file=sys.stderr)
        return result
    except Exception as exc:
        for store_label in requested_stores:
            try:
                _lmc.write_seed_attempt(target_root, store_label, "failed", error=str(exc))
            except OSError:
                pass
        raise
    finally:
        if want_pg or pg_bootstrapped:
            scratch_pg_dbs = [live_db, f"{live_db}_persons"] if want_pg else [live_db]
            for db_name in scratch_pg_dbs:
                try:
                    q("postgres", f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE);")
                except Exception as exc:
                    print(f"seed-snapshots: scratch PG cleanup skipped for {db_name}: {exc}", file=sys.stderr)
        if want_ch and ch_cmd:
            try:
                runner(
                    [*ch_cmd, "-q", f"DROP DATABASE IF EXISTS {live_ch_db} SYNC"],
                    cwd=repo,
                    env=live_env,
                    stdout=subprocess.DEVNULL,
                    check=False,
                )
                clean_ch_keeper(live_ch_db, env=live_env, runner=runner)
            except Exception as exc:
                print(f"seed-snapshots: scratch CH cleanup skipped for {live_ch_db}: {exc}", file=sys.stderr)
        shutil.rmtree(stage_root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Prebuilt Rust footprint merge & Kafka topic creation
# ---------------------------------------------------------------------------


def merge_prebuilt_rust_footprint(built_path: Path, out_dir: Path, map_paths: Sequence[Path]) -> None:
    built_doc = json.loads(built_path.read_text(encoding="utf-8"))
    built_shared = built_doc.get("shared") or {}
    built_files = set(built_shared.get("files") or ())
    built_recs = set(built_shared.get("recorders") or ("rust_footprint.py/3",))
    out_dir.mkdir(parents=True, exist_ok=True)
    for map_path in map_paths:
        doc = json.loads(map_path.read_text(encoding="utf-8"))
        shared = doc.setdefault("shared", {})
        shared["files"] = sorted(set(shared.get("files") or ()) | built_files)
        shared["recorders"] = sorted(set(shared.get("recorders") or ()) | built_recs)
        for fp in (doc.get("targets") or {}).values():
            if isinstance(fp, dict):
                fp["recorders"] = sorted(set(fp.get("recorders") or ()) | built_recs)
        dst = out_dir / map_path.name
        dst.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")


def create_kafka_topics(extra_topics: Sequence[str] = ()) -> int:
    """Create the live stack's prefixed Kafka topics (runs under uv run --no-sync python)."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    import create_test_kafka_topics as topics  # type: ignore[import-not-found]  # noqa: PLC0415 -- only importable in the uv environment
    from confluent_kafka.admin import (  # type: ignore[import-not-found]  # noqa: PLC0415 -- only importable in the uv environment
        AdminClient,
        NewTopic,
    )

    prefix = os.environ["KAFKA_PREFIX"]
    admin = AdminClient({"bootstrap.servers": os.environ["KAFKA_HOSTS"]})
    existing = set(admin.list_topics(timeout=30).topics)
    base_names = set(topics.topic_names()) | topics.listed_topics()
    for extra in extra_topics:
        cleaned = extra.strip()
        if cleaned:
            base_names.add(cleaned)
    wanted = sorted({prefix + t for t in base_names} - existing)
    if wanted:
        for future in admin.create_topics(
            [NewTopic(t, num_partitions=1, replication_factor=1) for t in wanted]
        ).values():
            future.result()
    print(f"created {len(wanted)} Kafka topics under {prefix}")
    return len(wanted)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="live_posthog.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("snapshot-root")
    p_port = sub.add_parser("free-port")
    p_port.add_argument("--owner-pid", type=int, default=None)
    p_topics = sub.add_parser("create-topics")
    p_topics.add_argument(
        "--extra-topics",
        default="",
        help="Comma-separated additional unprefixed topic names to create in the same batch",
    )

    p_e2e = sub.add_parser("e2e-workers")
    p_e2e.add_argument("--shell", action="store_true", help="Emit shell assignments to stdout and log line to stderr")

    p_wait = sub.add_parser("wait-ready")
    p_wait.add_argument("--name", required=True)
    p_wait.add_argument("--pid", type=int, required=True)
    p_wait.add_argument("--port", type=int, required=True)
    p_wait.add_argument("--url", required=True)
    p_wait.add_argument("--tries", type=int, default=480)
    p_wait.add_argument("--interval", type=float, default=0.25)
    p_wait.add_argument("--timeout", type=float, default=None)

    p_db_free = sub.add_parser("wait-db-free")
    p_db_free.add_argument("--db", required=True)

    p_pg_ready = sub.add_parser("pg-template-ready")
    p_pg_ready.add_argument("--template-db", required=True)
    p_pg_ready.add_argument("--format-comment", required=True)

    p_mig_pg = sub.add_parser("migrate-pg")
    p_mig_pg.add_argument("--repo", default=".")
    p_mig_pg.add_argument("--snapshot-root", required=True)
    p_mig_pg.add_argument("--live-db", required=True)
    p_mig_pg.add_argument("--template-key", required=True)
    p_mig_pg.add_argument("--base-env-file", default=None)
    p_mig_pg.add_argument("--live-db-is-base-clone", action="store_true")

    p_prep_persons = sub.add_parser("prepare-live-persons-only")
    p_prep_persons.add_argument("--repo", default=".")
    p_prep_persons.add_argument("--snapshot-root", required=True)
    p_prep_persons.add_argument("--live-db", required=True)
    p_prep_persons.add_argument("--template-key", required=True)

    p_snap_env = sub.add_parser("snapshot-base-env")
    p_snap_env.add_argument("--out", required=True)

    p_keeper = sub.add_parser("clean-ch-keeper")
    p_keeper.add_argument("--ch-db", required=True)

    p_mig_ch = sub.add_parser("migrate-ch")
    p_mig_ch.add_argument("--repo", default=".")
    p_mig_ch.add_argument("--snapshot-root", required=True)
    p_mig_ch.add_argument("--ch-cmd-json", required=True)
    p_mig_ch.add_argument("--ch-db", required=True)
    p_mig_ch.add_argument("--live-worker", required=True)
    p_mig_ch.add_argument("--logs-dir", required=True)

    p_merge = sub.add_parser("merge-prebuilt-rust-footprint")
    p_merge.add_argument("--built", required=True)
    p_merge.add_argument("--out-dir", required=True)
    p_merge.add_argument("maps", nargs="+")

    p_geoip = sub.add_parser("ensure-geoip")
    p_geoip.add_argument("--repo", default=".")

    p_tiktoken = sub.add_parser("ensure-tiktoken")
    p_tiktoken.add_argument("--repo", default=".")

    p_adopt = sub.add_parser("adopt-restored")
    p_adopt.add_argument("--snapshot-root", required=True)
    p_adopt.add_argument("--restored-root", default=None)

    p_cm = sub.add_parser("install-compiled-modules")
    p_cm.add_argument("--repo", default=".")

    p_seed = sub.add_parser("seed-snapshots")
    p_seed.add_argument("--repo", default=".")
    p_seed.add_argument("--snapshot-root", default=None)
    p_seed.add_argument("--only", choices=("both", "pg", "ch"), default="both")

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "snapshot-root":
        print(resolve_snapshot_root())
        return 0

    if args.cmd == "free-port":
        print(allocate_free_port(owner_pid=args.owner_pid))
        return 0

    if args.cmd == "create-topics":
        extras = [t.strip() for t in args.extra_topics.split(",") if t.strip()]
        create_kafka_topics(extra_topics=extras)
        return 0

    if args.cmd == "e2e-workers":
        plan = compute_e2e_workers(
            reserved_cpus=os.environ.get("ENACT_WORKER_CPUS"),
            playwright_override=os.environ.get("PLAYWRIGHT_WORKERS"),
            granian_override=os.environ.get("GRANIAN_WORKERS"),
        )
        print(plan.log_line(), file=sys.stderr)
        if args.shell:
            print(f"PW_WORKERS={plan.pw_workers}")
            print(f"PLAYWRIGHT_WORKERS={plan.pw_workers}")
            print(f"GRANIAN_WORKERS={plan.granian_workers}")
            print(f"PW_RESERVED_CPUS={plan.reserved_cpus}")
            print(f"PW_LIVE_CPUS={plan.live_cpus}")
            print(f"PW_EFFECTIVE_CPUS={plan.effective_cpus}")
        else:
            print(json.dumps(dataclasses.asdict(plan)))
        return 0

    if args.cmd == "wait-ready":
        ok = wait_ready(
            args.name,
            args.pid,
            args.port,
            args.url,
            tries=args.tries,
            interval=args.interval,
            timeout=args.timeout,
        )
        return 0 if ok else 1

    if args.cmd == "wait-db-free":
        return 0 if wait_db_free(args.db) else 1

    if args.cmd == "pg-template-ready":
        return 0 if pg_template_ready(args.template_db, args.format_comment) else 1

    if args.cmd == "prepare-live-persons-only":
        ok = prepare_live_persons_only(
            repo=Path(args.repo).resolve(),
            snapshot_root=Path(args.snapshot_root),
            live_db=args.live_db,
            template_key=args.template_key,
        )
        return 0 if ok else 1

    if args.cmd == "snapshot-base-env":
        write_private_base_env(Path(args.out), os.environ)
        return 0

    if args.cmd == "migrate-pg":
        loaded_base_env: dict[str, str] | None = None
        if args.base_env_file:
            raw_base_env = json.loads(Path(args.base_env_file).read_text(encoding="utf-8"))
            if not isinstance(raw_base_env, dict):
                raise RuntimeError(f"--base-env-file {args.base_env_file} must contain a JSON object")
            loaded_base_env = {str(k): str(v) for k, v in raw_base_env.items()}
        migrate_pg(
            repo=Path(args.repo).resolve(),
            snapshot_root=Path(args.snapshot_root),
            live_db=args.live_db,
            template_key=args.template_key,
            base_env=loaded_base_env,
            live_db_is_base_clone=args.live_db_is_base_clone,
        )
        return 0

    if args.cmd == "clean-ch-keeper":
        clean_ch_keeper(args.ch_db)
        return 0

    if args.cmd == "migrate-ch":
        ch_cmd = json.loads(args.ch_cmd_json)
        migrate_ch(
            repo=Path(args.repo).resolve(),
            snapshot_root=Path(args.snapshot_root),
            ch_cmd=ch_cmd,
            ch_db=args.ch_db,
            live_worker=args.live_worker,
            logs_dir=Path(args.logs_dir),
        )
        return 0

    if args.cmd == "merge-prebuilt-rust-footprint":
        merge_prebuilt_rust_footprint(
            Path(args.built),
            Path(args.out_dir),
            [Path(m) for m in args.maps],
        )
        return 0

    if args.cmd == "ensure-geoip":
        ensure_geoip(Path(args.repo).resolve())
        return 0

    if args.cmd == "ensure-tiktoken":
        ensure_tiktoken(Path(args.repo).resolve())
        return 0

    if args.cmd == "install-compiled-modules":
        return install_compiled_modules(Path(args.repo).resolve())

    if args.cmd == "adopt-restored":
        snap = Path(args.snapshot_root)
        restored = Path(args.restored_root or Path.cwd() / ".enact" / "state" / "restored-live-snapshots")
        adopted = adopt_restored_snapshots(snap, restored)
        if adopted:
            for name in adopted:
                print(f"live-snapshots: adopted the restored {name}", file=sys.stderr)
        elif not (restored.is_dir() and snap.exists() and restored.resolve() == snap.resolve()):
            label = "already present" if _all_restored_keys_present(snap, restored) else "nothing adopted"
            print(
                f"live-snapshots: {label} "
                f"(snapshot_root={snap} [live-v1:{_count_pointer_keys(snap, 'live-v1')}, ch-v1:{_count_pointer_keys(snap, 'ch-v1')}], "
                f"restored_root={restored} [exists={restored.is_dir()}, "
                f"live-v1:{_count_pointer_keys(restored, 'live-v1')}, ch-v1:{_count_pointer_keys(restored, 'ch-v1')}])",
                file=sys.stderr,
            )
        return 0

    if args.cmd == "seed-snapshots":
        seed_snapshots(
            repo=Path(args.repo).resolve(),
            snapshot_root=Path(args.snapshot_root) if args.snapshot_root else None,
            only=args.only,
        )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

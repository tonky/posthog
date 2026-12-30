"""Live Postgres (routed apps) and ClickHouse DDL migration snapshot cache helpers.

Provides deterministic key computation, canonical DDL tokenization and topological
ordering, atomic generation publishing/verification, and incremental subset base
selection for ``live_posthog.sh`` and CI rolling-cache validation.
"""

from __future__ import annotations

import argparse
import ast
import collections
import concurrent.futures
import contextlib
import fcntl
import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Iterator

PG_FORMAT_PREFIX = "enact-live-pg-v1"
PG_NON_MIGRATION_VERSION = "v2"
CH_FORMAT_PREFIX = "enact-live-ch-v3"
V3_FORMAT_PREFIX = "enact-test-template-v3"
_RETIRED_CH_FORMAT_PREFIXES = ("enact-live-ch-v1", "enact-live-ch-v2")
PG_REQUIRED_FILES = ("live-postgres.dump", "live-migrations.json")
CH_REQUIRED_FILES = ("ddl.json", "migrations.json", "seed_rows.json.gz")
V3_REQUIRED_FILES = ("postgres.dump", "persons.dump", "migrations.json")
_V3_GEN_RE = re.compile(r"^v3\.[0-9A-Za-z]{8}$")

TOKEN_CH_DB = "__ENACT_CH_DB__"
TOKEN_KAFKA_PREFIX = "__ENACT_KAFKA_PREFIX__"
TOKEN_KAFKA_BROKER = "__ENACT_KAFKA_BROKER__"
TOKEN_CH_ZK = "__ENACT_CH_ZK__"

MAX_SEED_TABLE_ROWS = 1_000_000
_POINTER_NAME = "current-v1"
_GEN_RE = re.compile(r"^v1\.[0-9A-Za-z._-]+$")
_KEY_RE = re.compile(r"^[a-f0-9]{64}$")
_CREATE_UUID_RE = re.compile(
    r"^(CREATE\s+(?:TABLE|VIEW|MATERIALIZED\s+VIEW|LIVE\s+VIEW|WINDOW\s+VIEW|DICTIONARY)"
    r"\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:`[^`]+`|\S+))\s+UUID\s+'[0-9a-fA-F-]+'",
    re.IGNORECASE,
)
_ZK_PATH_RE = re.compile(
    r"'(/clickhouse/(?:prod/)?tables/)(?:(?:enactzk_[0-9a-f]+|__ENACT_CH_ZK__)/)?(?:[0-9a-fA-F-]+_)?([^']*)'"
)
_SQL_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
    |(?P<line_comment>--[^\n]*)
    |(?P<block_comment>/\*[\s\S]*?\*/)
    |(?P<bquote>`(?:[^`]|``)*`)
    |(?P<dquote>"(?:[^"]|"")*")
    |(?P<squote>'(?:[^']|'')*')
    |(?P<punct>[.(),=;])
    |(?P<word>[A-Za-z0-9_]+)
    |(?P<other>\S)
    """,
    re.VERBOSE,
)
_MV_HEADER_STOP_WORDS = frozenset({"ENGINE", "POPULATE", "DEFINER", "SQL", "COMMENT", "AS"})
_VIEW_ENGINES = frozenset({"MaterializedView", "View", "LiveView", "WindowView"})
_OVERLAY_ENGINES = frozenset({"Buffer", "Distributed"})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextlib.contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an exclusive advisory flock on ``lock_path``."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _hash_paths(repo_root: Path, paths: list[Path], extra: list[str]) -> str:
    digest = hashlib.sha256()
    for item in extra:
        digest.update(item.encode("utf-8"))
        digest.update(b"\0")
    seen: set[Path] = set()
    for path in sorted(paths):
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        rel = path.relative_to(repo_root).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _parse_pointer(key_dir: Path) -> Path | None:
    pointer = key_dir / _POINTER_NAME
    if not pointer.is_file():
        return None
    lines = pointer.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) != 1:
        return None
    target_name = lines[0].strip()
    if not _GEN_RE.fullmatch(target_name):
        return None
    gen_dir = key_dir / target_name
    return gen_dir if gen_dir.is_dir() else None


def verify_generation(
    gen_dir: Path,
    format_prefix: str,
    expected_key: str,
    required_files: tuple[str, ...],
) -> str | None:
    """Validate manifest, checksums, and non-empty required artifacts; return runtime tag on success."""
    manifest_path = gen_dir / "manifest"
    if not manifest_path.is_file():
        return None
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    header_parts = lines[0].split(" ", 1)
    if header_parts[0] != f"{format_prefix}:{expected_key}":
        return None
    runtime_tag = header_parts[1].strip() if len(header_parts) > 1 else ""
    recorded: dict[str, str] = {}
    for entry in lines[1:]:
        if "  " not in entry:
            return None
        digest, name = entry.split("  ", 1)
        if name not in required_files or name in recorded:
            return None
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            return None
        recorded[name] = digest
    if set(recorded) != set(required_files):
        return None
    for name, expected_hash in recorded.items():
        candidate = gen_dir / name
        if not candidate.is_file() or candidate.stat().st_size == 0:
            return None
        if sha256_file(candidate) != expected_hash:
            return None
    return runtime_tag


def resolve_verified_generation(
    store_root: Path,
    format_prefix: str,
    key: str,
    required_files: tuple[str, ...],
    expected_runtime_tag: str | None = None,
) -> Path | None:
    """Return verified ``current-v1`` generation dir for ``key``, or ``None``."""
    if not _KEY_RE.fullmatch(key):
        return None
    key_dir = store_root / key
    gen_dir = _parse_pointer(key_dir)
    if gen_dir is None:
        return None
    runtime_tag = verify_generation(gen_dir, format_prefix, key, required_files)
    if runtime_tag is None:
        return None
    if expected_runtime_tag is not None and runtime_tag != expected_runtime_tag:
        return None
    return gen_dir


def diagnose_snapshot_miss(
    store_root: Path,
    format_prefix: str,
    key: str,
    required_files: tuple[str, ...],
    expected_runtime_tag: str | None = None,
) -> str:
    """Classify why an exact snapshot lookup missed: ``missing``, ``stale``, or ``corrupt``."""
    if not store_root.is_dir():
        return "missing"
    key_dir = store_root / key if _KEY_RE.fullmatch(key) else None
    if key_dir is not None and key_dir.exists():
        gen_dir = resolve_verified_generation(
            store_root,
            format_prefix,
            key,
            required_files,
            expected_runtime_tag=expected_runtime_tag,
        )
        if gen_dir is None:
            return "corrupt"
    try:
        other_keys = [
            entry
            for entry in store_root.iterdir()
            if entry.is_dir() and _KEY_RE.fullmatch(entry.name) and entry.name != key
        ]
    except OSError:
        return "missing"
    return "stale" if other_keys else "missing"


def verify_v3_template_generation(
    v3_root: Path,
    template_key: str,
    pg_major: str,
) -> Path | None:
    """Verify a restored ``backend-templates/v3/<template_key>`` archive before cloning.

    Validates the ``current-v3`` pointer, exact ``enact-test-template-v3:<template_key> pg<major>``
    header (covering schema, routing, migrations, and Postgres runtime major), and non-empty
    SHA-256 checksums for ``postgres.dump``, ``persons.dump``, and ``migrations.json``.
    """
    if not _KEY_RE.fullmatch(template_key):
        return None
    key_dir = v3_root / template_key
    pointer = key_dir / "current-v3"
    if not pointer.is_file():
        return None
    lines = pointer.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) != 1:
        return None
    gen_name = lines[0].strip()
    if not _V3_GEN_RE.fullmatch(gen_name):
        return None
    gen_dir = key_dir / gen_name
    if not gen_dir.is_dir():
        return None
    runtime_tag = verify_generation(gen_dir, V3_FORMAT_PREFIX, template_key, V3_REQUIRED_FILES)
    if runtime_tag != f"pg{pg_major}":
        return None
    return gen_dir


def seed_attempt_path(snapshot_root: Path, store: str) -> Path:
    """Return the hidden receipt file path for a ``seed-snapshots`` attempt outside the cached store dirs."""
    return snapshot_root / f".seed-attempt-{store}.json"


def write_seed_attempt(
    snapshot_root: Path,
    store: str,
    status: str,
    *,
    key: str = "",
    runtime_tag: str = "",
    error: str = "",
) -> Path:
    """Atomically record the status of a dedicated ``seed-snapshots`` attempt."""
    snapshot_root.mkdir(parents=True, exist_ok=True)
    path = seed_attempt_path(snapshot_root, store)
    payload = {
        "store": store,
        "status": status,
        "key": key,
        "runtime_tag": runtime_tag,
        "error": error,
    }
    tmp = snapshot_root / f".seed-attempt-{store}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def _read_seed_attempt(snapshot_root: Path, store: str) -> dict | None:
    path = seed_attempt_path(snapshot_root, store)
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "corrupt"}
    return doc if isinstance(doc, dict) else {"status": "corrupt"}


def touch_generation_activity(gen_dir: Path, *, now: float | None = None) -> bool:
    """Refresh mtime on a verified key directory and its active generation markers.

    Host GC (``gha-cache-gc``) ranks keyed cache families by the newest mtime
    under each key directory. Updating ``current-v1``, ``manifest``, ``gen_dir``,
    and ``key_dir`` keeps hot snapshots alive without adding new files (so
    ``verify_store`` and cache-delta checks remain unchanged).
    """
    key_dir = gen_dir.parent
    times = None if now is None else (now, now)
    touched = False
    last_err: OSError | None = None
    for path in (key_dir / _POINTER_NAME, gen_dir / "manifest", gen_dir, key_dir):
        if not path.exists():
            continue
        try:
            os.utime(path, times)
            touched = True
        except OSError as exc:
            last_err = exc
    if not touched and last_err is not None:
        print(f"snapshot activity refresh skipped for {key_dir.name}: {last_err}", file=sys.stderr)
    return touched


def touch_verified_generation(
    store_root: Path,
    format_prefix: str,
    key: str,
    required_files: tuple[str, ...],
    expected_runtime_tag: str | None = None,
    *,
    now: float | None = None,
) -> Path | None:
    """Verify ``key`` in ``store_root`` and refresh its activity mtime on success.

    Best-effort against ``OSError`` (e.g. concurrent ``gha-cache-gc`` deletion
    during re-resolve/rehash/utime) so an already-verified restore never fails.
    """
    try:
        gen_dir = resolve_verified_generation(
            store_root,
            format_prefix,
            key,
            required_files,
            expected_runtime_tag=expected_runtime_tag,
        )
    except OSError as exc:
        print(f"snapshot activity refresh skipped for {key}: {exc}", file=sys.stderr)
        return None
    if gen_dir is None:
        return None
    touch_generation_activity(gen_dir, now=now)
    return gen_dir


def publish_generation(
    store_root: Path,
    format_prefix: str,
    key: str,
    runtime_tag: str,
    files: dict[str, bytes],
) -> Path:
    """Atomically stage ``files`` + ``manifest`` into ``v1.<uuid>`` and swap ``current-v1``."""
    key_dir = store_root / key
    key_dir.mkdir(parents=True, exist_ok=True)
    gen_name = f"v1.{uuid.uuid4().hex[:8]}"
    stage_dir = key_dir / f".staging-{gen_name}"
    final_dir = key_dir / gen_name
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        manifest_lines = [f"{format_prefix}:{key} {runtime_tag}".rstrip()]
        for name in sorted(files):
            payload = files[name]
            if not payload:
                raise ValueError(f"refusing to publish empty artifact {name}")
            (stage_dir / name).write_bytes(payload)
            manifest_lines.append(f"{sha256_bytes(payload)}  {name}")
        (stage_dir / "manifest").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
        stage_dir.rename(final_dir)
        pointer_tmp = key_dir / f".{_POINTER_NAME}.{uuid.uuid4().hex[:8]}"
        pointer_tmp.write_text(f"{gen_name}\n", encoding="utf-8")
        pointer_tmp.replace(key_dir / _POINTER_NAME)
        for child in key_dir.iterdir():
            if child.name == gen_name or child.name in {_POINTER_NAME} or child.name.endswith(".lock"):
                continue
            if child.is_dir() and (child.name.startswith("v1.") or child.name.startswith(".staging-")):
                shutil.rmtree(child, ignore_errors=True)
            elif child.is_file() and child.name.startswith(f".{_POINTER_NAME}."):
                child.unlink(missing_ok=True)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        shutil.rmtree(final_dir, ignore_errors=True)
        raise
    return final_dir


def _prune_retired_entry(entry: Path, store_root: Path) -> None:
    lock_path = store_root / f"{entry.name}.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                shutil.rmtree(entry, ignore_errors=True)
                for suffix in (".migrate.lock", ".publish.lock"):
                    (store_root / f"{entry.name}{suffix}").unlink(missing_ok=True)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def verify_store(
    store_root: Path,
    format_prefix: str,
    required_files: tuple[str, ...],
    retired_prefixes: tuple[str, ...] = (),
) -> tuple[bool, list[str]]:
    """Audit every key directory in ``store_root``; return ``(has_any_valid, errors)``."""
    if not store_root.exists():
        return False, []
    if not store_root.is_dir():
        return False, [f"{store_root} is not a directory"]
    has_valid = False
    errors: list[str] = []
    for entry in sorted(store_root.iterdir()):
        if entry.name.endswith(".lock") and entry.is_file():
            continue
        if not entry.is_dir() or not _KEY_RE.fullmatch(entry.name):
            errors.append(f"unexpected entry {entry}")
            continue
        pointer = entry / _POINTER_NAME
        if not pointer.exists():
            # A crashed staging dir or empty lock-only key directory without current-v1 cannot be transported cleanly.
            children = [p.name for p in entry.iterdir() if not p.name.endswith(".lock")]
            if children:
                errors.append(f"missing {_POINTER_NAME} in {entry}")
            continue
        gen_dir = _parse_pointer(entry)
        if gen_dir is None:
            errors.append(f"invalid {_POINTER_NAME} in {entry}")
            continue
        if verify_generation(gen_dir, format_prefix, entry.name, required_files) is None:
            if any(verify_generation(gen_dir, rp, entry.name, required_files) is not None for rp in retired_prefixes):
                _prune_retired_entry(entry, store_root)
                continue
            errors.append(f"corrupt generation {gen_dir}")
            continue
        has_valid = True
    return has_valid, errors


# ---------------------------------------------------------------------------
# Postgres routed live-migration cache helpers
# ---------------------------------------------------------------------------


_ROUTED_APP_LABEL_RE = re.compile(r"[a-z_][a-z0-9_]*", re.ASCII)


def _import_yaml():
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError(
            "PyYAML is required to parse products/db_routing.yaml; invoke via 'uv run --no-sync python'"
        ) from exc
    return yaml


def routed_apps(repo_root: Path) -> list[str]:
    """Return sorted unique validated ``app_label`` entries from ``products/db_routing.yaml``.

    Mirrors ``posthog/product_db_config.py::load_product_db_routes``:
    - Missing file returns ``[]``.
    - Incomplete route entries (missing/empty ``app_label`` or ``database``) are skipped with a warning.
    - Missing PyYAML, unparsable YAML, wrong structure, or any invalid ``app_label`` outside
      ``[a-z_][a-z0-9_]*`` raises an error (fail-closed) rather than silently skipping resets.
    """
    yaml = _import_yaml()
    routing = repo_root / "products" / "db_routing.yaml"
    if not routing.is_file():
        return []
    try:
        raw = yaml.safe_load(routing.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Malformed {routing}: {exc}") from exc
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise ValueError(f"Malformed {routing}: expected top-level mapping, got {type(raw).__name__}")
    if not raw:
        return []
    if "routes" not in raw:
        raise ValueError(f"Malformed {routing}: missing 'routes' key")
    routes_raw = raw["routes"]
    if not isinstance(routes_raw, list):
        raise ValueError(f"Malformed {routing}: 'routes' must be a list, got {type(routes_raw).__name__}")

    labels: set[str] = set()
    for idx, entry in enumerate(routes_raw):
        if not isinstance(entry, dict):
            raise ValueError(
                f"Malformed {routing}: route entry {idx} must be a mapping, got {type(entry).__name__}"
            )
        raw_label = entry.get("app_label", "")
        raw_db = entry.get("database", "")
        if not isinstance(raw_label, str):
            raise ValueError(
                f"Malformed {routing}: route entry {idx} 'app_label' must be a string, got {type(raw_label).__name__}"
            )
        if not isinstance(raw_db, str):
            raise ValueError(
                f"Malformed {routing}: route entry {idx} 'database' must be a string, got {type(raw_db).__name__}"
            )
        app_label = raw_label.strip()
        database = raw_db.strip()
        if not app_label or not database:
            print(
                f"live_migrate_cache: skipping incomplete product DB route in {routing}: "
                f"app_label={app_label!r}, database={database!r}",
                file=sys.stderr,
            )
            continue
        if not _ROUTED_APP_LABEL_RE.fullmatch(app_label):
            raise ValueError(
                f"Malformed {routing}: invalid app_label {app_label!r} (must match [a-z_][a-z0-9_]*)"
            )
        labels.add(app_label)
    return sorted(labels)


def format_routed_apps_sql(labels: list[str]) -> str:
    """Format validated routed app labels as a comma-separated SQL string literal list."""
    for app in labels:
        if not isinstance(app, str) or not _ROUTED_APP_LABEL_RE.fullmatch(app):
            raise ValueError(f"Invalid routed app_label {app!r} (must match [a-z_][a-z0-9_]*)")
    return ",".join(f"'{app}'" for app in labels)


# Product directories whose Django ``AppConfig.label`` differs from the directory name.
_PRODUCT_APP_LABELS = {"session_replay": "replay"}


def repo_pg_migration_files(repo_root: Path) -> list[Path]:
    """Collect Django migration files under ``posthog/``, ``ee/``, and ``products/``."""
    files: list[Path] = []
    for base in (
        repo_root / "posthog" / "migrations",
        repo_root / "posthog" / "session" / "migrations",
        repo_root / "ee" / "migrations",
    ):
        if base.is_dir():
            files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    products_dir = repo_root / "products"
    if products_dir.is_dir():
        for mig_dir in products_dir.glob("*/migrations"):
            files.extend(p for p in mig_dir.rglob("*.py") if "__pycache__" not in p.parts)
        for mig_dir in products_dir.glob("*/backend/migrations"):
            files.extend(p for p in mig_dir.rglob("*.py") if "__pycache__" not in p.parts)
    return sorted(set(files))


def repo_pg_migration_paths(repo_root: Path) -> tuple[set[str], dict[tuple[str, str], Path]]:
    """Return ``(repo_app_labels, {(app, migration_stem): path})`` present on disk."""
    apps: set[str] = set()
    mapping: dict[tuple[str, str], Path] = {}
    for path in repo_pg_migration_files(repo_root):
        if path.name == "__init__.py":
            continue
        rel_parts = path.relative_to(repo_root).parts
        if rel_parts[:3] == ("posthog", "session", "migrations"):
            app = "posthog_session"
        elif rel_parts[0] in {"posthog", "ee"}:
            app = rel_parts[0]
        elif rel_parts[0] == "products" and len(rel_parts) >= 3:
            app = _PRODUCT_APP_LABELS.get(rel_parts[1], rel_parts[1])
        else:
            continue
        apps.add(app)
        mapping[(app, path.stem)] = path
    return apps, mapping


def repo_pg_migrations(repo_root: Path) -> tuple[set[str], set[tuple[str, str]]]:
    """Return ``(repo_app_labels, {(app, migration_stem)})`` present on disk."""
    apps, mapping = repo_pg_migration_paths(repo_root)
    return apps, set(mapping)


def repo_pg_migration_hashes(repo_root: Path) -> tuple[set[str], dict[tuple[str, str], str]]:
    """Return ``(repo_app_labels, {(app, migration_stem): sha256})`` for migration files on disk."""
    apps, mapping = repo_pg_migration_paths(repo_root)
    return apps, {pair: sha256_file(path) for pair, path in mapping.items()}


def _load_template_inputs_module(repo_root: Path):
    """Load showcase/scripts/template_inputs.py from repo_root (falling back to overlay sibling)."""
    import importlib.util

    candidates = [
        repo_root / "showcase" / "scripts" / "template_inputs.py",
        Path(__file__).resolve().parents[2] / "showcase" / "scripts" / "template_inputs.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("_enact_live_template_inputs", path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    raise RuntimeError(
        "Unable to locate showcase/scripts/template_inputs.py for PG non-migration seed fingerprint"
    )


def pg_seed_and_schema_files(repo_root: Path) -> list[Path]:
    """Return all non-migration schema, model, facade, console, and seed inputs for live-pg."""
    ti = _load_template_inputs_module(repo_root)
    rel_paths = set(ti.list_schema_files(repo_root))
    rel_paths.add("posthog/management/commands/setup_test_environment.py")
    paths: list[Path] = [repo_root / rel for rel in sorted(rel_paths)]
    persons_dir = repo_root / "rust" / "persons_migrations"
    if persons_dir.is_dir():
        paths.extend(p for p in persons_dir.rglob("*") if p.is_file())
    return paths


def compute_pg_non_migration_hash(repo_root: Path, pg_major: str) -> str:
    """Hash non-migration Postgres schema, routing, model, and seed inputs for base compatibility.

    Covers every file from `showcase/scripts/template_inputs.py` (routing, migration commands,
    models, dashboard template facades & JSON seeds, admin console groups, migration helpers)
    plus `rust/persons_migrations/**` and `setup_test_environment.py`, so any seed/model edit
    rejects stale snapshots to cold rebuild instead of forward-reusing stale rows.
    """
    apps = routed_apps(repo_root)
    paths = pg_seed_and_schema_files(repo_root)
    extra = [
        PG_FORMAT_PREFIX,
        f"non_migration_version={PG_NON_MIGRATION_VERSION}",
        f"pg_major={pg_major}",
        f"routed_apps={','.join(apps)}",
    ]
    return _hash_paths(repo_root, paths, extra)


def build_pg_applied_hashes(repo_root: Path, applied: list[list[str]]) -> dict[str, str]:
    """Build ``{"app:name": sha256}`` content witnesses for all applied repo PG migrations."""
    repo_apps, current_hashes = repo_pg_migration_hashes(repo_root)
    witnesses: dict[str, str] = {}
    for row in applied:
        if len(row) != 2:
            continue
        app, name = row[0], row[1]
        if app in repo_apps and (app, name) in current_hashes:
            witnesses[f"{app}:{name}"] = current_hashes[(app, name)]
    return witnesses


def compute_pg_key(repo_root: Path, template_key: str, pg_major: str) -> str:
    """Compute deterministic cache key for routed live Postgres migrations."""
    apps = routed_apps(repo_root)
    non_mig_hash = compute_pg_non_migration_hash(repo_root, pg_major)
    paths = [
        repo_root / "products" / "db_routing.yaml",
        *repo_pg_migration_files(repo_root),
    ]
    extra = [
        PG_FORMAT_PREFIX,
        f"template_key={template_key}",
        f"pg_major={pg_major}",
        f"routed_apps={','.join(apps)}",
        f"non_migration_hash={non_mig_hash}",
    ]
    return _hash_paths(repo_root, paths, extra)


def select_pg_base(
    store_root: Path,
    repo_root: Path,
    template_key: str,
    pg_major: str,
) -> Path | None:
    """Select the newest verified live-pg snapshot whose applied migrations match disk bytes.

    Requires content-hash witnesses for every applied repo migration and matching
    non-migration inputs; legacy or unknown evidence is rejected (fail-closed to cold).
    """
    if not store_root.is_dir():
        return None
    current_routed = routed_apps(repo_root)
    repo_apps, current_hashes = repo_pg_migration_hashes(repo_root)
    expected_non_mig = compute_pg_non_migration_hash(repo_root, pg_major)
    runtime_tag = f"pg{pg_major}"
    best: tuple[tuple[int, int, float], Path] | None = None
    for entry in store_root.iterdir():
        if not entry.is_dir() or not _KEY_RE.fullmatch(entry.name):
            continue
        gen_dir = resolve_verified_generation(
            store_root, PG_FORMAT_PREFIX, entry.name, PG_REQUIRED_FILES, expected_runtime_tag=runtime_tag
        )
        if gen_dir is None:
            continue
        try:
            meta = json.loads((gen_dir / "live-migrations.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("routed_apps") != current_routed:
            continue
        if meta.get("non_migration_hash") != expected_non_mig:
            continue
        applied = meta.get("applied")
        applied_hashes = meta.get("applied_hashes")
        if not isinstance(applied, list) or not applied or not isinstance(applied_hashes, dict):
            continue
        compatible = True
        for row in applied:
            if not (isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) for x in row)):
                compatible = False
                break
            app, name = row[0], row[1]
            # Keep checking the app even if the entire migrations directory was removed.
            if (
                app in repo_apps
                or app == "posthog_session"
                or app in _PRODUCT_APP_LABELS.values()
                or f"{app}:{name}" in applied_hashes
            ):
                disk_hash = current_hashes.get((app, name))
                witness_hash = applied_hashes.get(f"{app}:{name}")
                if disk_hash is None or not isinstance(witness_hash, str) or witness_hash != disk_hash:
                    compatible = False
                    break
        if not compatible:
            continue
        same_template = 1 if meta.get("template_key") == template_key else 0
        rank = (same_template, len(applied), gen_dir.stat().st_mtime)
        if best is None or rank > best[0]:
            best = (rank, gen_dir)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# ClickHouse canonical DDL + migration snapshot cache helpers
# ---------------------------------------------------------------------------


def parse_ch_major_minor(version_output: str) -> str:
    """Extract ``major.minor`` from ClickHouse version string or server SELECT version()."""
    match = re.search(r"(\d+)\.(\d+)", version_output)
    if not match:
        raise ValueError(f"Cannot parse ClickHouse version from {version_output!r}")
    return f"{match.group(1)}.{match.group(2)}"


def _uv_lock_package_block(uv_lock: Path, package_names: tuple[str, ...]) -> str:
    if not uv_lock.is_file():
        return ""
    blocks = uv_lock.read_text(encoding="utf-8").split("\n[[package]]\n")
    matched = []
    for block in blocks:
        for pkg in package_names:
            if f'name = "{pkg}"' in block:
                matched.append(block)
                break
    return "\n".join(sorted(matched))


def ch_migration_files(repo_root: Path) -> list[Path]:
    """Return sorted ClickHouse migration source files."""
    files: list[Path] = []
    for base in (repo_root / "posthog" / "clickhouse" / "migrations", repo_root / "ee" / "clickhouse" / "migrations"):
        if base.is_dir():
            files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    products_dir = repo_root / "products"
    if products_dir.is_dir():
        for ch_dir in products_dir.glob("*/clickhouse"):
            files.extend(p for p in ch_dir.rglob("*.py") if "__pycache__" not in p.parts)
    return sorted(set(files))


_CH_PURE_DDL_CALL_NAMES = frozenset(
    {
        "run_sql_with_exceptions",
        "run_sql_with_exceptions_on_cluster",
        "RunSQL",
        "CreateTable",
        "AlterTable",
        "DropTable",
    }
)
_CH_PG_DISALLOWED_IMPORT_TOKENS = (
    "django.db",
    "psycopg",
    "materialized_columns",
    "posthog.models",
    "ee.models",
    "posthog.tasks",
    "posthog.api",
)


def repo_ch_migration_paths(repo_root: Path) -> dict[tuple[str, str], Path]:
    """Return ``{(package_name, module_stem): path}`` for ClickHouse migrations on disk."""
    mapping: dict[tuple[str, str], Path] = {}
    for path in ch_migration_files(repo_root):
        if path.name == "__init__.py":
            continue
        rel = path.relative_to(repo_root).parts
        if len(rel) >= 4 and rel[0] in {"posthog", "ee"} and rel[1] == "clickhouse" and rel[2] == "migrations":
            pkg = f"{rel[0]}.clickhouse.migrations"
            mapping[(pkg, path.stem)] = path
        elif len(rel) >= 4 and rel[0] == "products" and rel[2] == "clickhouse":
            pkg = ".".join(rel[:-1])
            mapping[(pkg, path.stem)] = path
    return mapping


def repo_ch_migrations(repo_root: Path) -> set[tuple[str, str]]:
    """Return ``{(package_name, module_stem)}`` for ClickHouse migrations on disk."""
    return set(repo_ch_migration_paths(repo_root))


def repo_ch_migration_hashes(repo_root: Path) -> dict[tuple[str, str], str]:
    """Return ``{(package_name, module_stem): sha256}`` for ClickHouse migration files on disk."""
    return {pair: sha256_file(path) for pair, path in repo_ch_migration_paths(repo_root).items()}


CH_SCHEMA_SUPPORT_GLOBS: tuple[str, ...] = (
    "posthog/clickhouse/*.py",
    "posthog/clickhouse/client/*.py",
    "posthog/clickhouse/logs/*.py",
    "posthog/clickhouse/metrics/*.py",
    "posthog/clickhouse/preaggregation/*.py",
    "posthog/clickhouse/traces/*.py",
    "ee/clickhouse/materialized_columns/*.py",
    "posthog/models/*/sql*.py",
    "posthog/models/raw_sessions/*.py",
    "posthog/models/exchange_rate/*",
    "posthog/models/channel_type/*",
    "posthog/models/flag_evaluations/*",
    "posthog/models/event/new_events_schema.py",
    "posthog/models/web_preaggregated/*",
    "posthog/exchange_rate_constants.py",
    "posthog/raw_sessions_v3_ad_ids.py",
    "posthog/models/ai/pg_embeddings.py",
    "posthog/models/ai_events/person_shims.py",
    "posthog/models/usage_ingestion/billing_usage_records.py",
    "posthog/heatmaps/sql.py",
    "posthog/hogql/escape_sql.py",
    "posthog/kafka_client/topics.py",
    "posthog/run_mode.py",
    "posthog/settings/__init__.py",
    "posthog/settings/data_stores.py",
    "posthog/settings/kafka.py",
    "posthog/utils.py",
    "posthog/__init__.py",
    "products/*/backend/sql.py",
    "products/*/backend/models/sql.py",
    "products/*/backend/models/*_sql.py",
    "products/*/backend/sql/*.py",
    "products/*/backend/facade/clickhouse.py",
    "products/error_tracking/backend/embedding.py",
    "products/error_tracking/backend/indexed_embedding.py",
    "products/event_definitions/backend/models/property_definition.py",
    "products/ai_observability/backend/facade/limits.py",
)


def ch_seed_files(repo_root: Path) -> list[Path]:
    """Return sorted non-migration ClickHouse schema/DDL/seed support files.

    Covers every direct and 2nd-level DDL import of ClickHouse migrations (table definitions,
    engines, SQL modules, and seed CSV/JSON inputs) so any edit rotates both exact keys and
    base `non_migration_hash` (forcing a cold CH rebuild rather than reusing a stale base).
    """
    files: list[Path] = []
    for pat in CH_SCHEMA_SUPPORT_GLOBS:
        for p in repo_root.glob(pat):
            if (
                p.is_file()
                and "__pycache__" not in p.parts
                and "test" not in p.parts
                and not p.name.startswith("test_")
                and not p.name.endswith(".pyc")
            ):
                files.append(p)
    return sorted(set(files))


def compute_ch_non_migration_hash(repo_root: Path, ch_version: str) -> str:
    """Hash non-migration ClickHouse inputs (config, ORM lock, helper & seed modules) for base compatibility."""
    ch_major_minor = parse_ch_major_minor(ch_version)
    orm_block = _uv_lock_package_block(repo_root / "uv.lock", ("infi-clickhouse-orm", "infi.clickhouse-orm"))
    paths: list[Path] = [
        repo_root / "infra" / "clickhouse" / "config.xml",
        *ch_seed_files(repo_root),
    ]
    for path in ch_migration_files(repo_root):
        rel = path.relative_to(repo_root).parts
        is_numbered_mig = (
            path.name != "__init__.py"
            and len(rel) >= 4
            and rel[0] in {"posthog", "ee"}
            and rel[1] == "clickhouse"
            and rel[2] == "migrations"
        )
        if not is_numbered_mig:
            paths.append(path)
    extra = [
        CH_FORMAT_PREFIX,
        f"ch_major_minor={ch_major_minor}",
        f"orm_lock={orm_block}",
    ]
    return _hash_paths(repo_root, paths, extra)


def build_ch_applied_hashes(repo_root: Path, applied: list[list[str]]) -> dict[str, str]:
    """Build ``{"package:module": sha256}`` content witnesses for applied ClickHouse migrations."""
    current_hashes = repo_ch_migration_hashes(repo_root)
    witnesses: dict[str, str] = {}
    for row in applied:
        if len(row) != 2:
            continue
        pkg, mod = row[0], row[1]
        if (pkg, mod) in current_hashes:
            witnesses[f"{pkg}:{mod}"] = current_hashes[(pkg, mod)]
    return witnesses


def _call_leaf_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def is_ch_migration_pg_independent(path: Path) -> tuple[bool, str]:
    """Statically prove a ClickHouse migration is pure DDL with no Postgres/ORM dependency.

    Fail-closed: returns ``(False, reason)`` for ``RunPython``, custom functions/classes,
    Django DB/model imports, dynamic ``operations``, unknown operation constructors, or
    parse errors.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError) as exc:
        return False, f"parse_error:{exc.__class__.__name__}"

    operations_nodes: list[ast.expr] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return False, f"defines_{node.__class__.__name__}:{node.name}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                if any(tok in mod for tok in _CH_PG_DISALLOWED_IMPORT_TOKENS) or mod.endswith(".models"):
                    return False, f"disallowed_import:{mod}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if any(tok in mod for tok in _CH_PG_DISALLOWED_IMPORT_TOKENS) or mod.endswith(".models"):
                return False, f"disallowed_import:{mod}"
            for alias in node.names:
                if alias.name == "RunPython":
                    return False, "imports_RunPython"
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "operations":
                    operations_nodes.append(node.value)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "operations" and node.value is not None:
                operations_nodes.append(node.value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "RunPython":
            return False, "uses_RunPython"
        if isinstance(node, ast.Attribute) and node.attr == "RunPython":
            return False, "uses_RunPython"

    if len(operations_nodes) != 1 or not isinstance(operations_nodes[0], (ast.List, ast.Tuple)):
        return False, "missing_or_dynamic_operations"

    for elem in operations_nodes[0].elts:
        if not isinstance(elem, ast.Call):
            return False, f"non_call_operation:{elem.__class__.__name__}"
        leaf = _call_leaf_name(elem.func)
        if leaf not in _CH_PURE_DDL_CALL_NAMES:
            return False, f"unknown_operation:{leaf or 'expr'}"

    return True, "pure_ddl"


def pending_ch_migrations_pg_independent(repo_root: Path, base_gen_dir: Path) -> tuple[bool, list[str]]:
    """Return ``(all_independent, reasons)`` for CH migrations pending beyond ``base_gen_dir``."""
    try:
        meta = json.loads((base_gen_dir / "migrations.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, ["unreadable_base_migrations_json"]
    applied_raw = meta.get("applied")
    if not isinstance(applied_raw, list):
        return False, ["missing_applied_list"]
    applied_set = {
        (row[0], row[1])
        for row in applied_raw
        if isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) for x in row)
    }
    mig_paths = repo_ch_migration_paths(repo_root)
    pending = [
        (pair, path)
        for pair, path in sorted(mig_paths.items())
        if pair[0] in {"posthog.clickhouse.migrations", "ee.clickhouse.migrations"} and pair not in applied_set
    ]
    reasons: list[str] = []
    for (pkg, mod), path in pending:
        ok, reason = is_ch_migration_pg_independent(path)
        if not ok:
            reasons.append(f"{pkg}.{mod}:{reason}")
    return len(reasons) == 0, reasons


def compute_ch_key(repo_root: Path, ch_version: str) -> str:
    """Compute deterministic cache key for ClickHouse schema & ORM migration snapshot."""
    ch_major_minor = parse_ch_major_minor(ch_version)
    orm_block = _uv_lock_package_block(repo_root / "uv.lock", ("infi-clickhouse-orm", "infi.clickhouse-orm"))
    paths = [
        repo_root / "infra" / "clickhouse" / "config.xml",
        *ch_seed_files(repo_root),
        *ch_migration_files(repo_root),
    ]
    extra = [
        CH_FORMAT_PREFIX,
        f"ch_major_minor={ch_major_minor}",
        f"orm_lock={orm_block}",
    ]
    return _hash_paths(repo_root, paths, extra)


def canonicalize_ddl(ddl: str, ch_db: str, kafka_prefix: str, kafka_broker: str) -> str:
    """Strip Atomic UUIDs and replace environment-specific DB/Kafka/Keeper identifiers with tokens."""
    out = _CREATE_UUID_RE.sub(r"\1", ddl.strip())
    out = _ZK_PATH_RE.sub(rf"'\1{TOKEN_CH_ZK}/\2'", out)
    if ch_db:
        # Substitute ch_db BEFORE kafka_prefix so `<ch_db>` containing `<worker>_` is never split.
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(ch_db)}(?![A-Za-z0-9_])", TOKEN_CH_DB, out)
    if kafka_broker:
        out = out.replace(kafka_broker, TOKEN_KAFKA_BROKER)
    if kafka_prefix:
        out = out.replace(kafka_prefix, TOKEN_KAFKA_PREFIX)
    return out


def instantiate_ddl(
    ddl: str,
    ch_db: str,
    kafka_prefix: str,
    kafka_broker: str,
    zk_prefix: str,
) -> str:
    """Rehydrate a canonicalized ClickHouse DDL statement for an isolated target database."""
    return (
        ddl.replace(TOKEN_CH_ZK, zk_prefix)
        .replace(TOKEN_CH_DB, ch_db)
        .replace(TOKEN_KAFKA_PREFIX, kafka_prefix)
        .replace(TOKEN_KAFKA_BROKER, kafka_broker)
    )


def _iter_sql_header_tokens(ddl: str) -> Iterator[tuple[str, str]]:
    for match in _SQL_TOKEN_RE.finditer(ddl):
        kind = match.lastgroup
        raw = match.group(0)
        if kind in {"ws", "line_comment", "block_comment"}:
            continue
        if kind == "bquote":
            yield ("IDENT", raw[1:-1].replace("``", "`"))
        elif kind == "dquote":
            yield ("IDENT", raw[1:-1].replace('""', '"'))
        elif kind == "squote":
            yield ("STRING", raw[1:-1].replace("''", "'"))
        elif kind == "punct":
            yield ("PUNCT", raw)
        elif kind == "word":
            yield ("WORD", raw)
        else:
            yield ("OTHER", raw)


def _read_qualified_ident(tokens: list[tuple[str, str]], idx: int) -> tuple[str | None, str, int] | None:
    if idx >= len(tokens) or tokens[idx][0] not in {"WORD", "IDENT"}:
        return None
    first = tokens[idx][1]
    if idx + 2 < len(tokens) and tokens[idx + 1] == ("PUNCT", ".") and tokens[idx + 2][0] in {"WORD", "IDENT"}:
        return (first, tokens[idx + 2][1], idx + 3)
    return (None, first, idx + 1)


def _parse_created_object_name(ddl: str) -> str | None:
    tokens: list[tuple[str, str]] = []
    for tok in _iter_sql_header_tokens(ddl):
        tokens.append(tok)
        if len(tokens) >= 20:
            break
    if not tokens or tokens[0][0] != "WORD" or tokens[0][1].upper() != "CREATE":
        return None
    idx = 1
    if (
        idx + 1 < len(tokens)
        and tokens[idx][0] == "WORD"
        and tokens[idx][1].upper() == "OR"
        and tokens[idx + 1][0] == "WORD"
        and tokens[idx + 1][1].upper() == "REPLACE"
    ):
        idx += 2
    if idx < len(tokens) and tokens[idx][0] == "WORD" and tokens[idx][1].upper() == "TEMPORARY":
        idx += 1
    if idx >= len(tokens) or tokens[idx][0] != "WORD":
        return None
    head = tokens[idx][1].upper()
    if head in {"TABLE", "VIEW", "DICTIONARY"}:
        idx += 1
    elif (
        head in {"MATERIALIZED", "LIVE", "WINDOW"}
        and idx + 1 < len(tokens)
        and tokens[idx + 1][0] == "WORD"
        and tokens[idx + 1][1].upper() == "VIEW"
    ):
        idx += 2
    else:
        return None
    if (
        idx + 2 < len(tokens)
        and [t[1].upper() if t[0] == "WORD" else "" for t in tokens[idx : idx + 3]] == ["IF", "NOT", "EXISTS"]
    ):
        idx += 3
    parsed = _read_qualified_ident(tokens, idx)
    return parsed[1] if parsed is not None else None


def _parse_mv_to_target(ddl: str) -> tuple[str | None, str] | None:
    """Return ``(target_db_or_none, target_table)`` for ``CREATE MATERIALIZED VIEW ... TO ...``."""
    tokens: list[tuple[str, str]] = []
    for tok in _iter_sql_header_tokens(ddl):
        tokens.append(tok)
        if tok == ("PUNCT", "(") or (tok[0] == "WORD" and tok[1].upper() in _MV_HEADER_STOP_WORDS):
            break
    if not tokens or tokens[0][0] != "WORD" or tokens[0][1].upper() != "CREATE":
        return None
    idx = 1
    if (
        idx + 1 < len(tokens)
        and tokens[idx][0] == "WORD"
        and tokens[idx][1].upper() == "OR"
        and tokens[idx + 1][0] == "WORD"
        and tokens[idx + 1][1].upper() == "REPLACE"
    ):
        idx += 2
    if (
        idx + 1 >= len(tokens)
        or tokens[idx][0] != "WORD"
        or tokens[idx][1].upper() != "MATERIALIZED"
        or tokens[idx + 1][0] != "WORD"
        or tokens[idx + 1][1].upper() != "VIEW"
    ):
        return None
    idx += 2
    if (
        idx + 2 < len(tokens)
        and [t[1].upper() if t[0] == "WORD" else "" for t in tokens[idx : idx + 3]] == ["IF", "NOT", "EXISTS"]
    ):
        idx += 3
    view_ident = _read_qualified_ident(tokens, idx)
    if view_ident is None:
        return None
    idx = view_ident[2]
    while idx < len(tokens):
        kind, val = tokens[idx]
        upper = val.upper() if kind == "WORD" else ""
        if (kind == "PUNCT" and val == "(") or upper in _MV_HEADER_STOP_WORDS:
            return None
        if upper == "TO":
            if idx + 1 < len(tokens) and tokens[idx + 1][0] == "WORD" and tokens[idx + 1][1].upper() == "INNER":
                return None
            target = _read_qualified_ident(tokens, idx + 1)
            return (target[0], target[1]) if target is not None else None
        idx += 1
    return None


def filter_dangling_materialized_views(rows: list[dict], ch_db: str) -> list[dict]:
    """Skip MaterializedView rows whose same-DB ``TO [db.]table`` target is missing from ``rows``."""
    same_dbs = {d for d in (ch_db, TOKEN_CH_DB) if d}
    kept = list(rows)
    while True:
        available = {
            obj_name
            for row in kept
            for obj_name in (_parse_created_object_name(row.get("ddl", "")) or row.get("name"),)
            if obj_name
        }
        next_kept: list[dict] = []
        dropped_any = False
        for row in kept:
            ddl = row.get("ddl", "")
            is_mv = row.get("engine") == "MaterializedView" or (
                not row.get("engine") and _parse_mv_to_target(ddl) is not None
            )
            target = _parse_mv_to_target(ddl) if is_mv else None
            if target is not None:
                target_db, target_table = target
                if (target_db is None or target_db in same_dbs) and target_table not in available:
                    mv_name = _parse_created_object_name(ddl) or row.get("name") or "<unnamed_mv>"
                    qual_target = f"{target_db}.{target_table}" if target_db else target_table
                    print(
                        f"ch-snapshot: skipping dangling MaterializedView {mv_name} -> {qual_target}",
                        file=sys.stderr,
                    )
                    dropped_any = True
                    continue
            next_kept.append(row)
        kept = next_kept
        if not dropped_any:
            return kept


def _table_tier(engine: str) -> int:
    if engine in _VIEW_ENGINES:
        return 3
    if engine == "Dictionary":
        return 2
    if engine in _OVERLAY_ENGINES:
        return 1
    return 0


def _referenced_tables(row: dict, all_names: set[str], ch_db: str) -> set[str]:
    deps: set[str] = set()
    for dep in row.get("dependencies_table") or ():
        short = dep.split(".")[-1].strip("`")
        if short in all_names and short != row["name"]:
            deps.add(short)
    ddl = row.get("ddl") or ""
    db_patterns = (re.escape(ch_db), re.escape(TOKEN_CH_DB))
    for db_pat in db_patterns:
        if not db_pat:
            continue
        for m in re.finditer(rf"`?{db_pat}`?\.`?([A-Za-z0-9_]+)`?", ddl):
            cand = m.group(1)
            if cand in all_names and cand != row["name"]:
                deps.add(cand)
    # Dictionaries or MVs can reference bare table names in `TO tbl` / `FROM tbl` / `TABLE 'tbl'`.
    for m in re.finditer(r"\b(?:TO|FROM|JOIN|TABLE)\s+`?([A-Za-z0-9_]+)`?", ddl, re.IGNORECASE):
        cand = m.group(1)
        if cand in all_names and cand != row["name"]:
            deps.add(cand)
    return deps


def group_ddl_waves(rows: list[dict], ch_db: str) -> list[list[dict]]:
    """Group ClickHouse DDL rows into dependency-safe parallel waves.

    Tier 0 (base tables: MergeTree/Replicated*/Kafka/etc.) has no inter-table dependencies
    and executes as a single parallel wave. Tiers 1-3 (Buffer/Distributed, Dictionary,
    Views/MVs) are grouped into Kahn topological waves where every statement in a wave has
    indegree 0 relative to prior waves; any cycle fallback emits single-element serial waves
    in deterministic alphabetical order.
    """
    by_tier: dict[int, list[dict]] = {0: [], 1: [], 2: [], 3: []}
    for row in rows:
        by_tier[_table_tier(row.get("engine", ""))].append(row)

    all_names = {r["name"] for r in rows}
    waves: list[list[dict]] = []
    emitted: set[str] = set()

    for tier in (0, 1, 2, 3):
        tier_rows = sorted(by_tier[tier], key=lambda r: r["name"])
        if not tier_rows:
            continue
        if tier == 0:
            waves.append(tier_rows)
            emitted.update(r["name"] for r in tier_rows)
            continue
        tier_names = {r["name"] for r in tier_rows}
        row_by_name = {r["name"]: r for r in tier_rows}
        rdeps: dict[str, list[str]] = collections.defaultdict(list)
        indegree: dict[str, int] = {}
        for r in tier_rows:
            deps = {d for d in _referenced_tables(r, all_names, ch_db) if d in tier_names and d not in emitted}
            indegree[r["name"]] = len(deps)
            for d in deps:
                rdeps[d].append(r["name"])

        ready = sorted(name for name, deg in indegree.items() if deg == 0)
        tier_done: set[str] = set()
        while ready:
            wave_names = list(ready)
            ready = []
            waves.append([row_by_name[name] for name in wave_names])
            for name in wave_names:
                tier_done.add(name)
                emitted.add(name)
                for nxt in sorted(rdeps.get(name, ())):
                    indegree[nxt] -= 1
                    if indegree[nxt] == 0:
                        ready.append(nxt)
            ready.sort()
        # Any cycle fallback preserves deterministic serial alphabetical order without dropping objects.
        if len(tier_done) < len(tier_rows):
            for name in sorted(n for n in row_by_name if n not in tier_done):
                waves.append([row_by_name[name]])
                emitted.add(name)
    return waves


def order_ddl_statements(rows: list[dict], ch_db: str) -> list[dict]:
    """Order ClickHouse objects: base tables -> Buffer/Distributed -> Dictionary -> Views/MVs."""
    return [row for wave in group_ddl_waves(rows, ch_db) for row in wave]


class CHHttpSession:
    """Persistent HTTP/1.1 keep-alive session for serial ClickHouse SQL execution."""

    def __init__(
        self,
        http_url: str,
        user: str = "default",
        password: str = "",
        timeout: float = 120.0,
    ) -> None:
        parsed = urllib.parse.urlparse(http_url.rstrip("/"))
        self._scheme = parsed.scheme or "http"
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path or "/"
        self._base_query = parsed.query
        self._user = user
        self._password = password
        self._timeout = timeout
        self._conn: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self._conn is None:
            if self._scheme == "https":
                self._conn = http.client.HTTPSConnection(self._host, self._port, timeout=self._timeout)
            else:
                self._conn = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def __enter__(self) -> CHHttpSession:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def query(
        self,
        sql: str,
        database: str | None = None,
        body: bytes | None = None,
    ) -> bytes:
        params = urllib.parse.parse_qsl(self._base_query, keep_blank_values=True)
        params.append(("query", sql))
        if database:
            params.append(("database", database))
        target = f"{self._base_path}?{urllib.parse.urlencode(params)}"
        data = body if body is not None else b""
        headers = {
            "Content-Type": "text/plain; charset=utf-8",
            "Connection": "keep-alive",
        }
        if self._user:
            headers["X-ClickHouse-User"] = self._user
        if self._password:
            headers["X-ClickHouse-Key"] = self._password

        conn = self._connect()
        try:
            conn.request("POST", target, body=data, headers=headers)
            resp = conn.getresponse()
            payload = resp.read()
            if resp.will_close or (resp.getheader("Connection") or "").lower() == "close":
                self.close()
            if resp.status >= 400:
                detail = payload.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"ClickHouse HTTP {resp.status} for `{sql[:120]}`: {detail}")
            return payload
        except (http.client.HTTPException, OSError):
            self.close()
            raise


def ch_http_query(
    http_url: str,
    sql: str,
    user: str = "default",
    password: str = "",
    database: str | None = None,
    body: bytes | None = None,
) -> bytes:
    """Execute a ClickHouse SQL statement or data load over HTTP."""
    params: dict[str, str] = {"query": sql}
    if database:
        params["database"] = database
    sep = "&" if "?" in http_url else "?"
    url = f"{http_url.rstrip('/')}{sep}{urllib.parse.urlencode(params)}"
    data = body if body is not None else b""
    req = urllib.request.Request(url, data=data, method="POST")
    if user:
        req.add_header("X-ClickHouse-User", user)
    if password:
        req.add_header("X-ClickHouse-Key", password)
    req.add_header("Content-Type", "text/plain; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ClickHouse HTTP {exc.code} for `{sql[:120]}`: {detail}") from exc


def ch_http_json_rows(
    http_url: str,
    sql: str,
    user: str = "default",
    password: str = "",
) -> list[dict]:
    raw = ch_http_query(http_url, f"{sql} FORMAT JSON", user=user, password=password)
    return json.loads(raw.decode("utf-8")).get("data", [])


def select_ch_base(store_root: Path, repo_root: Path, ch_version: str) -> Path | None:
    """Select the newest verified ClickHouse schema snapshot whose applied migrations match disk bytes.

    Requires content-hash witnesses for every applied migration and matching non-migration
    inputs; legacy or unknown evidence is rejected (fail-closed to cold).
    """
    if not store_root.is_dir():
        return None
    ch_major_minor = parse_ch_major_minor(ch_version)
    current_hashes = repo_ch_migration_hashes(repo_root)
    expected_non_mig = compute_ch_non_migration_hash(repo_root, ch_version)
    runtime_tag = f"ch{ch_major_minor}"
    best: tuple[tuple[int, float], Path] | None = None
    for entry in store_root.iterdir():
        if not entry.is_dir() or not _KEY_RE.fullmatch(entry.name):
            continue
        gen_dir = resolve_verified_generation(
            store_root, CH_FORMAT_PREFIX, entry.name, CH_REQUIRED_FILES, expected_runtime_tag=runtime_tag
        )
        if gen_dir is None:
            continue
        try:
            meta = json.loads((gen_dir / "migrations.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("non_migration_hash") != expected_non_mig:
            continue
        applied = meta.get("applied")
        applied_hashes = meta.get("applied_hashes")
        if not isinstance(applied, list) or not applied or not isinstance(applied_hashes, dict):
            continue
        compatible = True
        for row in applied:
            if not (isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) for x in row)):
                compatible = False
                break
            disk_hash = current_hashes.get((row[0], row[1]))
            witness_hash = applied_hashes.get(f"{row[0]}:{row[1]}")
            if disk_hash is None or not isinstance(witness_hash, str) or witness_hash != disk_hash:
                compatible = False
                break
        if not compatible:
            continue
        rank = (len(applied), gen_dir.stat().st_mtime)
        if best is None or rank > best[0]:
            best = (rank, gen_dir)
    return best[1] if best else None


def capture_ch_snapshot(
    snapshot_root: Path,
    repo_root: Path,
    key: str,
    ch_version: str,
    http_url: str,
    ch_db: str,
    kafka_prefix: str,
    kafka_broker: str,
    user: str,
    password: str,
) -> Path:
    """Export canonicalized ClickHouse DDL, applied ORM migrations, and seeded reference rows."""
    ch_major_minor = parse_ch_major_minor(ch_version)
    db_literal = ch_db.replace("'", "''")
    raw_tables = ch_http_json_rows(
        http_url,
        (
            "SELECT name, engine, create_table_query, dependencies_table, toUInt64(ifNull(total_rows, 0)) AS total_rows "
            f"FROM system.tables WHERE database = '{db_literal}' AND is_temporary = 0 ORDER BY name"
        ),
        user=user,
        password=password,
    )
    if not raw_tables:
        raise RuntimeError(f"No ClickHouse tables found in database {ch_db}")

    ddl_rows = filter_dangling_materialized_views(
        [
            {
                "name": row["name"],
                "engine": row["engine"],
                "ddl": row["create_table_query"],
                "dependencies_table": row.get("dependencies_table") or [],
            }
            for row in raw_tables
            if row.get("create_table_query")
        ],
        ch_db,
    )
    ordered = order_ddl_statements(ddl_rows, ch_db)
    canonical_statements = [
        {
            "name": row["name"],
            "engine": row["engine"],
            "ddl": canonicalize_ddl(row["ddl"], ch_db, kafka_prefix, kafka_broker),
        }
        for row in ordered
    ]

    mig_jsonl = (
        ch_http_query(
            http_url,
            f"SELECT * FROM `{ch_db}`.`infi_clickhouse_orm_migrations` ORDER BY package_name, module_name FORMAT JSONEachRow",
            user=user,
            password=password,
        )
        .decode("utf-8")
        .strip()
    )
    if not mig_jsonl:
        raise RuntimeError(f"No rows in {ch_db}.infi_clickhouse_orm_migrations")
    applied_pairs = []
    for line in mig_jsonl.splitlines():
        rec = json.loads(line)
        applied_pairs.append([rec["package_name"], rec["module_name"]])

    seed_tables: dict[str, str] = {}
    for row in raw_tables:
        tname = row["name"]
        engine = row.get("engine", "")
        total_rows = int(row.get("total_rows") or 0)
        if (
            tname in {"infi_clickhouse_orm_migrations", "infi_clickhouse_orm_migrations_distributed"}
            or engine in _VIEW_ENGINES
            or engine in _OVERLAY_ENGINES
            or engine in {"Kafka", "Dictionary"}
            or total_rows <= 0
        ):
            continue
        if total_rows > MAX_SEED_TABLE_ROWS:
            raise RuntimeError(
                f"ClickHouse seed table {tname!r} has {total_rows} rows (> MAX_SEED_TABLE_ROWS={MAX_SEED_TABLE_ROWS}); "
                f"refusing to publish incomplete snapshot"
            )
        rows_txt = (
            ch_http_query(
                http_url,
                f"SELECT * FROM `{ch_db}`.`{tname}` FORMAT JSONEachRow",
                user=user,
                password=password,
            )
            .decode("utf-8")
            .strip()
        )
        if rows_txt:
            seed_tables[tname] = rows_txt

    store_root = snapshot_root / "ch-v1"
    with file_lock(store_root / f"{key}.lock"):
        existing = resolve_verified_generation(
            store_root, CH_FORMAT_PREFIX, key, CH_REQUIRED_FILES, expected_runtime_tag=f"ch{ch_major_minor}"
        )
        if existing is not None:
            touch_generation_activity(existing)
            return existing
        files = {
            "ddl.json": json.dumps(
                {
                    "database_ddl": f"CREATE DATABASE IF NOT EXISTS {TOKEN_CH_DB}",
                    "statements": canonical_statements,
                },
                sort_keys=True,
            ).encode("utf-8"),
            "migrations.json": json.dumps(
                {
                    "ch_major_minor": ch_major_minor,
                    "applied": applied_pairs,
                    "applied_hashes": build_ch_applied_hashes(repo_root, applied_pairs),
                    "non_migration_hash": compute_ch_non_migration_hash(repo_root, ch_version),
                    "applied_jsonl": mig_jsonl,
                },
                sort_keys=True,
            ).encode("utf-8"),
            "seed_rows.json.gz": gzip.compress(
                json.dumps(seed_tables, sort_keys=True).encode("utf-8"),
                compresslevel=6,
            ),
        }
        published = publish_generation(store_root, CH_FORMAT_PREFIX, key, f"ch{ch_major_minor}", files)
    for entry in store_root.iterdir():
        if entry.name == key or not entry.is_dir() or not _KEY_RE.fullmatch(entry.name):
            continue
        gen_dir = _parse_pointer(entry)
        if gen_dir is not None and any(
            verify_generation(gen_dir, rp, entry.name, CH_REQUIRED_FILES) is not None
            for rp in _RETIRED_CH_FORMAT_PREFIXES
        ):
            _prune_retired_entry(entry, store_root)
    return published


def restore_ch_snapshot(
    snapshot_root: Path,
    repo_root: Path,
    key: str,
    ch_version: str,
    http_url: str,
    ch_db: str,
    kafka_prefix: str,
    kafka_broker: str,
    user: str,
    password: str,
    exact_only: bool = False,
    max_workers: int | None = None,
) -> str:
    """Restore an exact or compatible subset ClickHouse snapshot; return ``exact`` or ``base``."""
    ch_major_minor = parse_ch_major_minor(ch_version)
    store_root = snapshot_root / "ch-v1"
    gen_dir = resolve_verified_generation(
        store_root, CH_FORMAT_PREFIX, key, CH_REQUIRED_FILES, expected_runtime_tag=f"ch{ch_major_minor}"
    )
    mode = "exact"
    if gen_dir is None:
        if exact_only:
            raise FileNotFoundError(f"No verified exact ClickHouse snapshot for {key}")
        gen_dir = select_ch_base(store_root, repo_root, ch_version)
        if gen_dir is None:
            raise FileNotFoundError(f"No compatible ClickHouse snapshot under {store_root}")
        mode = "base"

    ddl_doc = json.loads((gen_dir / "ddl.json").read_text(encoding="utf-8"))
    mig_doc = json.loads((gen_dir / "migrations.json").read_text(encoding="utf-8"))
    seed_doc = json.loads(gzip.decompress((gen_dir / "seed_rows.json.gz").read_bytes()).decode("utf-8"))

    zk_prefix = f"enactzk_{uuid.uuid4().hex[:12]}"
    instantiated_statements = filter_dangling_materialized_views(
        [
            {
                "name": stmt.get("name", ""),
                "engine": stmt.get("engine", ""),
                "ddl": instantiate_ddl(stmt["ddl"], ch_db, kafka_prefix, kafka_broker, zk_prefix),
            }
            for stmt in ddl_doc["statements"]
        ],
        ch_db,
    )
    with CHHttpSession(http_url, user=user, password=password) as ch:
        ch.query("SYSTEM FLUSH LOGS")
        ch.query(f"DROP DATABASE IF EXISTS `{ch_db}` SYNC")
        ch.query(instantiate_ddl(ddl_doc["database_ddl"], ch_db, kafka_prefix, kafka_broker, zk_prefix))

        if max_workers is None:
            raw_workers = os.environ.get("ENACT_CH_RESTORE_WORKERS", "").strip()
            if raw_workers.isdigit() and int(raw_workers) >= 1:
                workers = int(raw_workers)
            else:
                workers = min(8, max(2, (os.cpu_count() or 4) * 2))
        else:
            workers = max(1, int(max_workers))

        waves = group_ddl_waves(instantiated_statements, ch_db)
        if workers <= 1 or all(len(w) <= 1 for w in waves):
            for wave in waves:
                for stmt in wave:
                    ch.query(stmt["ddl"], database=ch_db)
        else:
            tls = threading.local()
            sessions_lock = threading.Lock()
            opened_sessions: list[CHHttpSession] = []

            def _run_ddl(stmt: dict) -> None:
                sess = getattr(tls, "session", None)
                if sess is None:
                    sess = CHHttpSession(http_url, user=user, password=password)
                    tls.session = sess
                    with sessions_lock:
                        opened_sessions.append(sess)
                sess.query(stmt["ddl"], database=ch_db)

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    for wave in waves:
                        if len(wave) == 1:
                            ch.query(wave[0]["ddl"], database=ch_db)
                        else:
                            futs = [pool.submit(_run_ddl, stmt) for stmt in wave]
                            for fut in futs:
                                fut.result()
            finally:
                for sess in opened_sessions:
                    sess.close()

        applied_jsonl = mig_doc["applied_jsonl"].strip()
        if applied_jsonl:
            ch.query(
                f"INSERT INTO `{ch_db}`.`infi_clickhouse_orm_migrations` FORMAT JSONEachRow",
                database=ch_db,
                body=(applied_jsonl + "\n").encode("utf-8"),
            )
        for table_name, rows_jsonl in sorted(seed_doc.items()):
            if not rows_jsonl.strip():
                continue
            ch.query(
                f"INSERT INTO `{ch_db}`.`{table_name}` FORMAT JSONEachRow",
                database=ch_db,
                body=(rows_jsonl.strip() + "\n").encode("utf-8"),
            )
    return mode


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def _has_added_non_dot_entries(roots: list[Path], before: set[str]) -> bool:
    for root in roots:
        if not root.is_dir():
            continue
        resolved_root = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            rel_dir = Path(dirpath).relative_to(root)
            for fname in filenames:
                if fname.startswith(".") or fname.endswith(".lock"):
                    continue
                rel = (rel_dir / fname).as_posix() if rel_dir != Path(".") else fname
                candidates = {
                    f"{root.as_posix()}/{rel}",
                    f"{resolved_root.as_posix()}/{rel}",
                    rel,
                }
                if before.isdisjoint(candidates):
                    return True
    return False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("routed-apps")
    p.add_argument("--repo", required=True, type=Path)

    p = sub.add_parser("pg-key")
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--template-key", required=True)
    p.add_argument("--pg-major", required=True)

    p = sub.add_parser("pg-verify")
    p.add_argument("--snapshot-root", required=True, type=Path)
    p.add_argument("--key", required=True)
    p.add_argument("--pg-major", required=True)

    p = sub.add_parser("pg-base")
    p.add_argument("--snapshot-root", required=True, type=Path)
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--template-key", required=True)
    p.add_argument("--pg-major", required=True)

    p = sub.add_parser("pg-publish")
    p.add_argument("--snapshot-root", required=True, type=Path)
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--key", required=True)
    p.add_argument("--pg-major", required=True)
    p.add_argument("--template-key", required=True)
    p.add_argument("--dump-file", required=True, type=Path)
    p.add_argument("--applied-file", required=True, type=Path)

    p = sub.add_parser("ch-key")
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--ch-version", required=True)

    for name in ("ch-capture", "ch-restore"):
        p = sub.add_parser(name)
        p.add_argument("--snapshot-root", required=True, type=Path)
        p.add_argument("--repo", required=True, type=Path)
        p.add_argument("--key", required=True)
        p.add_argument("--ch-version", required=True)
        p.add_argument("--http-url", required=True)
        p.add_argument("--ch-db", required=True)
        p.add_argument("--kafka-prefix", required=True)
        p.add_argument("--kafka-broker", required=True)
        p.add_argument("--user", default="default")
        p.add_argument("--password", default="")
        if name == "ch-restore":
            p.add_argument("--exact-only", action="store_true")

    p = sub.add_parser("verify")
    p.add_argument("--only", choices=("both", "pg", "ch"), default="both")
    p.add_argument("--expected-key", default=None)
    p.add_argument("--expected-runtime", default=None)
    p.add_argument("snapshot_root", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "routed-apps":
        print(format_routed_apps_sql(routed_apps(args.repo.resolve())))
        return 0

    if args.cmd == "pg-key":
        print(compute_pg_key(args.repo.resolve(), args.template_key, args.pg_major))
        return 0

    if args.cmd == "pg-verify":
        gen_dir = resolve_verified_generation(
            args.snapshot_root.resolve() / "live-v1",
            PG_FORMAT_PREFIX,
            args.key,
            PG_REQUIRED_FILES,
            expected_runtime_tag=f"pg{args.pg_major}",
        )
        if gen_dir is None:
            return 1
        print(gen_dir)
        return 0

    if args.cmd == "pg-base":
        gen_dir = select_pg_base(
            args.snapshot_root.resolve() / "live-v1",
            args.repo.resolve(),
            args.template_key,
            args.pg_major,
        )
        if gen_dir is None:
            return 1
        print(gen_dir)
        return 0

    if args.cmd == "pg-publish":
        store_root = args.snapshot_root.resolve() / "live-v1"
        applied = [
            line.split("\t", 1)
            for line in args.applied_file.read_text(encoding="utf-8").splitlines()
            if "\t" in line
        ]
        if not applied:
            raise ValueError("Refusing to publish empty django_migrations list")
        # Dedicated lock suffix so callers holding `<key>.lock` / `<key>.migrate.lock` never self-deadlock.
        with file_lock(store_root / f"{args.key}.publish.lock"):
            existing = resolve_verified_generation(
                store_root,
                PG_FORMAT_PREFIX,
                args.key,
                PG_REQUIRED_FILES,
                expected_runtime_tag=f"pg{args.pg_major}",
            )
            if existing is not None:
                touch_generation_activity(existing)
                print(existing)
                return 0
            repo_resolved = args.repo.resolve()
            files = {
                "live-postgres.dump": args.dump_file.read_bytes(),
                "live-migrations.json": json.dumps(
                    {
                        "template_key": args.template_key,
                        "routed_apps": routed_apps(repo_resolved),
                        "applied": applied,
                        "applied_hashes": build_pg_applied_hashes(repo_resolved, applied),
                        "non_migration_hash": compute_pg_non_migration_hash(repo_resolved, args.pg_major),
                    },
                    sort_keys=True,
                ).encode("utf-8"),
            }
            print(publish_generation(store_root, PG_FORMAT_PREFIX, args.key, f"pg{args.pg_major}", files))
        return 0

    if args.cmd == "ch-key":
        print(compute_ch_key(args.repo.resolve(), args.ch_version))
        return 0

    if args.cmd == "ch-capture":
        gen_dir = capture_ch_snapshot(
            args.snapshot_root.resolve(),
            args.repo.resolve(),
            args.key,
            args.ch_version,
            args.http_url,
            args.ch_db,
            args.kafka_prefix,
            args.kafka_broker,
            args.user,
            args.password,
        )
        print(gen_dir)
        return 0

    if args.cmd == "ch-restore":
        try:
            mode = restore_ch_snapshot(
                args.snapshot_root.resolve(),
                args.repo.resolve(),
                args.key,
                args.ch_version,
                args.http_url,
                args.ch_db,
                args.kafka_prefix,
                args.kafka_broker,
                args.user,
                args.password,
                exact_only=args.exact_only,
            )
        except Exception as exc:
            print(f"ch-restore miss/error: {exc}", file=sys.stderr)
            return 1
        print(mode)
        return 0

    if args.cmd == "verify":
        raw_root = args.snapshot_root
        root = raw_root.resolve()
        only = args.only
        want_pg = only in ("both", "pg")
        want_ch = only in ("both", "ch")
        live_ok, live_errs = (
            verify_store(root / "live-v1", PG_FORMAT_PREFIX, PG_REQUIRED_FILES) if want_pg else (False, [])
        )
        ch_ok, ch_errs = (
            verify_store(
                root / "ch-v1",
                CH_FORMAT_PREFIX,
                CH_REQUIRED_FILES,
                retired_prefixes=_RETIRED_CH_FORMAT_PREFIXES,
            )
            if want_ch
            else (False, [])
        )
        errors = live_errs + ch_errs
        for store_label, enabled, sub_dir, fmt_prefix, req_files in (
            ("pg", want_pg, "live-v1", PG_FORMAT_PREFIX, PG_REQUIRED_FILES),
            ("ch", want_ch, "ch-v1", CH_FORMAT_PREFIX, CH_REQUIRED_FILES),
        ):
            if not enabled:
                continue
            receipt = _read_seed_attempt(root, store_label)
            if receipt is not None:
                if receipt.get("status") != "ok":
                    errors.append(
                        f"seed attempt for {store_label} failed (status={receipt.get('status')!r}); "
                        "refusing to publish restored fallback"
                    )
                else:
                    rec_key = receipt.get("key") or ""
                    rec_runtime = receipt.get("runtime_tag") or None
                    if (
                        resolve_verified_generation(
                            root / sub_dir,
                            fmt_prefix,
                            rec_key,
                            req_files,
                            expected_runtime_tag=rec_runtime,
                        )
                        is None
                    ):
                        errors.append(
                            f"seed receipt for {store_label} does not match a verified generation "
                            f"(key={rec_key!r}, runtime={rec_runtime!r})"
                        )
            if args.expected_key and only == store_label:
                if (
                    resolve_verified_generation(
                        root / sub_dir,
                        fmt_prefix,
                        args.expected_key,
                        req_files,
                        expected_runtime_tag=args.expected_runtime,
                    )
                    is None
                ):
                    errors.append(
                        f"requested {store_label} generation missing or unverified "
                        f"(key={args.expected_key!r}, runtime={args.expected_runtime!r})"
                    )
        if only == "pg":
            eligible = (not errors) and live_ok
            delta_roots = [raw_root / "live-v1"]
            restored_name = "cache_live_pg_migrations.restored"
        elif only == "ch":
            eligible = (not errors) and ch_ok
            delta_roots = [raw_root / "ch-v1"]
            restored_name = "cache_live_ch_migrations.restored"
        else:
            eligible = (not errors) and (live_ok or ch_ok)
            delta_roots = [raw_root / "live-v1", raw_root / "ch-v1"]
            restored_name = "cache_live_migrations.restored"
        if eligible and os.environ.get("GITHUB_EVENT_NAME") != "schedule":
            runner_temp = os.environ.get("RUNNER_TEMP")
            if runner_temp:
                restored_file = Path(runner_temp) / "enact-cache-delta" / restored_name
                if restored_file.is_file():
                    before = {line.strip() for line in restored_file.read_text(encoding="utf-8").splitlines() if line.strip()}
                    if before and not _has_added_non_dot_entries(delta_roots, before):
                        eligible = False
        github_output = os.environ.get("GITHUB_OUTPUT")
        if github_output:
            with open(github_output, "a", encoding="utf-8") as out:
                out.write(f"eligible={'true' if eligible else 'false'}\n")
        if errors:
            for err in errors:
                print(f"Live migration snapshot refused: {err}", file=sys.stderr)
            return 1
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())

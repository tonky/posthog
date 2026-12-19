#!/usr/bin/env python3
"""A shard's pytest targets as upstream runs them: one pytest process per product, and per
segment of core.

ci-backend.yml's product jobs run `turbo run backend:test`: each product's own script
(products/<name>/package.json), from the product's directory, one product after another.
Core's targets (posthog/, ee/, ...) run from the repository root in the processes upstream
gives them: the Django job's Core segment ignores posthog/temporal (its Temporal segment),
posthog/dags (ci-dagster.yml) and posthog/test/repo_invariants (their own job), so each of
those is a run of its own. Batched into Core's process, the temporal tests' structlog setup
left command_exec_audit's capture_logs() empty. The Dagster tests (`dagster:test`) are one run
from the root, posthog/dags and every product's dags/ together, with ci-dagster.yml's reruns.
Core's, Temporal's and the products' runs retry a failed test once, as ci-backend.yml's legs.

Prints one line per run, in target order of first appearance: the run's group, a tab, its
directory, a tab, and its pytest arguments shell-quoted (its script's flags, then its
targets relative to that directory). Core's runs are from `.` with `-v`.

    product_pytest.py <target>...
"""

import json
import shlex
import sys
from pathlib import Path

# pytest options whose value is the next word; any other word not starting with `-`
# in a script is one of its test paths, which the shard's targets replace.
TAKES_VALUE = {"-c", "--rootdir", "-m", "-k", "-p", "-o", "--override-ini"}
TAKES_VALUE |= {"--reruns", "--force-reruns", "--reruns-delay"}
DEFAULT_FLAGS = ["-c", "../../pytest.ini", "--rootdir", "../..", "-v", "--tb=short"]


# Flags the overlay adds to a product's script:
# business_knowledge's script clears addopts (`--override-ini='addopts='`), so the root
# pytest.ini's `-p no:tach` is gone and tach's plugin loads. Without --tach it only builds the
# import graph to print a skip hint, running git over the whole repository (diff, ls-files):
# its tests' footprints were whole-tree, incomplete. Its tests run as with every other
# product's, tach off.
OVERLAY_FLAGS = {"business_knowledge": ["-p", "no:tach"]}


def script_flags(product_dir: Path) -> list[str]:
    """The flags of the product's `backend:test` script (its paths dropped)."""
    try:
        script = json.loads((product_dir / "package.json").read_text())["scripts"]["backend:test"]
    except (OSError, ValueError, KeyError, TypeError):
        return list(DEFAULT_FLAGS)
    words = shlex.split(script.split("||", 1)[0])
    if not words or words[0] != "pytest":
        return list(DEFAULT_FLAGS)  # `echo 'No backend tests'`: none to run as its own
    flags: list[str] = []
    value_next = False
    for word in words[1:]:
        if value_next:
            flags.append(word)
            value_next = False
        elif word.startswith("-"):
            flags.append(word)
            value_next = word in TAKES_VALUE
    return flags


# Core's segments run apart from it, as upstream's jobs: (path prefix, group).
CORE_SEGMENTS = [
    ("posthog/temporal/", "temporal"),
    ("posthog/dags/", "dags"),
    ("posthog/test/repo_invariants/", "repo_invariants"),
]

# ci-backend.yml's Django legs (Core, Temporal) and product legs (turbo-tests) retry a failed test
# once: `--force-reruns 1 --reruns-delay 1`, as their checkout's posthog/conftest.py carries the
# retry diagnostics ("posthog.runner_name"). A test passing only on its retry passes there; e.g.
# access_control's query counts, whose first try also loads ContentType's cache.
RETRY_FLAGS = ["--force-reruns", "1", "--reruns-delay", "1"]

# Flags a root run's group adds before its targets: the Django legs' retry, ci-dagster.yml's
# `--reruns 2 --reruns-delay 1`, and the collapsed `products` run's `--tb=short` + retry;
# the repo invariants' job runs its guards once.
GROUP_FLAGS = {
    "core": RETRY_FLAGS,
    "temporal": RETRY_FLAGS,
    "dags": ["--reruns", "2", "--reruns-delay", "1"],
    "products": ["--tb=short", *RETRY_FLAGS],
}

# Products that must stay in their own isolated pytest processes from their product directory
# rather than collapsing into the root `products` invocation:
# - business_knowledge: package.json clears addopts, requiring `-p no:tach`.
# - warehouse_sources (+ warehouse_sources_catalog): custom `-m` / `--reruns` and catalog isolation.
# - signals: requires `SIGNALS_PRELOAD_SNIPPET` and repo-root `PYTHONPATH`.
# (tasks_temporal and batch_exports_temporal are also isolated by path prefix below.)
# Products that must stay in their own isolated pytest processes from their product directory
# (metrics: feature-flag autouse fixture collides with other products' patches;
#  exports: exporter_utils._site_reachable_checked_at has an inverted 1m TTL check that trips
#  if test_exporters.py ran >1m earlier in the same pytest process;
#  marketing_analytics: SimpleTestCase tests hit DatabaseOperationForbidden when sharing a
#  pytest process with other products that mutate Django caches/signals;
#  tasks: caplog assertions break when sharing a pytest process with other products that reconfigure structlog;
#  data_catalog, slack_app: sqlparse/temporal/caplog state isolation from sibling products;
#  cohorts: runs TestMigrations + mock.patch.stopall + importlib.reload;
#  conversations: test_github_events.py @patch.object(Integration.objects, "using") breaks when collapsed with cohorts/knowledge_writer).
ISOLATED_PRODUCTS = frozenset({"business_knowledge", "warehouse_sources", "signals", "metrics", "exports", "marketing_analytics", "tasks", "data_catalog", "slack_app", "cohorts", "conversations"})


# Full-catalog `warehouse_sources` tests call `SourceRegistry.get_all_sources()`,
# `load_all_sources()`, `_load_all`, `SourceRegistry.is_registered()`, or trigger
# `sources/google_ads/tests/conftest.py`'s `SourceRegistry._ensure_loaded()` /
# `google_ads_sdk_leak_check`. Running any of them in the same pytest process as
# the ~1,750+ individual vendor tests imports every vendor source module into the
# shared session footprint (~8.8x file bloat, ~2.3x peak RAM). Isolating them into
# `warehouse_sources_catalog` keeps vendor footprints scoped to their own provider
# while preserving full catalog footprints on the catalog invariant, credential,
# API, and workflow e2e tests.
WAREHOUSE_SOURCES_CATALOG_PREFIXES = (
    "products/warehouse_sources/backend/temporal/data_imports/sources/tests/",
    "products/warehouse_sources/backend/temporal/data_imports/tests/e2e/",
    "products/warehouse_sources/sources/google_ads/tests/",
)
WAREHOUSE_SOURCES_CATALOG_FILES = frozenset(
    {
        "products/warehouse_sources/backend/migration/catalog/tests/test_catalog.py",
        "products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_credential_auth_type.py",
        "products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_credential_kind.py",
        "products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_resumable.py",
        "products/warehouse_sources/backend/temporal/data_imports/workflow_activities/tests/test_import_data_sync.py",
        "products/warehouse_sources/backend/tests/api/test_external_data_source.py",
        "products/warehouse_sources/backend/tests/api/test_public_source_configs.py",
        "products/warehouse_sources/backend/tests/api/test_external_data_source_end_to_end.py",
    }
)


def missing_warehouse_sources_catalog_paths(repo_root: Path) -> list[str]:
    """Return any catalog prefix (dir) or file entry that does not exist under `repo_root`."""
    missing: list[str] = []
    for prefix in WAREHOUSE_SOURCES_CATALOG_PREFIXES:
        if not (repo_root / prefix.rstrip("/")).is_dir():
            missing.append(prefix)
    for rel_file in sorted(WAREHOUSE_SOURCES_CATALOG_FILES):
        if not (repo_root / rel_file).is_file():
            missing.append(rel_file)
    return missing


def _is_warehouse_sources_catalog(target: str) -> bool:
    file_path = target.split("::", 1)[0]
    return file_path in WAREHOUSE_SOURCES_CATALOG_FILES or file_path.startswith(WAREHOUSE_SOURCES_CATALOG_PREFIXES)


def group_of(target: str) -> tuple[str, str]:
    """The target's (group, directory)."""
    parts = target.split("/")
    if parts[0] == "products" and len(parts) > 3 and parts[2] == "dags":
        return "dags", "."  # ci-dagster.yml: `pytest posthog/dags products/*/dags` from the root
    if parts[0] == "products" and len(parts) > 2:
        # tasks' and batch_exports' temporal tests configure structlog with non-stdlib WrapperLogger/PrintLogger,
        # which breaks stdlib logger methods (`.setLevel()`, `.isEnabledFor()`) when LPT runs them before API/management tests.
        if target.startswith("products/tasks/backend/temporal/"):
            return "tasks_temporal", "products/tasks"
        if target.startswith("products/batch_exports/backend/tests/temporal/"):
            return "batch_exports_temporal", "products/batch_exports"
        if parts[1] == "warehouse_sources" and _is_warehouse_sources_catalog(target):
            return "warehouse_sources_catalog", "products/warehouse_sources"
        if parts[1] in ISOLATED_PRODUCTS:
            return parts[1], "/".join(parts[:2])
        return "products", "."
    for prefix, group in CORE_SEGMENTS:
        if target.startswith(prefix):
            return group, "."
    if target.split("::", 1)[0] == "posthog/api/test/test_event_definition_python.py":
        return "core_subprocess", "."
    return "core", "."


def _operand_sort_key(target: str) -> tuple[tuple[str, ...], str, str]:
    """Order targets in pre-order directory-tree order so pytest 9.1.1 never revisits
    a descendant directory collector after an explicit file in an ancestor directory
    (which creates a second Dir node and breaks FixtureManager.getfixturedefs)."""
    file_path, _, selector = target.partition("::")
    parent, _, name = file_path.rpartition("/")
    dir_parts = tuple(parent.split("/")) if parent else ()
    return (dir_parts, name, selector)


# Keep each pytest invocation safely below macOS's 1 MiB ARG_MAX even if a huge
# node-ID argfile (>10k targets) collapses into a single root group.
MAX_RUN_ARG_BYTES = 512 * 1024


def _chunk_targets(targets: list[str], max_bytes: int = MAX_RUN_ARG_BYTES) -> list[list[str]]:
    if not targets:
        return []
    chunks: list[list[str]] = []
    current: list[str] = []
    current_bytes = 0
    for target in targets:
        t_bytes = len(target.encode("utf-8")) + 1
        if current and current_bytes + t_bytes > max_bytes:
            chunks.append(current)
            current = [target]
            current_bytes = t_bytes
        else:
            current.append(target)
            current_bytes += t_bytes
    if current:
        chunks.append(current)
    return chunks


def _pytest_module_identity(file_path: str) -> tuple[str, str, str]:
    """Compute `(full_module_name, top_level_name, top_level_origin)` under pytest's `prepend` import mode.

    In `prepend` mode, pytest walks up parent directories containing `__init__.py` to form the
    dotted module name and prepends the directory above the topmost package to `sys.path`.
    Two distinct files cannot share a pytest process if they resolve to the same full module name
    (`import file mismatch`) or if they claim the same top-level `sys.modules` entry from
    different filesystem origins (e.g. two products each defining `tests/api/__init__.py`, where
    the first `api` package shadows the second and causes `ModuleNotFoundError: No module named 'api.test_*'`).
    """
    p = Path(file_path)
    parts = [p.stem]
    cur = p.parent
    while str(cur) not in ("", ".") and (cur / "__init__.py").is_file():
        parts.append(cur.name)
        cur = cur.parent
    full_name = ".".join(reversed(parts))
    top_name = parts[-1]
    top_origin = str(cur / top_name) if len(parts) > 1 else str(p)
    return full_name, top_name, top_origin


def _partition_collision_free(ordered: list[str]) -> list[list[str]]:
    """Greedy bin-pack targets so no two distinct files collide on module name or top-level package origin.

    Prevents pytest `import file mismatch` (same full module name across products) and
    `ModuleNotFoundError` (two products defining distinct `<pkg>/__init__.py` trees that claim the
    same top-level package name in `sys.modules` under pytest's default `prepend` import mode).
    """
    if not ordered:
        return []
    by_file: dict[str, list[str]] = {}
    file_order: list[str] = []
    for target in ordered:
        file_path = target.split("::", 1)[0]
        if file_path not in by_file:
            by_file[file_path] = []
            file_order.append(file_path)
        by_file[file_path].append(target)

    batches: list[list[str]] = []
    batch_mods: list[set[str]] = []
    batch_top_origins: list[dict[str, str]] = []
    for file_path in file_order:
        mod_name, top_name, top_origin = _pytest_module_identity(file_path)
        placed = False
        for batch, mods, top_origins in zip(batches, batch_mods, batch_top_origins):
            existing_origin = top_origins.get(top_name)
            if mod_name not in mods and (existing_origin is None or existing_origin == top_origin):
                batch.extend(by_file[file_path])
                mods.add(mod_name)
                top_origins[top_name] = top_origin
                placed = True
                break
        if not placed:
            batches.append(list(by_file[file_path]))
            batch_mods.append({mod_name})
            batch_top_origins.append({top_name: top_origin})
    return batches


def runs(targets: list[str]) -> list[tuple[str, str, list[str]]]:
    groups: dict[tuple[str, str], list[str]] = {}
    for target in targets:
        groups.setdefault(group_of(target), []).append(target)
    out = []
    for (group, directory), members in groups.items():
        ordered = sorted(members, key=_operand_sort_key)
        if directory == ".":
            prefix = ["-v", *GROUP_FLAGS.get(group, [])]
            batches = _partition_collision_free(ordered) if group == "products" else [ordered]
            for batch in batches:
                for chunk in _chunk_targets(batch):
                    out.append((group, directory, [*prefix, *chunk]))
        else:
            relative = [t[len(directory) + 1 :] for t in ordered]
            flags = [*script_flags(Path(directory)), *OVERLAY_FLAGS.get(group, []), *RETRY_FLAGS]
            for chunk in _chunk_targets(relative):
                out.append((group, directory, [*flags, *chunk]))
    return out


def main() -> None:
    raw = sys.argv[1:]
    targets = [line.strip() for line in sys.stdin if line.strip()] if raw == ["-"] else raw
    for group, directory, args in runs(targets):
        print(f"{group}\t{directory}\t{shlex.join(args)}")


if __name__ == "__main__":
    main()

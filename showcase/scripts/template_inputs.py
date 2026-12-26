#!/usr/bin/env python3
"""Compute Postgres template keys, migration manifests, and base dumps via `enact helper pg-template`.

Single source of truth for schema, migration-helper, model, and seed inputs shared by
`test_databases.sh` and `template_lock.sh`.
"""

from __future__ import annotations

import glob
import os
import shutil
import sys
from pathlib import Path

SCHEMA_FILES: tuple[str, ...] = (
    "products/db_routing.yaml",
    "posthog/product_db_config.py",
    "posthog/product_db_router.py",
    "posthog/management/commands/migrate.py",
    "posthog/management/commands/ensure_migration_defaults.py",
    "posthog/management/migration_autodetector.py",
    "posthog/management/migration_profiling/profiler.py",
    "posthog/models/oauth.py",
    "posthog/models/data_color_theme.py",
    "posthog/models/utils.py",
    "products/demo/backend/facade/dashboard_templates.py",
    "products/dashboards/backend/facade/api.py",
    "products/dashboards/backend/facade/contracts.py",
    "products/dashboards/backend/facade/enums.py",
    "products/dashboards/backend/models/dashboard_templates.py",
    "products/growth/backend/models.py",
    "showcase/scripts/test_databases.sh",
    "showcase/scripts/template_inputs.py",
)

# Directories/globs whose files are read by `migrate` or `ensure_migration_defaults`
# (seeds, admin console staff groups, migration utilities).
SCHEMA_GLOBS: tuple[str, ...] = (
    "products/demo/backend/logic/dashboard_template_seeds/**",
    "products/dashboards/backend/logic/template*.py",
    "posthog/admin/console/**",
    "products/*/backend/console.py",
    "common/migration_utils/**",
    "posthog/management/migration_profiling/**",
    "posthog/migration_helpers/**",
)

MIGRATIONS_PREFIXES: tuple[str, ...] = (
    "rust/persons_migrations/",
)


def list_schema_files(repo_root: Path | None = None) -> list[str]:
    """Return the deduplicated, deterministic list of schema and seed files for template keys."""
    root = repo_root or Path.cwd()
    seen: set[str] = set()
    files: list[str] = []
    for rel in SCHEMA_FILES:
        if rel not in seen:
            seen.add(rel)
            files.append(rel)
    for pattern in SCHEMA_GLOBS:
        for match in sorted(glob.glob(str(root / pattern), recursive=True)):
            p = Path(match)
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                if "/__pycache__/" in f"/{rel}/" or rel.endswith(".pyc"):
                    continue
                if rel not in seen:
                    seen.add(rel)
                    files.append(rel)
    return files


def build_schema_args(repo_root: Path | None = None) -> list[str]:
    args: list[str] = []
    for rel in list_schema_files(repo_root):
        args.extend(["--schema-file", rel])
    for prefix in MIGRATIONS_PREFIXES:
        args.extend(["--migrations-prefix", prefix])
    return args


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("key", "migrations", "base"):
        sys.exit(f"unknown command {sys.argv[1:]!r}")
    os.environ.setdefault("ENACT_ENVIRONMENT_FILE", ".enact/env/py/enve.cue")
    enact = os.environ.get("ENACT_EXE") or os.environ.get("ENACT_BIN") or shutil.which("enact") or "enact"
    os.execv(enact, [enact, "helper", "pg-template", sys.argv[1], *build_schema_args(), *sys.argv[2:]])


if __name__ == "__main__":
    sys.exit(main())

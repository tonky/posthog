"""Check live-pg snapshot coverage against Django's app labels without starting services."""

import ast
import re
import runpy
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]


class LivePgMigrationTests(unittest.TestCase):
    def test_applied_migration_labels_match_django(self) -> None:
        # Derive the expected keys independently, without importing Django or running app code.
        for app in ("posthog", "ee", "posthog/session", "products/session_replay/backend"):
            self.assertTrue((_ROOT / app / "apps.py").is_file(), f"Missing app source for {app}")
            self.assertTrue(any((_ROOT / app / "migrations").glob("[0-9]*.py")), f"Missing migrations for {app}")
        helper = runpy.run_path(str(_ROOT / ".enact/e2e/live_migrate_cache.py"))
        _, actual = helper["repo_pg_migration_paths"](_ROOT)
        cue = (_ROOT / ".enact/ci.cue").read_text()
        block = cue.split("_pgMigrationKeyGlobs: [", 1)[1].split("]", 1)[0]
        keyed: set[Path] = set()
        for pattern in re.findall(r'"([^"]+)"', block):
            if pattern.startswith("!"):
                excluded = pattern[1:] + "/*" if pattern.endswith("/**") else pattern[1:]
                keyed.difference_update(_ROOT.glob(excluded))
            elif pattern.endswith(".py"):
                keyed.update(_ROOT.glob(pattern))
        for root in ("posthog", "products", "ee"):
            for directory in (_ROOT / root).rglob("migrations"):
                if directory.parent.name in {"clickhouse", "async_migrations"}:
                    continue
                files = list(directory.glob("[0-9]*.py"))
                if not files:  # e.g. posthog/rbac/migrations contains helper scripts
                    continue
                with self.subTest(directory=directory.relative_to(_ROOT)):
                    config = directory.parent / "apps.py"
                    classes = [
                        node for node in ast.parse(config.read_text(), filename=str(config)).body
                        if isinstance(node, ast.ClassDef)
                        and any(ast.unparse(base).split(".")[-1] == "AppConfig" for base in node.bases)
                    ]
                    self.assertEqual(len(classes), 1, config)
                    attrs = {
                        stmt.targets[0].id: ast.literal_eval(stmt.value)
                        for stmt in classes[0].body
                        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id in {"name", "label"}
                    }
                    label = attrs.get("label", attrs["name"].split(".")[-1])
                    for path in files:
                        self.assertEqual(actual.get((label, path.stem)), path, label)
                        self.assertTrue(path in keyed, f"live-pg cache key omits {path}")

"""Verify single-source-of-truth coverage across `template_inputs.py`, `test_databases.sh`,
`template_lock.sh`, and `_testDbKey` in `.enact/comp_nodejs_base.cue`.
"""

from __future__ import annotations

import re
import ast
import sys
from pathlib import Path

import unittest

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = OVERLAY_ROOT / "showcase" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import template_inputs  # noqa: E402


def _cue_lists(root: Path, *starts: str) -> list[str]:
    cue_text = (root / ".enact" / "comp_nodejs_base.cue").read_text(encoding="utf-8")
    globs: list[str] = []
    for start in starts:
        m = re.search(start + r"(.*?)^\t*\]", cue_text, re.DOTALL | re.MULTILINE)
        if not m:
            raise AssertionError(f"Could not locate {start} in .enact/comp_nodejs_base.cue")
        globs += re.findall(r'"([^"]+)"', m.group(1))
    return globs


def _parse_node_template_globs(root: Path) -> list[str]:
    """The changes that run the Node suites whole (`_nodeTemplatePaths`)."""
    return _cue_lists(
        root,
        r"^_clickhouseSchemaPaths: \[",
        r"^_nodeTemplatePaths: list\.Concat\(\[_clickhouseSchemaPaths, \[",
    )


def _parse_test_db_key_globs(root: Path) -> list[str]:
    """The template's key: `_nodeTemplatePaths` and its own list."""
    return _parse_node_template_globs(root) + _cue_lists(
        root, r"let _testDbKey = list\.Concat\(\[_nodeTemplatePaths, \["
    )


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    out = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        if pattern[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


CLICKHOUSE_SCHEMA = "posthog/clickhouse/schema.py"
# Package files that only gather settings; the ones the table definitions read are in the key.
NOT_TABLE_DEFINITIONS = frozenset({"posthog/__init__.py", "posthog/settings/__init__.py"})


def _repo_imports(root: Path, path: Path) -> set[Path]:
    """The files in the repository that `path` imports, wherever in the file it does so."""
    package = path.relative_to(root).parent.parts
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parent = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join((*parent, *((node.module,) if node.module else ())))
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    files: set[Path] = set()
    for name in names:
        base = root.joinpath(*name.split("."))
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                files.add(candidate)
                break
    return files


class TestDbKeyCoverageTest(unittest.TestCase):
    def test_every_node_suite_on_the_template_runs_whole_when_it_changes(self) -> None:
        for cue in sorted((OVERLAY_ROOT / ".enact").glob("comp_nodejs_*.cue")):
            text = cue.read_text(encoding="utf-8")
            suites = len(re.findall(r'needs: *\[[^\]]*"test_db:template"', text))
            whole = text.count("full_component_paths: _nodeTemplatePaths")
            self.assertEqual(whole, suites, f"{cue.name}: suites on the template vs. suites it runs whole")

    @unittest.skipUnless((OVERLAY_ROOT / CLICKHOUSE_SCHEMA).is_file(), "needs a PostHog checkout")
    def test_clickhouse_table_definitions_run_the_node_suites(self) -> None:
        # Not against the whole key: a file only the producer lists rebuilds the template but runs
        # no Node suite.
        matchers = [_glob_to_regex(g) for g in _parse_node_template_globs(OVERLAY_ROOT)]
        # Two steps: the definitions, and what they or a product's facade import in turn.
        direct = _repo_imports(OVERLAY_ROOT, OVERLAY_ROOT / CLICKHOUSE_SCHEMA)
        self.assertIn(OVERLAY_ROOT / "posthog/models/event/sql.py", direct)
        files = direct.union(*(_repo_imports(OVERLAY_ROOT, path) for path in direct))
        # A definition that looks beside itself reads data files there (historical.csv).
        for path in [p for p in direct if "__file__" in p.read_text(encoding="utf-8")]:
            files.update(p for suffix in ("json", "csv") for p in path.parent.rglob(f"*.{suffix}"))
        inputs = {path.relative_to(OVERLAY_ROOT).as_posix() for path in files} - NOT_TABLE_DEFINITIONS
        missing = sorted(f for f in inputs if not any(rx.match(f) for rx in matchers))
        self.assertEqual(missing, [], f"ClickHouse table definitions missing from _nodeTemplatePaths: {missing}")

    def test_pg_template_and_template_lock_delegate_to_template_inputs(self) -> None:
        db_text = (SCRIPTS_DIR / "test_databases.sh").read_text(encoding="utf-8")
        m = re.search(r"pg_template\(\)\s*\{(.*?)\n\}", db_text, re.DOTALL)
        self.assertIsNotNone(m, "Could not locate pg_template() in test_databases.sh")
        assert m is not None
        self.assertIn("showcase/scripts/template_inputs.py", m.group(1))

        # cold_build must count `.migrations` entries from v2 JSON (not grep quoted lines).
        self.assertNotIn("rg -c '^ *\"'", db_text)
        self.assertIn('d["migrations"]', db_text)

        lock_text = (SCRIPTS_DIR / "template_lock.sh").read_text(encoding="utf-8")
        self.assertIn("template_inputs.list_schema_files", lock_text)

    def test_every_template_input_is_covered_by_test_db_key(self) -> None:
        globs = _parse_test_db_key_globs(OVERLAY_ROOT)
        matchers = [_glob_to_regex(g) for g in globs]
        schema_files = list(template_inputs.SCHEMA_FILES)
        for required in (
            "products/dashboards/backend/facade/api.py",
            "products/dashboards/backend/facade/contracts.py",
            "products/dashboards/backend/facade/enums.py",
            "posthog/models/oauth.py",
            "posthog/models/data_color_theme.py",
            "posthog/models/utils.py",
            "products/dashboards/backend/models/dashboard_templates.py",
            "products/growth/backend/models.py",
        ):
            self.assertIn(required, schema_files)
        missing = [f for f in schema_files if not any(rx.match(f) for rx in matchers)]
        self.assertEqual(missing, [], f"SCHEMA_FILES missing from _testDbKey: {missing}")

        # Verify every SCHEMA_GLOBS pattern is also represented in _testDbKey.
        missing_globs = [g for g in template_inputs.SCHEMA_GLOBS if g not in globs]
        self.assertEqual(missing_globs, [], f"SCHEMA_GLOBS missing from _testDbKey: {missing_globs}")


if __name__ == "__main__":
    unittest.main()

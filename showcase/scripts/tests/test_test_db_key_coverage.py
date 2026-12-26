"""Verify single-source-of-truth coverage across `template_inputs.py`, `test_databases.sh`,
`template_lock.sh`, and `_testDbKey` in `.enact/comp_nodejs_base.cue`.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = OVERLAY_ROOT / "showcase" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import template_inputs  # noqa: E402


def _parse_test_db_key_globs(root: Path) -> list[str]:
    cue_text = (root / ".enact" / "comp_nodejs_base.cue").read_text(encoding="utf-8")
    m = re.search(r"let _testDbKey = \[(.*?)\]", cue_text, re.DOTALL)
    if not m:
        raise AssertionError("Could not locate `let _testDbKey = [...]` in .enact/comp_nodejs_base.cue")
    return re.findall(r'"([^"]+)"', m.group(1))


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


class TestDbKeyCoverageTest(unittest.TestCase):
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

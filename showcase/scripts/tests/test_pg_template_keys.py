"""Unit and parity tests for shared PG migration CUE globs and keyless prior-pack restore."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
CI_CUE = OVERLAY_ROOT / ".enact" / "ci.cue"
BUILD_TEMPLATE_SH = OVERLAY_ROOT / "showcase" / "scripts" / "build_test_db_template.sh"

# Exact rules from `crates/enact-cli/src/commands/helper_pg.rs` (`migration_re`, `not_postgres_re`,
# and `migrations_prefixes = ["rust/persons_migrations/"]`).
HELPER_PG_MIGRATION_RE = re.compile(r"(^|/)migrations/[^/]+\.py$")
HELPER_PG_NOT_POSTGRES_RE = re.compile(r"(^|/)(clickhouse|async_migrations)/migrations/")
HELPER_PG_PREFIXES = ("rust/persons_migrations/",)


def _helper_pg_matches(rel_path: str) -> bool:
    if any(rel_path.startswith(p) for p in HELPER_PG_PREFIXES):
        return True
    return bool(HELPER_PG_MIGRATION_RE.search(rel_path)) and not bool(
        HELPER_PG_NOT_POSTGRES_RE.search(rel_path)
    )


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    out = ["^"]
    i = 0
    while i < len(pattern):
        if pattern[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _extract_pg_migration_globs(ci_cue_text: str) -> list[str]:
    m = re.search(r"_pgMigrationKeyGlobs:\s*\[(.*?)\]", ci_cue_text, re.S)
    assert m is not None, "_pgMigrationKeyGlobs not found in .enact/ci.cue"
    return re.findall(r'"([^"]+)"', m.group(1))


def _cue_globs_match(globs: list[str], rel_path: str) -> bool:
    matched = False
    for pat in globs:
        neg = pat.startswith("!")
        raw = pat[1:] if neg else pat
        if _glob_to_regex(raw).match(rel_path):
            matched = not neg
    return matched


class PgMigrationKeyGlobsParityTests(unittest.TestCase):
    def test_both_caches_share_pg_migration_key_globs(self) -> None:
        text = CI_CUE.read_text(encoding="utf-8")
        globs = _extract_pg_migration_globs(text)
        self.assertIn("!posthog/clickhouse/migrations/**", globs)
        self.assertIn("!posthog/async_migrations/migrations/**", globs)
        self.assertIn("!ee/clickhouse/migrations/**", globs)
        self.assertIn("!products/*/clickhouse/**", globs)
        self.assertIn("rust/persons_migrations/**", globs)
        # Verify both live-pg-migrations and backend-templates reference _pgMigrationKeyGlobs.
        for cache_name in ('"live-pg-migrations":', '"backend-templates":'):
            idx = text.index(cache_name)
            block = text[idx : idx + 1200]
            self.assertIn("_pgMigrationKeyGlobs", block, f"{cache_name} must reference _pgMigrationKeyGlobs")

    def test_cue_globs_agree_with_helper_pg_template(self) -> None:
        globs = _extract_pg_migration_globs(CI_CUE.read_text(encoding="utf-8"))
        cases = [
            # New product Django app migration -> INCLUDED
            ("products/new_widget/backend/migrations/0001_initial.py", True),
            ("posthog/migrations/0999_add_index.py", True),
            ("ee/migrations/0042_billing.py", True),
            # Persons sqlx migration -> INCLUDED
            ("rust/persons_migrations/20261215000000_add_col.sql", True),
            # ClickHouse-only edits -> EXCLUDED
            ("posthog/clickhouse/migrations/0150_events_v2.py", False),
            ("ee/clickhouse/migrations/0025_billing_ch.py", False),
            ("products/analytics/clickhouse/migrations/0001_ch_table.py", False),
            # Async migration -> EXCLUDED
            ("posthog/async_migrations/migrations/0012_backfill.py", False),
            # Bytecode written during Seed Cache must NEVER match (prevents Probe vs Save digest drift)
            ("posthog/migrations/__pycache__/0999_add_index.cpython-314.pyc", False),
            # Non-migration python file -> EXCLUDED
            ("posthog/models/team/team.py", False),
        ]
        for rel_path, expected in cases:
            self.assertEqual(
                _cue_globs_match(globs, rel_path),
                expected,
                f"CUE glob mismatch for {rel_path}",
            )
            self.assertEqual(
                _helper_pg_matches(rel_path),
                expected,
                f"helper_pg rule mismatch for {rel_path}",
            )


class BuildTestDbTemplatePriorPackTests(unittest.TestCase):
    def _run_harness(
        self,
        *,
        prior_migrations: dict[str, str],
        current_migrations: dict[str, str],
        prior_key: str = "a" * 64,
        current_key: str = "b" * 64,
    ) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
        tmp = Path(tempfile.mkdtemp(prefix="test-pg-prior-"))
        repo = tmp / "repo"
        snap_root = tmp / "snapshots"
        bin_dir = tmp / "bin"
        (repo / "showcase" / "scripts").mkdir(parents=True)
        bin_dir.mkdir()

        # Copy real build_test_db_template.sh into fake repo.
        dst_script = repo / "showcase" / "scripts" / "build_test_db_template.sh"
        dst_script.write_text(BUILD_TEMPLATE_SH.read_text(encoding="utf-8"), encoding="utf-8")
        dst_script.chmod(0o755)

        marker = tmp / "topup-marker.txt"

        # Minimal stub scripts sourced by build_test_db_template.sh.
        (repo / "showcase" / "scripts" / "snapshot_root.sh").write_text(
            f'SNAPSHOT_ROOT="{snap_root}"\nexport ENACT_TEMPLATE_SNAPSHOT_DIR="{snap_root}"\n',
            encoding="utf-8",
        )
        (repo / "showcase" / "scripts" / "test_databases.sh").write_text(
            f"""#!/usr/bin/env bash
TEMPLATE_KEY="{current_key}"
SNAPSHOT_DIR="$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY"
configure_template_cache() {{
    TEMPLATE_KEY="{current_key}"
    SNAPSHOT_DIR="$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY"
}}
pg_template() {{
    local sub="$1"; shift
    "${{ENACT_EXE}}" helper pg-template "$sub" "$@"
}}
with_templates() {{
    if [ -f "$SNAPSHOT_DIR/current-v3" ]; then
        echo "EXACT_HIT:$SNAPSHOT_DIR/$(cat "$SNAPSHOT_DIR/current-v3")" > "{marker}"
        return 0
    fi
    if base="$(pg_template base "$SNAPSHOT_ROOT/v3" 2>/dev/null)" && [ -d "$base" ]; then
        echo "TOPUP:$base" > "{marker}"
    else
        echo "COLD" > "{marker}"
    fi
    mkdir -p "$SNAPSHOT_DIR/v3.new12345"
    printf 'v3.new12345\\n' > "$SNAPSHOT_DIR/current-v3"
    printf 'ok' > "$SNAPSHOT_DIR/v3.new12345/manifest"
}}
dump_snapshots() {{ :; }}
""",
            encoding="utf-8",
        )
        (repo / "showcase" / "scripts" / "template_lock.sh").write_text(
            'template_seed_inputs_json() { printf \'{"version":2}\\n\'; }\n',
            encoding="utf-8",
        )

        # Fake `enact` binary implementing `ci cache-pack restore` and `helper pg-template base`
        # with exact subset/digest ancestry semantics from `helper_pg.rs:newest_base`.
        fake_enact = bin_dir / "enact"
        fake_enact.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

PRIOR_KEY = {prior_key!r}
PRIOR_MIGS = {json.dumps(prior_migrations)}
CURRENT_MIGS = {json.dumps(current_migrations)}

args = sys.argv[1:]
if args[:3] == ["ci", "cache-pack", "restore"]:
    target = Path(args[args.index("--link-target") + 1])
    gen_dir = target / PRIOR_KEY / "v3.old12345"
    gen_dir.mkdir(parents=True, exist_ok=True)
    (target / PRIOR_KEY / "current-v3").write_text("v3.old12345\\n")
    (gen_dir / "migrations.json").write_text(json.dumps(PRIOR_MIGS))
    sys.exit(0)
if args[:3] == ["helper", "pg-template", "base"]:
    root = Path(args[3])
    if not root.is_dir():
        sys.exit(1)
    for key_dir in sorted(root.iterdir()):
        ptr = key_dir / "current-v3"
        if not ptr.is_file():
            continue
        gen = ptr.read_text().strip()
        mig_file = key_dir / gen / "migrations.json"
        if not mig_file.is_file():
            continue
        applied = json.loads(mig_file.read_text())
        if all(CURRENT_MIGS.get(k) == v for k, v in applied.items()):
            print(str(key_dir / gen))
            sys.exit(0)
    sys.exit(1)
sys.exit(1)
""",
            encoding="utf-8",
        )
        fake_enact.chmod(fake_enact.stat().st_mode | stat.S_IXUSR)

        env = os.environ.copy()
        env.update(
            {
                "GITHUB_ACTIONS": "true",
                "ENACT_HOST_CACHE": "",
                "ENACT_CACHE_PUBLIC_URL": "https://example.invalid",
                "ENACT_DEFAULT_BRANCH": "enact",
                "ENACT_WARM_WORKFLOW": "posthog-platform - Warm Hosted Caches",
                "ENACT_EXE": str(fake_enact),
                "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            }
        )
        res = subprocess.run(
            ["bash", str(dst_script)],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return res, snap_root, marker

    def test_one_migration_top_up_uses_prior_ancestor_and_prunes_old_key(self) -> None:
        res, snap_root, marker = self._run_harness(
            prior_migrations={"posthog/migrations/0001_init.py": "sha1"},
            current_migrations={
                "posthog/migrations/0001_init.py": "sha1",
                "posthog/migrations/0002_new.py": "sha2",
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertTrue(marker.read_text().startswith("TOPUP:"), marker.read_text())
        # Non-accumulating: only the new TEMPLATE_KEY remains under snapshots/v3/.
        keys = sorted(p.name for p in (snap_root / "v3").iterdir())
        self.assertEqual(keys, ["b" * 64])

    def test_modified_or_deleted_older_migration_rejects_base_and_rebuilds_cold(self) -> None:
        # Modified digest on 0001
        res_mod, snap_mod, marker_mod = self._run_harness(
            prior_migrations={"posthog/migrations/0001_init.py": "sha1_old"},
            current_migrations={"posthog/migrations/0001_init.py": "sha1_edited"},
        )
        self.assertEqual(res_mod.returncode, 0, res_mod.stderr + res_mod.stdout)
        self.assertEqual(marker_mod.read_text().strip(), "COLD")
        self.assertEqual([p.name for p in (snap_mod / "v3").iterdir()], ["b" * 64])

        # Deleted migration 0002
        res_del, snap_del, marker_del = self._run_harness(
            prior_migrations={
                "posthog/migrations/0001_init.py": "sha1",
                "posthog/migrations/0002_squashed.py": "sha2",
            },
            current_migrations={"posthog/migrations/0001_init.py": "sha1"},
        )
        self.assertEqual(res_del.returncode, 0, res_del.stderr + res_del.stdout)
        self.assertEqual(marker_del.read_text().strip(), "COLD")
        self.assertEqual([p.name for p in (snap_del / "v3").iterdir()], ["b" * 64])

    def test_exact_key_prior_restore_promotes_directly_and_keeps_snapshot(self) -> None:
        same_key = "c" * 64
        res, snap_root, marker = self._run_harness(
            prior_migrations={"posthog/migrations/0001_init.py": "sha1"},
            current_migrations={"posthog/migrations/0001_init.py": "sha1"},
            prior_key=same_key,
            current_key=same_key,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertTrue(marker.read_text().startswith("EXACT_HIT:"), marker.read_text())
        self.assertIn("promoted exact-key prior R2 backend-templates snapshot", res.stderr)
        # Must NOT prune the exact-key snapshot after build!
        self.assertEqual([p.name for p in (snap_root / "v3").iterdir()], [same_key])
        self.assertEqual((snap_root / "v3" / same_key / "current-v3").read_text().strip(), "v3.old12345")


if __name__ == "__main__":
    unittest.main()

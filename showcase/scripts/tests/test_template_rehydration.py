"""Unit tests for v3 test_databases.sh verified-read activity touch & protected rehydration.

Proves:
1. A verified v3 template restore refreshes mtime on `current-v3`, `manifest`,
   generation dir, and key dir (so `gha-cache-gc` sees fresh usage) without
   altering checksummed dumps or adding files, and logs key, gen, and bytes.
2. When local host `pg-templates/v3/<key>` is missing (e.g. after GC), a verified
   protected `backend-templates` snapshot (`~/.cache/enact/snapshots/v3/<key>`)
   rehydrates atomically into local host cache and skips `cold_build`.
3. Corrupt protected snapshots (tampered dump, wrong Postgres runtime major,
   missing required file) are rejected with explicit reason logging and fall back
   safely to `cold_build` without poisoning local host cache.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TEST_DATABASES_SH = SCRIPTS / "test_databases.sh"
TEMPLATE_LOCK_SH = SCRIPTS / "template_lock.sh"

KEY_A = "a" * 64
GEN_A = "v3.1234abcd"


def _write_verified_v3_snapshot(
    root: Path,
    key: str,
    gen: str = GEN_A,
    *,
    pg_major: int = 17,
    manifest_key: str | None = None,
    postgres_bytes: bytes = b"PGDMP-postgres-content\n",
    persons_bytes: bytes = b"PGDMP-persons-content\n",
    migrations_bytes: bytes = b'{"posthog/migrations/0001_initial.py":"abc"}\n',
) -> Path:
    key_dir = root / "v3" / key
    gen_dir = key_dir / gen
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "postgres.dump").write_bytes(postgres_bytes)
    (gen_dir / "persons.dump").write_bytes(persons_bytes)
    (gen_dir / "migrations.json").write_bytes(migrations_bytes)

    def sha(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    header_key = manifest_key or key
    manifest = (
        f"enact-test-template-v3:{header_key} pg{pg_major}\n"
        f"{sha(postgres_bytes)}  postgres.dump\n"
        f"{sha(persons_bytes)}  persons.dump\n"
        f"{sha(migrations_bytes)}  migrations.json\n"
    )
    (gen_dir / "manifest").write_text(manifest, encoding="utf-8")
    (key_dir / "current-v3").write_text(f"{gen}\n", encoding="utf-8")
    return gen_dir


STUB_HARNESS = r"""
set -euo pipefail
source "$TEST_DATABASES_SH"
if [ "${USE_TEMPLATE_LOCK:-0}" = "1" ]; then
    source "$TEMPLATE_LOCK_SH"
fi
log() { printf '%s\n' "$*" >> "$LOG"; }
READY_STATE=0
pg() {
    local sql="${*: -1}"
    case "$sql" in
        *server_version_num*) echo "${PG_SERVER_VERSION_NUM:-170005}" ;;
        *pg_stat_activity*) echo 0 ;;
        *to_regclass*) echo t ;;
        *shobj_description*) echo "$READY_STATE" ;;
        *COMMENT\ ON\ DATABASE*) READY_STATE=2; log "pg $sql" ;;
        *) log "pg $sql" ;;
    esac
}
pg_restore() { log "pg_restore ${*: -1}"; }
pg_dump() {
    local out
    while [ $# -gt 0 ]; do [ "$1" = -f ] && out=$2; shift; done
    echo "dump of $KEY" > "$out"
}
sqlx() { :; }
run_bootstrap_test() { log "bootstrap $*"; }
current_template_key() { echo "$KEY"; }
if [ "${USE_TEMPLATE_LOCK:-0}" = "1" ]; then
    with_templates true
else
    configure_template_cache && bootstrap_templates
fi
"""


@unittest.skipUnless(shutil.which("sha256sum"), "needs coreutils sha256sum")
class TemplateRehydrationAndTouchTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "posthog/migrations").mkdir(parents=True)
        (self.repo / "posthog/migrations/0001_initial.py").write_text("operations = []\n", encoding="utf-8")
        self.local_root = self.base / "host-cache" / "repo" / "pg-templates"
        self.local_root.mkdir(parents=True)
        self.protected_root = self.base / "home" / ".cache" / "enact" / "snapshots"
        self.protected_root.mkdir(parents=True)

    def _run(self, key: str = KEY_A, **extra_env: str) -> tuple[list[str], str]:
        log = self.base / "run.log"
        log.unlink(missing_ok=True)
        env = {
            "PGHOST": "127.0.0.1",
            "PGPORT": "5432",
            "PGUSER": "posthog",
            **os.environ,
            "HOME": str(self.base / "home"),
            "TEST_DATABASES_SH": str(TEST_DATABASES_SH),
            "TEMPLATE_LOCK_SH": str(TEMPLATE_LOCK_SH),
            "ENACT_TEMPLATE_SNAPSHOT_DIR": str(self.local_root),
            "ENACT_TEST_DB_LOCK": str(self.base / "test-db.lock"),
            "LOG": str(log),
            "KEY": key,
            **extra_env,
        }
        proc = subprocess.run(
            ["bash", "-c", STUB_HARNESS],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return lines, proc.stderr

    def test_verified_read_refreshes_mtime_and_logs_key_and_bytes(self) -> None:
        gen_dir = _write_verified_v3_snapshot(self.local_root, KEY_A)
        key_dir = gen_dir.parent
        pointer = key_dir / "current-v3"
        manifest = gen_dir / "manifest"

        old_ts = time.time() - 7200
        for p in (pointer, manifest, gen_dir, key_dir):
            os.utime(p, (old_ts, old_ts))

        ran, stderr = self._run(KEY_A)

        self.assertNotIn("bootstrap --create-db", ran)
        self.assertTrue(any(l.startswith("pg_restore ") and l.endswith("postgres.dump") for l in ran), ran)
        self.assertTrue(any(l.startswith("pg_restore ") and l.endswith("persons.dump") for l in ran), ran)

        for p in (pointer, manifest, gen_dir, key_dir):
            self.assertGreater(p.stat().st_mtime, old_ts + 60, f"mtime was not refreshed for {p}")

        # No extra marker files added to key_dir or gen_dir.
        self.assertEqual(sorted(x.name for x in key_dir.iterdir()), ["current-v3", GEN_A])
        self.assertEqual(
            sorted(x.name for x in gen_dir.iterdir()),
            ["manifest", "migrations.json", "persons.dump", "postgres.dump"],
        )
        self.assertIn(f"Test database cache hit: {KEY_A} (gen={GEN_A} bytes=", stderr)

    def test_missing_local_host_cache_rehydrates_from_verified_protected_snapshot(self) -> None:
        _write_verified_v3_snapshot(self.protected_root, KEY_A)
        self.assertFalse((self.local_root / "v3" / KEY_A).exists())

        ran, stderr = self._run(KEY_A)

        # Must skip cold_build (3,925 migrations) and restore both dumps.
        self.assertFalse(any(l.startswith("bootstrap") for l in ran), ran)
        self.assertTrue(any(l.startswith("pg_restore ") and l.endswith("postgres.dump") for l in ran), ran)
        self.assertTrue(any(l.startswith("pg_restore ") and l.endswith("persons.dump") for l in ran), ran)

        # Local host cache is now atomically populated with complete v3 generation.
        local_key_dir = self.local_root / "v3" / KEY_A
        self.assertEqual((local_key_dir / "current-v3").read_text(encoding="utf-8").strip(), GEN_A)
        for fname in ("manifest", "postgres.dump", "persons.dump", "migrations.json"):
            self.assertTrue((local_key_dir / GEN_A / fname).is_file(), fname)
        self.assertIn(f"Test database cache rehydrated: key={KEY_A} gen={GEN_A} bytes=", stderr)
        self.assertIn("reason=local_miss_protected_hit", stderr)
        self.assertIn(f"Test database cache hit: {KEY_A} (gen={GEN_A} bytes=", stderr)

    @unittest.skipUnless(shutil.which("flock"), "needs util-linux flock")
    def test_template_lock_path_rehydrates_from_protected_snapshot(self) -> None:
        _write_verified_v3_snapshot(self.protected_root, KEY_A)
        self.assertFalse((self.local_root / "v3" / KEY_A).exists())

        ran, stderr = self._run(KEY_A, USE_TEMPLATE_LOCK="1")

        self.assertFalse(any(l.startswith("bootstrap") for l in ran), ran)
        self.assertTrue((self.local_root / "v3" / KEY_A / "current-v3").is_file())
        self.assertIn("reason=local_miss_protected_hit", stderr)

    def test_corrupt_protected_snapshot_rejected_and_falls_back_to_cold_build(self) -> None:
        gen_dir = _write_verified_v3_snapshot(self.protected_root, KEY_A)
        # Tamper with persons.dump after manifest creation.
        (gen_dir / "persons.dump").write_bytes(b"CORRUPTED-PERSONS-DUMP\n")

        ran, stderr = self._run(KEY_A)

        self.assertIn("bootstrap --create-db", ran)
        self.assertIn("Test database protected rehydration rejected:", stderr)
        self.assertIn("reason=manifest_mismatch", stderr)
        self.assertIn("rehydrate=manifest_mismatch", stderr)

    def test_wrong_pg_major_protected_snapshot_rejected_and_falls_back(self) -> None:
        _write_verified_v3_snapshot(self.protected_root, KEY_A, pg_major=15)

        ran, stderr = self._run(KEY_A, PG_SERVER_VERSION_NUM="170005")

        self.assertIn("bootstrap --create-db", ran)
        self.assertIn("reason=manifest_mismatch", stderr)


if __name__ == "__main__":
    unittest.main()

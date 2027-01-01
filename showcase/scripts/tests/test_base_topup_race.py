"""Tests for race-safe cross-key base top-up in test_databases.sh bootstrap_templates()."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1]
KEY_A = "a" * 64
KEY_B = "b" * 64
GEN_1 = "v3.11111111"
GEN_2 = "v3.22222222"
PG_VERSION_NUM = "150019"
TIMEOUT_SECONDS = 10.0


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | 0o755)


def _seed_gen(snap_root: Path, key: str, gen: str, payload: bytes, *, corrupt: bool = False) -> Path:
    key_dir = snap_root / "v3" / key
    gen_dir = key_dir / gen
    gen_dir.mkdir(parents=True, exist_ok=True)
    for name in ("postgres.dump", "persons.dump", "migrations.json"):
        (gen_dir / name).write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    (gen_dir / "manifest").write_text(
        f"enact-test-template-v3:{key} pg15\n"
        f"{digest}  postgres.dump\n"
        f"{digest}  persons.dump\n"
        f"{digest}  migrations.json\n",
        encoding="utf-8",
    )
    if corrupt:
        (gen_dir / "postgres.dump").write_bytes(b"corrupted-mid-copy\n")
    (key_dir / "current-v3").write_text(f"{gen}\n", encoding="utf-8")
    return gen_dir


def _install_toolchain(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    _write_exec(
        bin_dir / "flock",
        f"""#!{sys.executable}
import fcntl, os, sys
mode = fcntl.LOCK_EX
mode_name = "x"
fd = None
for a in sys.argv[1:]:
    if a == "-s":
        mode, mode_name = fcntl.LOCK_SH, "s"
    elif a == "-x":
        mode, mode_name = fcntl.LOCK_EX, "x"
    elif a == "-u":
        mode, mode_name = fcntl.LOCK_UN, "u"
    elif a != "-n":
        fd = int(a)
try:
    raw = fcntl.fcntl(fd, 50, b"\\x00" * 1024)
    path = raw.split(b"\\x00", 1)[0].decode("utf-8", "replace")
except OSError:
    try:
        path = os.readlink(f"/proc/self/fd/{{fd}}")
    except OSError:
        path = f"fd:{{fd}}"
fcntl.flock(fd, mode)
log_file = os.environ.get("TEST_FLOCK_LOG", "")
if log_file:
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(f"fd={{fd}} mode={{mode_name}} path={{path}}\\n")
""",
    )
    _write_exec(
        bin_dir / "psql",
        f"""#!/usr/bin/env bash
set -euo pipefail
sql=""
for arg in "$@"; do sql="$arg"; done
case "$sql" in
    *"SHOW server_version_num"*) echo "{PG_VERSION_NUM}" ;;
    *"shobj_description"*) echo "0" ;;
    *"to_regclass"*) echo "t" ;;
    *"pg_stat_activity"*) echo "0" ;;
    *) echo "1" ;;
esac
""",
    )
    _write_exec(
        bin_dir / "pg_restore",
        """#!/usr/bin/env bash
set -euo pipefail
dump="${!#}"
if [ -n "${TEST_RESTORE_LOG:-}" ]; then
    printf '%s\\n' "$dump" >> "$TEST_RESTORE_LOG"
fi
if [ -n "${TEST_RESTORE_CONTENT_LOG:-}" ] && [ -f "$dump" ]; then
    printf '%s=%s\\n' "$(basename "$dump")" "$(cat "$dump")" >> "$TEST_RESTORE_CONTENT_LOG"
fi
# Simulate stack A retiring the source generation mid-restore on the first call.
if [ -n "${TEST_RETIRE_DIR:-}" ] && [ -d "$TEST_RETIRE_DIR" ]; then
    rm -rf "$TEST_RETIRE_DIR"
fi
""",
    )
    _write_exec(bin_dir / "sqlx", "#!/usr/bin/env bash\nexit 0\n")
    if shutil.which("sha256sum") is None:
        _write_exec(
            bin_dir / "sha256sum",
            f"""#!{sys.executable}
import hashlib, sys
for p in sys.argv[1:]:
    with open(p, "rb") as f:
        print(f"{{hashlib.sha256(f.read()).hexdigest()}}  {{p}}")
""",
        )


def _setup_repo(tmp: Path) -> tuple[Path, Path, Path, Path]:
    repo = tmp / "repo"
    scripts_dst = repo / "showcase" / "scripts"
    scripts_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_SCRIPTS / "test_databases.sh", scripts_dst / "test_databases.sh")
    shutil.copy2(_SCRIPTS / "template_lock.sh", scripts_dst / "template_lock.sh")
    snap_root = tmp / "snapshots"
    snap_root.mkdir(parents=True, exist_ok=True)
    bin_dir = tmp / "bin"
    log_dir = tmp / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    _install_toolchain(bin_dir)
    return repo, snap_root, bin_dir, log_dir


def _run_bootstrap(
    repo: Path,
    snap_root: Path,
    bin_dir: Path,
    log_dir: Path,
    base_sequence: list[str],
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    base_file = log_dir / "base-seq.txt"
    base_file.write_text("\n".join(base_sequence) + "\n", encoding="utf-8")
    counter_file = log_dir / "base-calls.txt"
    events_log = log_dir / "events.log"
    flock_log = log_dir / "flock.log"
    restore_log = log_dir / "restore.log"
    content_log = log_dir / "restore-content.log"

    env = os.environ.copy()
    env.pop("ENACT_TEST_DB_LOCK", None)
    env.pop("ENACT_PROTECTED_SNAPSHOT_DIR", None)
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "ENACT_TEMPLATE_SNAPSHOT_DIR": str(snap_root),
            "SNAPSHOT_ROOT": str(snap_root),
            "PGHOST": "127.0.0.1",
            "PGPORT": "5433",
            "PGUSER": "posthog",
            "TEST_FLOCK_LOG": str(flock_log),
            "TEST_RESTORE_LOG": str(restore_log),
            "TEST_RESTORE_CONTENT_LOG": str(content_log),
        }
    )
    if extra_env:
        env.update(extra_env)

    script = f"""
set -euo pipefail
source showcase/scripts/test_databases.sh
source showcase/scripts/template_lock.sh
current_template_key() {{ printf '%s\\n' '{KEY_B}'; }}
wait_templates_free() {{ return 0; }}
sync_sqlx_migrations() {{ return 0; }}
reset_templates() {{ echo "reset_templates" >> "{events_log}"; }}
seed_snapshot_from_artifact() {{ return 1; }}
seed_snapshot_from_verified_sibling() {{ return 1; }}
rehydrate_from_protected_snapshots() {{ return 1; }}
run_bootstrap_test() {{ echo "run_bootstrap_test" >> "{events_log}"; }}
cold_build() {{ echo "cold_build" >> "{events_log}"; }}
mark_templates_ready() {{ echo "mark_templates_ready" >> "{events_log}"; }}
dump_snapshots() {{ echo "dump_snapshots" >> "{events_log}"; }}
pg_template() {{
    if [ "$1" = "base" ]; then
        local idx=0
        [ -f "{counter_file}" ] && idx=$(cat "{counter_file}")
        idx=$((idx + 1))
        printf '%s\\n' "$idx" > "{counter_file}"
        local line
        line=$(sed -n "${{idx}}p" "{base_file}")
        [ -n "$line" ] || return 1
        printf '%s\\n' "$line"
        return 0
    fi
    if [ "$1" = "key" ]; then
        printf '%s\\n' '{KEY_B}'
        return 0
    fi
    printf '{{"format":2,"seed_fingerprint":"s","migrations":{{}}}}\\n'
}}
noop_cb() {{ return 0; }}
with_templates noop_cb
"""
    return subprocess.run(
        ["bash", "-c", script],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )


class BaseTopUpRaceTest(unittest.TestCase):
    def test_private_copy_survives_mid_restore_retirement_without_second_key_lock(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            gen1 = _seed_gen(snap_root, KEY_A, GEN_1, b"gen1-payload\n")

            proc = _run_bootstrap(
                repo,
                snap_root,
                bin_dir,
                log_dir,
                [str(gen1)],
                extra_env={"TEST_RETIRE_DIR": str(gen1)},
            )
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")

            # Source gen1 was retired mid-restore, yet both dumps restored from the private copy.
            self.assertFalse(gen1.exists())
            restored_paths = (log_dir / "restore.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(restored_paths), 2)
            for p in restored_paths:
                self.assertIn(str(snap_root / "tmp" / "base-copy."), p)
                self.assertNotIn(str(gen1), p)
            contents = (log_dir / "restore-content.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                contents,
                ["postgres.dump=gen1-payload", "persons.dump=gen1-payload"],
            )
            # Private temp directory cleaned up on return.
            self.assertEqual(list((snap_root / "tmp").glob("base-copy.*")), [])

            # No second per-key lock taken for source key KEY_A.
            flocks = (log_dir / "flock.log").read_text(encoding="utf-8").splitlines()
            self.assertTrue(any(KEY_B in line for line in flocks))
            self.assertFalse(any(KEY_A in line for line in flocks), f"unexpected lock on KEY_A: {flocks}")

            events = (log_dir / "events.log").read_text(encoding="utf-8").splitlines()
            self.assertIn("run_bootstrap_test", events)
            self.assertNotIn("cold_build", events)

    def test_retries_base_lookup_once_when_first_source_vanishes_or_fails_verification(self) -> None:
        for mode in ("vanished", "corrupt"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as d:
                    tmp = Path(d)
                    repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
                    if mode == "vanished":
                        missing_gen1 = snap_root / "v3" / KEY_A / GEN_1
                        base_first = str(missing_gen1)
                    else:
                        corrupt_gen1 = _seed_gen(snap_root, KEY_A, GEN_1, b"gen1-payload\n", corrupt=True)
                        base_first = str(corrupt_gen1)
                    gen2 = _seed_gen(snap_root, KEY_A, GEN_2, b"gen2-valid\n")

                    proc = _run_bootstrap(repo, snap_root, bin_dir, log_dir, [base_first, str(gen2)])
                    self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")

                    self.assertEqual((log_dir / "base-calls.txt").read_text(encoding="utf-8").strip(), "2")
                    events = (log_dir / "events.log").read_text(encoding="utf-8").splitlines()
                    # Only one reset_templates (for gen2); corrupt gen1 never touched templates.
                    self.assertEqual(events.count("reset_templates"), 1)
                    self.assertIn("run_bootstrap_test", events)
                    self.assertNotIn("cold_build", events)
                    contents = (log_dir / "restore-content.log").read_text(encoding="utf-8").splitlines()
                    self.assertEqual(
                        contents,
                        ["postgres.dump=gen2-valid", "persons.dump=gen2-valid"],
                    )
                    self.assertEqual(list((snap_root / "tmp").glob("base-copy.*")), [])
                    flocks = (log_dir / "flock.log").read_text(encoding="utf-8").splitlines()
                    self.assertFalse(any(KEY_A in line for line in flocks), f"unexpected lock on KEY_A: {flocks}")

    def test_falls_back_to_cold_build_after_single_retry_exhausted(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            missing_1 = str(snap_root / "v3" / KEY_A / GEN_1)
            missing_2 = str(snap_root / "v3" / KEY_A / GEN_2)
            missing_3 = str(snap_root / "v3" / KEY_A / "v3.33333333")

            proc = _run_bootstrap(repo, snap_root, bin_dir, log_dir, [missing_1, missing_2, missing_3])
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")

            # Retries exactly once (2 attempts total), never calls missing_3.
            self.assertEqual((log_dir / "base-calls.txt").read_text(encoding="utf-8").strip(), "2")
            events = (log_dir / "events.log").read_text(encoding="utf-8").splitlines()
            self.assertIn("cold_build", events)
            self.assertNotIn("run_bootstrap_test", events)
            self.assertEqual(list((snap_root / "tmp").glob("base-copy.*")), [])

    def test_falls_back_to_cp_when_hard_link_fails(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            gen1 = _seed_gen(snap_root, KEY_A, GEN_1, b"copied-payload\n")
            # Force `ln` to fail (simulating cross-device EXDEV) so cp -p fallback runs.
            _write_exec(bin_dir / "ln", "#!/usr/bin/env bash\nexit 18\n")

            proc = _run_bootstrap(repo, snap_root, bin_dir, log_dir, [str(gen1)])
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")

            contents = (log_dir / "restore-content.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                contents,
                ["postgres.dump=copied-payload", "persons.dump=copied-payload"],
            )
            self.assertEqual(list((snap_root / "tmp").glob("base-copy.*")), [])

    def test_prunes_stale_base_copy_dirs_and_keeps_recent_ones(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            gen1 = _seed_gen(snap_root, KEY_A, GEN_1, b"gen1-payload\n")

            tmp_root = snap_root / "tmp"
            tmp_root.mkdir(parents=True, exist_ok=True)
            stale_dir = tmp_root / "base-copy.stale123"
            stale_dir.mkdir()
            (stale_dir / "postgres.dump").write_bytes(b"old")
            old_ts = time.time() - (2 * 86400)
            os.utime(stale_dir, (old_ts, old_ts))

            fresh_dir = tmp_root / "base-copy.fresh456"
            fresh_dir.mkdir()
            (fresh_dir / "postgres.dump").write_bytes(b"active")

            proc = _run_bootstrap(repo, snap_root, bin_dir, log_dir, [str(gen1)])
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")

            self.assertFalse(stale_dir.exists(), "stale base-copy.* (>1 day) should be pruned")
            self.assertTrue(fresh_dir.exists(), "fresh base-copy.* (<1 day) must not be pruned")
            self.assertEqual(sorted(p.name for p in tmp_root.glob("base-copy.*")), ["base-copy.fresh456"])


if __name__ == "__main__":
    unittest.main()

"""Tests for Note 208: snapshot seed jobs rehydrate published test_db:template and reuse geolite2-mmdb."""

from __future__ import annotations

import os
import re
import sys
import stat
import shutil
import hashlib
import tempfile
import subprocess
from pathlib import Path

import unittest
from unittest import mock

_SCRIPTS = Path(__file__).resolve().parents[1]
_OVERLAY = _SCRIPTS.parents[1]
_E2E_DIR = _OVERLAY / ".enact" / "e2e"
if str(_E2E_DIR) not in sys.path:
    sys.path.insert(0, str(_E2E_DIR))

import live_posthog as lp  # noqa: E402

TEMPLATE_KEY = "a" * 64
WRONG_KEY = "b" * 64
GEN_NAME = "v3.abc12345"
PG_MAJOR = "15"
PG_VERSION_NUM = "150007"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_published_v3(
    root: Path,
    key: str,
    *,
    pg_major: str = PG_MAJOR,
    corrupt_dump: bool = False,
    symlink_dump: bool = False,
    add_sibling_inputs: bool = False,
) -> Path:
    key_dir = root / "v3" / key
    gen_dir = key_dir / GEN_NAME
    gen_dir.mkdir(parents=True, exist_ok=True)
    pg_bytes = b"PGDMP-valid-postgres-payload\n"
    persons_bytes = b"PGDMP-valid-persons-payload\n"
    migs_bytes = b'{"migrations":["posthog.0001_initial"]}\n'
    (gen_dir / "postgres.dump").write_bytes(pg_bytes)
    (gen_dir / "persons.dump").write_bytes(persons_bytes)
    (gen_dir / "migrations.json").write_bytes(migs_bytes)
    manifest = (
        f"enact-test-template-v3:{key} pg{pg_major}\n"
        f"{_sha256_bytes(pg_bytes)}  postgres.dump\n"
        f"{_sha256_bytes(persons_bytes)}  persons.dump\n"
        f"{_sha256_bytes(migs_bytes)}  migrations.json\n"
    )
    (gen_dir / "manifest").write_text(manifest, encoding="utf-8")
    if corrupt_dump:
        (gen_dir / "postgres.dump").write_bytes(b"PGDMP-CORRUPTED-payload\n")
    if symlink_dump:
        real_target = root / "outside.dump"
        real_target.write_bytes(pg_bytes)
        (gen_dir / "postgres.dump").unlink()
        (gen_dir / "postgres.dump").symlink_to(real_target)
    (key_dir / "current-v3").write_text(f"{GEN_NAME}\n", encoding="utf-8")
    if add_sibling_inputs:
        (key_dir / "seed-inputs.json").write_text('{"version":2,"stub":true}\n', encoding="utf-8")
    return gen_dir


def _install_fake_pg_toolchain(bin_dir: Path, state_dir: Path, *, template_key: str = TEMPLATE_KEY) -> None:
    """Create minimal executable stubs for psql, pg_restore, sqlx, flock, and sha256sum (if needed)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    def _mk(name: str, body: str) -> None:
        p = bin_dir / name
        p.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Stub psql to track template comments and return PG_VERSION_NUM.
    _mk(
        "psql",
        f"""
sql=""
for arg in "$@"; do
    prev="$sql"
    sql="$arg"
done
case "$sql" in
    *"SHOW server_version_num"*)
        echo "{PG_VERSION_NUM}"
        ;;
    *"shobj_description"*)
        if [ -f "{state_dir}/templates_marked_ready" ]; then
            echo "2"
        else
            echo "0"
        fi
        ;;
    *"to_regclass"*)
        if [ -f "{state_dir}/schema_restored" ] || [ -f "{state_dir}/templates_marked_ready" ]; then
            echo "t"
        else
            echo "f"
        fi
        ;;
    *"COMMENT ON DATABASE"*)
        touch "{state_dir}/templates_marked_ready"
        ;;
    *"pg_stat_activity"*)
        echo "0"
        ;;
    *)
        echo "1"
        ;;
esac
""",
    )
    _mk(
        "pg_restore",
        f"""
echo "pg_restore:$*" >> "{state_dir}/events.log"
touch "{state_dir}/schema_restored"
""",
    )
    _mk(
        "sqlx",
        f"""
echo "sqlx:$*" >> "{state_dir}/events.log"
""",
    )
    # Portable flock stub for macOS (which lacks GNU util-linux flock).
    if shutil.which("flock") is None:
        _mk("flock", "exit 0\n")
    # Portable sha256sum shim if macOS doesn't have coreutils sha256sum.
    if shutil.which("sha256sum") is None:
        _mk(
            "sha256sum",
            'exec python3 -c \'import hashlib,sys\nfor p in sys.argv[1:]: print(f"{hashlib.sha256(open(p,\\"rb\\").read()).hexdigest()}  {p}")\' "$@"\n',
        )


def _run_with_templates_harness(
    repo: Path,
    snapshot_root: Path,
    *,
    env_extra: dict[str, str],
    cwd: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run real test_databases.sh + template_lock.sh with_templates against stubbed pg tools."""
    state_dir = repo / ".test-state"
    bin_dir = repo / ".test-bin"
    _install_fake_pg_toolchain(bin_dir, state_dir)

    # Copy real test_databases.sh and template_lock.sh into temp repo.
    scripts_dst = repo / "showcase" / "scripts"
    scripts_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_SCRIPTS / "test_databases.sh", scripts_dst / "test_databases.sh")
    shutil.copy2(_SCRIPTS / "template_lock.sh", scripts_dst / "template_lock.sh")
    (repo / ".enact" / "state").mkdir(parents=True, exist_ok=True)

    harness = f"""
set -euo pipefail
source "{scripts_dst / "test_databases.sh"}"
source "{scripts_dst / "template_lock.sh"}"
# Override key computation & cold bootstrap to record calls without needing Django/pytest.
current_template_key() {{ printf '%s\\n' '{TEMPLATE_KEY}'; }}
template_seed_inputs_json() {{ printf '%s\\n' '{{"version":2,"stub":true}}'; }}
bootstrap_templates() {{
    echo "bootstrap_templates_called" >> "{state_dir}/events.log"
    touch "{state_dir}/templates_marked_ready"
    return 0
}}
fresh_clone_stub() {{
    echo "clone_called:$1" >> "{state_dir}/events.log"
}}
with_templates fresh_clone_stub test_posthog_seed_1
"""
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "PGHOST": "127.0.0.1",
            "PGPORT": "5432",
            "PGUSER": "posthog",
            "PGPASSWORD": "posthog",
            "ENACT_TEMPLATE_SNAPSHOT_DIR": str(snapshot_root),
            "SNAPSHOT_ROOT": str(snapshot_root),
            "ENACT_TEST_DB_LOCK": str(repo / ".enact" / "state" / "test-databases.lock"),
        }
    )
    env.pop("ENACT_PROTECTED_SNAPSHOT_DIR", None)
    env.pop("ENACT_STRICT_PROTECTED_REHYDRATE", None)
    env.update(env_extra)
    proc = subprocess.run(
        ["bash", "-c", harness],
        cwd=str(cwd or repo),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    events_path = state_dir / "events.log"
    events = events_path.read_text(encoding="utf-8").splitlines() if events_path.is_file() else []
    return proc, events


class ResolveProtectedSnapshotDirTests(unittest.TestCase):
    def test_returns_abs_path_only_when_published_dir_exists(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            self.assertIsNone(lp._resolve_seed_protected_snapshot_dir(repo, {}))
            pub = repo / ".enact" / "state" / "pg-templates"
            pub.mkdir(parents=True)
            resolved = lp._resolve_seed_protected_snapshot_dir(repo, {})
            self.assertEqual(resolved, str(pub.resolve()))
            self.assertTrue(Path(resolved).is_absolute())

    def test_respects_explicit_override_and_resolves_relative_path(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            resolved = lp._resolve_seed_protected_snapshot_dir(
                repo, {"ENACT_PROTECTED_SNAPSHOT_DIR": "custom/protected"}
            )
            self.assertEqual(resolved, str((repo.resolve() / "custom" / "protected").resolve()))


class ProtectedRehydrateContractTests(unittest.TestCase):
    def test_hit_rehydrates_without_bootstrap_even_after_cd(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            other_cwd = tmp / "elsewhere"
            other_cwd.mkdir()
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()
            pub_root = repo / ".enact" / "state" / "pg-templates"
            _write_published_v3(pub_root, TEMPLATE_KEY)

            prot_dir = lp._resolve_seed_protected_snapshot_dir(repo, {})
            self.assertEqual(prot_dir, str(pub_root.resolve()))
            assert prot_dir is not None

            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={
                    "ENACT_PROTECTED_SNAPSHOT_DIR": prot_dir,
                    "ENACT_STRICT_PROTECTED_REHYDRATE": "1",
                },
                cwd=other_cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Test database cache rehydrated:", proc.stderr)
            self.assertIn("reason=local_miss_protected_hit", proc.stderr)
            self.assertNotIn("bootstrap_templates_called", events)
            self.assertTrue(any(e.startswith("pg_restore:") and "postgres.dump" in e for e in events), events)
            self.assertTrue(any(e.startswith("pg_restore:") and "persons.dump" in e for e in events), events)
            self.assertIn("clone_called:test_posthog_seed_1", events)
            self.assertTrue((snap_root / "v3" / TEMPLATE_KEY / "current-v3").is_file())

    def test_wrong_key_falls_back_to_cold_even_with_sibling_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()
            pub_root = repo / ".enact" / "state" / "pg-templates"
            _write_published_v3(pub_root, WRONG_KEY, add_sibling_inputs=True)

            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={
                    "ENACT_PROTECTED_SNAPSHOT_DIR": str(pub_root.resolve()),
                    "ENACT_STRICT_PROTECTED_REHYDRATE": "1",
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("Test database cache rehydrated:", proc.stderr)
            self.assertIn("bootstrap_templates_called", events)
            self.assertFalse((snap_root / "v3" / TEMPLATE_KEY / "current-v3").exists())

    def test_corrupt_dump_rejected_and_falls_back_to_cold(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()
            pub_root = repo / ".enact" / "state" / "pg-templates"
            _write_published_v3(pub_root, TEMPLATE_KEY, corrupt_dump=True)

            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={
                    "ENACT_PROTECTED_SNAPSHOT_DIR": str(pub_root.resolve()),
                    "ENACT_STRICT_PROTECTED_REHYDRATE": "1",
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Test database protected rehydration rejected:", proc.stderr)
            self.assertIn("reason=manifest_mismatch", proc.stderr)
            self.assertIn("bootstrap_templates_called", events)
            self.assertFalse((snap_root / "v3" / TEMPLATE_KEY / "current-v3").exists())

    def test_symlink_in_protected_dump_rejected_and_falls_back_to_cold(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()
            pub_root = repo / ".enact" / "state" / "pg-templates"
            _write_published_v3(pub_root, TEMPLATE_KEY, symlink_dump=True)

            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={
                    "ENACT_PROTECTED_SNAPSHOT_DIR": str(pub_root.resolve()),
                    "ENACT_STRICT_PROTECTED_REHYDRATE": "1",
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Test database protected rehydration rejected:", proc.stderr)
            self.assertIn("reason=missing_or_empty_files", proc.stderr)
            self.assertIn("bootstrap_templates_called", events)

    def test_missing_published_folder_falls_back_to_cold(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            repo.mkdir()
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()

            self.assertIsNone(lp._resolve_seed_protected_snapshot_dir(repo, {}))
            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={
                    "ENACT_STRICT_PROTECTED_REHYDRATE": "1",
                    # Point default HOME protected root at snap_root so same_root mirrors hosted runner.
                    "HOME": str(snap_root),
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("Test database cache rehydrated:", proc.stderr)
            self.assertIn("bootstrap_templates_called", events)

    def test_normal_artifact_seed_also_rejects_corrupt_dump_before_copy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "target-snaps"
            snap_root.mkdir()
            pub_root = repo / ".enact" / "state" / "pg-templates"
            _write_published_v3(pub_root, TEMPLATE_KEY, corrupt_dump=True)

            proc, events = _run_with_templates_harness(
                repo,
                snap_root,
                env_extra={"HOME": str(snap_root)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("rejected artifact", proc.stderr)
            self.assertIn("manifest mismatch", proc.stderr)
            self.assertIn("bootstrap_templates_called", events)


class SeedSnapshotsEnvWiringTests(unittest.TestCase):
    def _run_seed_capture_env(self, *, only: str, create_published_dir: bool) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            repo.mkdir()
            target_root = tmp / "target-snaps"
            target_root.mkdir()
            if create_published_dir:
                (repo / ".enact" / "state" / "pg-templates").mkdir(parents=True)

            captured: dict[str, str] = {}

            def fake_prepare():
                live_env = {
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                    "PGUSER": "posthog",
                    "PGPASSWORD": "posthog",
                    "ENACT_TEMPLATE_SNAPSHOT_DIR": str(target_root),
                }
                return TEMPLATE_KEY, live_env, "test_posthog_seed_1", "posthog_seed_1", "seed_1", ["clickhouse-client"]

            def fake_query(db: str, sql: str, **kw) -> str:
                if "server_version_num" in sql:
                    return PG_VERSION_NUM
                return ""

            def fake_runner(cmd, **kw):
                return subprocess.CompletedProcess(cmd, 0, stdout="25.3.1\n", stderr="")

            def fake_fresh_clone(r, live_db, env, **kw):
                captured.update(env)
                raise RuntimeError("stop-after-capture")

            with (
                mock.patch.object(lp, "_fresh_django_clone_via_templates", side_effect=fake_fresh_clone),
                mock.patch.object(lp, "_lmc") as mock_lmc,
            ):
                mock_lmc.write_seed_attempt.return_value = None
                if only == "pg":

                    def fake_migrate_pg(**kw):
                        # Exercise real base_env passed by seed_snapshots to migrate_pg.
                        captured.update(kw["base_env"])
                        raise RuntimeError("stop-after-capture")

                    with mock.patch.object(lp, "migrate_pg", side_effect=fake_migrate_pg):
                        with self.assertRaisesRegex(RuntimeError, "stop-after-capture"):
                            lp.seed_snapshots(
                                repo=repo,
                                snapshot_root=target_root,
                                only="pg",
                                env={"PGPORT": "5432"},
                                runner=fake_runner,
                                query_fn=fake_query,
                                migrate_pg_fn=lp.migrate_pg,
                                prepare_fn=fake_prepare,
                            )
                else:

                    def fake_migrate_ch(**kw):
                        # Trigger CH's lazy Postgres bootstrap callback.
                        kw["ensure_pg_ready_fn"]()
                        return "cold"

                    with mock.patch.object(lp, "migrate_ch", side_effect=fake_migrate_ch):
                        with self.assertRaisesRegex(RuntimeError, "stop-after-capture"):
                            lp.seed_snapshots(
                                repo=repo,
                                snapshot_root=target_root,
                                only="ch",
                                env={"PGPORT": "5432"},
                                runner=fake_runner,
                                query_fn=fake_query,
                                migrate_ch_fn=lp.migrate_ch,
                                prepare_fn=fake_prepare,
                            )
            return captured

    def test_pg_seed_sets_abs_protected_dir_only_when_present(self) -> None:
        env_hit = self._run_seed_capture_env(only="pg", create_published_dir=True)
        self.assertTrue(env_hit.get("ENACT_PROTECTED_SNAPSHOT_DIR", "").endswith("/.enact/state/pg-templates"))
        self.assertTrue(Path(env_hit["ENACT_PROTECTED_SNAPSHOT_DIR"]).is_absolute())
        self.assertEqual(env_hit.get("ENACT_STRICT_PROTECTED_REHYDRATE"), "1")

        env_miss = self._run_seed_capture_env(only="pg", create_published_dir=False)
        self.assertNotIn("ENACT_PROTECTED_SNAPSHOT_DIR", env_miss)
        self.assertEqual(env_miss.get("ENACT_STRICT_PROTECTED_REHYDRATE"), "1")

    def test_ch_seed_lazy_pg_bootstrap_uses_same_protected_dir(self) -> None:
        env_hit = self._run_seed_capture_env(only="ch", create_published_dir=True)
        self.assertTrue(env_hit.get("ENACT_PROTECTED_SNAPSHOT_DIR", "").endswith("/.enact/state/pg-templates"))
        self.assertTrue(Path(env_hit["ENACT_PROTECTED_SNAPSHOT_DIR"]).is_absolute())
        self.assertEqual(env_hit.get("ENACT_STRICT_PROTECTED_REHYDRATE"), "1")

        env_miss = self._run_seed_capture_env(only="ch", create_published_dir=False)
        self.assertNotIn("ENACT_PROTECTED_SNAPSHOT_DIR", env_miss)


class SeedGeoipCacheAndPinTests(unittest.TestCase):
    def test_ci_cue_restores_geolite2_mmdb_for_both_snapshot_seeds(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        for cache_name in ("live-pg-migrations", "live-ch-migrations"):
            m = re.search(rf'"{cache_name}":\s*\{{(.*?)\n\t\t\}}', ci_text, re.DOTALL)
            self.assertIsNotNone(m, f"missing cache block {cache_name}")
            assert m is not None
            seed_m = re.search(r"seed:\s*\{(.*?)\n\t\t\t\}", m.group(1), re.DOTALL)
            self.assertIsNotNone(seed_m, f"missing seed block in {cache_name}")
            assert seed_m is not None
            self.assertIn(
                'restore_caches:   ["geolite2-mmdb"]',
                seed_m.group(1),
                f"{cache_name}.seed must restore geolite2-mmdb",
            )
            self.assertIn(
                'needs_outputs:    ["test_db:template"]',
                seed_m.group(1),
                f'{cache_name}.seed must declare needs_outputs: ["test_db:template"]',
            )

    def test_enact_warm_wires_needs_outputs_restore_for_both_snapshot_seeds(self) -> None:
        warm_text = (_OVERLAY / ".github" / "workflows" / "enact-warm.yml").read_text(encoding="utf-8")
        for job_name in ("warm-cache-live-pg-migrations", "warm-cache-live-ch-migrations"):
            m = re.search(rf"^  {job_name}:\n(.*?)(?=^  [a-z0-9_-]+:\n|\Z)", warm_text, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(m, f"missing job {job_name} in enact-warm.yml")
            assert m is not None
            block = m.group(1)
            self.assertIn("- warm-cache-geolite2-mmdb", block, f"{job_name} must depend on warm-cache-geolite2-mmdb")
            self.assertIn("- warm-missing-outputs", block, f"{job_name} must depend on warm-missing-outputs")
            self.assertIn("Restore Published Outputs (test_db:template)", block)
            self.assertIn("run: enact ci host-outputs seed-restore", block)
            self.assertIn("Restore Cache [GeoLite2 City MMDB database]", block)

    def test_restored_geoip_skips_download_and_rejects_tampered_pin(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "share").mkdir(parents=True)
            payload = b"valid-geolite2-mmdb-bytes"
            expected_sha = _sha256_bytes(payload)
            mmdb = repo / "share" / "GeoLite2-City.mmdb"
            meta = repo / "share" / "GeoLite2-City.json"
            mmdb.write_bytes(payload)
            meta.write_text('{"date":"2026-01-01"}\n', encoding="utf-8")

            calls: list[list[str]] = []

            def fake_runner(cmd, **kw):
                calls.append(list(cmd))
                mmdb.write_bytes(payload)
                meta.write_text('{"date":"2026-01-01"}\n', encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            # 1. Restored file matching pin: 0 downloads.
            lp.ensure_geoip(repo, {"ENACT_GEOIP_SHA256": expected_sha}, runner=fake_runner)
            self.assertEqual(calls, [], "pinned restored GeoLite2 must not invoke bin/download-mmdb")

            # 2. Restored file tampered: rejected & forces re-download + re-pin.
            mmdb.write_bytes(b"tampered-bytes")
            lp.ensure_geoip(repo, {"ENACT_GEOIP_SHA256": expected_sha}, runner=fake_runner)
            self.assertEqual(calls, [["bash", "bin/download-mmdb"]])
            self.assertEqual(mmdb.read_bytes(), payload)

    def test_geoip_seed_host_cache_hit_uses_zero_downloads_and_stages_both_files(self) -> None:
        """Actions miss + valid $ENACT_HOST_CACHE/shared copy stages both files with 0 downloads."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            (repo / "bin").mkdir(parents=True)
            # Fail loudly if ensure-geoip ever tries to invoke bin/download-mmdb.
            dl = repo / "bin" / "download-mmdb"
            dl.write_text("#!/usr/bin/env bash\necho 'UNEXPECTED NETWORK DOWNLOAD' >&2\nexit 99\n", encoding="utf-8")
            dl.chmod(0o755)

            payload = b"verified-ax102-geolite2-mmdb-bytes"
            expected_sha = _sha256_bytes(payload)
            host_cache = tmp / "host-cache"
            shared = host_cache / "shared"
            shared.mkdir(parents=True)
            (shared / f"GeoLite2-City-{expected_sha[:16]}.mmdb").write_bytes(payload)

            env = os.environ.copy()
            env["ENACT_HOST_CACHE"] = str(host_cache)
            env["ENACT_GEOIP_SHA256"] = expected_sha
            proc = subprocess.run(
                [sys.executable, str(_OVERLAY / ".enact" / "e2e" / "live_posthog.py"), "ensure-geoip", "--repo", str(repo)],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("geoip host-cache hit", proc.stderr)
            self.assertNotIn("UNEXPECTED NETWORK DOWNLOAD", proc.stderr)
            mmdb = repo / "share" / "GeoLite2-City.mmdb"
            meta = repo / "share" / "GeoLite2-City.json"
            self.assertTrue(mmdb.is_file() and not mmdb.is_symlink())
            self.assertEqual(mmdb.read_bytes(), payload)
            self.assertTrue(meta.is_file() and meta.stat().st_size > 0)

    def test_geoip_seed_missing_or_corrupt_host_copy_fails_loudly_without_leaving_files(self) -> None:
        """Actions miss + missing/corrupted host copy fails closed on pin mismatch (no save)."""
        payload = b"expected-pinned-mmdb-bytes"
        expected_sha = _sha256_bytes(payload)
        for scenario in ("corrupt_host_copy", "missing_host_copy"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo = tmp / "repo"
                (repo / "bin").mkdir(parents=True)
                # Simulate upstream drifting away from the pinned SHA-256.
                dl = repo / "bin" / "download-mmdb"
                dl.write_text(
                    "#!/usr/bin/env bash\n"
                    "mkdir -p share\n"
                    "printf 'drifted-upstream-mmdb' > share/GeoLite2-City.mmdb\n"
                    "printf '{\"date\":\"drifted\"}\\n' > share/GeoLite2-City.json\n",
                    encoding="utf-8",
                )
                dl.chmod(0o755)

                host_cache = tmp / "host-cache"
                shared = host_cache / "shared"
                shared.mkdir(parents=True)
                cached_mmdb = shared / f"GeoLite2-City-{expected_sha[:16]}.mmdb"
                if scenario == "corrupt_host_copy":
                    cached_mmdb.write_bytes(b"corrupted-host-mmdb-bytes")

                env = os.environ.copy()
                env["ENACT_HOST_CACHE"] = str(host_cache)
                env["ENACT_GEOIP_SHA256"] = expected_sha
                proc = subprocess.run(
                    [sys.executable, str(_OVERLAY / ".enact" / "e2e" / "live_posthog.py"), "ensure-geoip", "--repo", str(repo)],
                    cwd=str(repo),
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(proc.returncode, 0, f"{scenario} must fail loudly")
                self.assertIn("failed pin verification", proc.stderr)
                self.assertFalse((repo / "share" / "GeoLite2-City.mmdb").exists())
                self.assertFalse((repo / "share" / "GeoLite2-City.json").exists())
                if scenario == "corrupt_host_copy":
                    self.assertFalse(cached_mmdb.exists(), "corrupt host cache copy must be unlinked")

    def test_geoip_seed_workflow_routes_to_ax102_preserves_key_and_passes_host_cache(self) -> None:
        """U57: warm-cache-geolite2-mmdb runs on ax102 with ENACT_HOST_CACHE, full mirror checkout, unchanged consumer key, no R2 upload."""
        expected_key = "geolite2-mmdb-3-${{ runner.os }}-pin-d8a2c5c43c13cc86-${{ hashFiles('bin/download-mmdb') }}"
        warm_text = (_OVERLAY / ".github" / "workflows" / "enact-warm.yml").read_text(encoding="utf-8")
        m = re.search(
            r"^  warm-cache-geolite2-mmdb:\n(.*?)(?=^  [a-z0-9_-]+:\n|\Z)",
            warm_text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(m, "missing warm-cache-geolite2-mmdb job")
        assert m is not None
        job = m.group(1)

        # Runs on self-hosted ax102 (tonky-ci) without root enve wrapper scrubbing ENACT_HOST_CACHE.
        self.assertIn("- self-hosted", job)
        self.assertIn("- tonky-ci", job)
        self.assertNotIn("ENACT_ENVIRONMENT_FILE: ", job)
        self.assertFalse((_OVERLAY / "enve.cue").exists(), "root enve.cue would wrap Seed Cache in enve run")

        # Probe Runner Caches exports ENACT_HOST_CACHE before Seed Cache runs ensure-geoip.
        probe_idx = job.index("ENACT_HOST_CACHE=$host")
        seed_idx = job.index("python3 .enact/e2e/live_posthog.py ensure-geoip && sha256sum share/GeoLite2-City.mmdb")
        self.assertLess(probe_idx, seed_idx)
        self.assertNotIn("$RUN_PREFIX bash bin/download-mmdb", job)

        # Self-hosted host mirror checkout checks out the full tree (ENACT_SPARSE_CONE: ""),
        # so bin/download-mmdb, .enact/e2e/live_posthog.py, and .enact/e2e/live_migrate_cache.py are present.
        self.assertIn("name: Checkout from the Host Mirror", job)
        self.assertIn('ENACT_SPARSE_CONE: ""', job)
        self.assertTrue((_OVERLAY / ".enact" / "e2e" / "live_posthog.py").is_file())
        self.assertTrue((_OVERLAY / ".enact" / "e2e" / "live_migrate_cache.py").is_file())
        self.assertIn("+^bin/download-mmdb$", job)
        self.assertIn(r"+^\.enact(/.*)?$", job)

        # Lookup-only fast path skips Seed/Verify/Save on Actions cache hit.
        self.assertIn('lookup-only: "true"', job)
        self.assertIn("steps.cache_geolite2_mmdb_lookup.outputs.cache-hit != 'true'", job)
        self.assertIn("steps.seed_cache_geolite2_mmdb.outcome == 'success'", job)
        self.assertIn("steps.cache_geolite2_mmdb.outputs.cache-hit != 'true'", job)

        # Private GHA L1 cache only (no public R2 upload).
        self.assertIn("uses: actions/cache/save@v6", job)
        self.assertNotIn("cache-pack", job)
        self.assertNotIn("s3://", job)

        # Consumer cache key & paths are byte-for-byte identical across warm + CI + local workflows.
        self.assertIn(f"key: {expected_key}", job)
        for wf_name in ("ci.yml", "ci-matrix.yml", "local.yml", "local-matrix.yml"):
            wf_text = (_OVERLAY / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            self.assertIn(f"key: {expected_key}", wf_text, f"{wf_name} consumer key drifted")
            self.assertIn("share/GeoLite2-City.mmdb", wf_text)
            self.assertIn("share/GeoLite2-City.json", wf_text)


if __name__ == "__main__":
    unittest.main()

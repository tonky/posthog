"""Unit tests for live-pg/ch seed-fingerprint guard, visible fallback, and outer cache key parity."""

from __future__ import annotations

import contextlib
import hashlib
import gzip
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_OVERLAY = Path(__file__).resolve().parents[3]
_SCRIPTS = _OVERLAY / "showcase" / "scripts"
_E2E_DIR = _OVERLAY / ".enact" / "e2e"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_TI = _load_mod("template_inputs_live_guard_test", _SCRIPTS / "template_inputs.py")
_LMC = _load_mod("live_migrate_cache_guard_test", _E2E_DIR / "live_migrate_cache.py")
_LP = _load_mod("live_posthog_guard_test", _E2E_DIR / "live_posthog.py")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_fake_pg_repo(root: Path) -> None:
    _write(root / "products" / "db_routing.yaml", "routes:\n  - app_label: surveys\n    database: surveys\n")
    _write(root / "posthog" / "product_db_config.py", "ROUTING = True\n")
    _write(root / "posthog" / "product_db_router.py", "class Router: pass\n")
    _write(root / "posthog" / "migrations" / "0001_initial.py", "# m1\n")
    _write(root / "products" / "surveys" / "backend" / "migrations" / "0001_initial.py", "# s1\n")
    _write(root / "products" / "dashboards" / "backend" / "facade" / "contracts.py", "TEMPLATE_V = 1\n")
    _write(
        root / "products" / "demo" / "backend" / "logic" / "dashboard_template_seeds" / "default.json",
        '{"name": "default-v1"}\n',
    )
    _write(root / "products" / "surveys" / "backend" / "console.py", "GROUPS = ['a']\n")
    _write(root / "posthog" / "management" / "commands" / "setup_test_environment.py", "# setup\n")


def _publish_pg_snapshot(store_root: Path, repo_root: Path, template_key: str, pg_major: str = "15") -> tuple[str, Path]:
    applied = [["posthog", "0001_initial"], ["surveys", "0001_initial"]]
    if (repo_root / "posthog/session/migrations/0001_initial.py").exists():
        applied.append(["posthog_session", "0001_initial"])
    if (repo_root / "products/session_replay/backend/migrations/0001_initial.py").exists():
        applied.append(["replay", "0001_initial"])
    key = _LMC.compute_pg_key(repo_root, template_key, pg_major)
    meta = {
        "template_key": template_key,
        "routed_apps": _LMC.routed_apps(repo_root),
        "applied": applied,
        "applied_hashes": _LMC.build_pg_applied_hashes(repo_root, applied),
        "non_migration_hash": _LMC.compute_pg_non_migration_hash(repo_root, pg_major),
    }
    gen_dir = _LMC.publish_generation(
        store_root,
        _LMC.PG_FORMAT_PREFIX,
        key,
        f"pg{pg_major}",
        {
            "live-postgres.dump": b"PGDMP-synthetic",
            "live-migrations.json": json.dumps(meta, sort_keys=True).encode("utf-8"),
        },
    )
    return key, gen_dir


class LiveMigrateSeedGuardTests(unittest.TestCase):
    def test_session_migration_base_checks_applied_bytes(self) -> None:
        for directory in ("posthog/session", "products/session_replay/backend"):
            with self.subTest(directory=directory):
                self._check_migration_base(directory)

    def _check_migration_base(self, directory: str) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo, store = Path(d) / "repo", Path(d) / "live-v1"
            _make_fake_pg_repo(repo)
            first = repo / directory / "migrations/0001_initial.py"
            _write(first, "# session v1")
            _, generation = _publish_pg_snapshot(store, repo, "a" * 64)
            _write(first.with_name("0002_next.py"), "# append")
            self.assertEqual(_LMC.select_pg_base(store, repo, "b" * 64, "15"), generation)
            _write(first, "# session v2")
            self.assertIsNone(_LMC.select_pg_base(store, repo, "c" * 64, "15"))
            first.unlink()
            first.with_name("0002_next.py").unlink()
            self.assertIsNone(_LMC.select_pg_base(store, repo, "d" * 64, "15"))

    def test_seed_edit_rejects_pg_base_while_unchanged_and_migration_append_accept(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            store = tmp / "snaps" / "live-v1"
            _make_fake_pg_repo(repo)
            tpl_key = "a" * 64
            orig_key, gen_dir = _publish_pg_snapshot(store, repo, tpl_key)

            # Control 1: unchanged repo selects the published snapshot.
            self.assertEqual(_LMC.select_pg_base(store, repo, tpl_key, "15"), gen_dir)

            # Control 2: appending a new migration with unchanged seeds still selects the base.
            new_mig = repo / "products" / "surveys" / "backend" / "migrations" / "0002_add_col.py"
            _write(new_mig, "# s2\n")
            self.assertEqual(_LMC.select_pg_base(store, repo, tpl_key, "15"), gen_dir)
            self.assertNotEqual(_LMC.compute_pg_key(repo, tpl_key, "15"), orig_key)
            new_mig.unlink()

            # Mutating each seed/facade/console file rejects the base (returns None) and rotates key.
            for rel, updated in [
                ("products/dashboards/backend/facade/contracts.py", "TEMPLATE_V = 2\n"),
                ("products/demo/backend/logic/dashboard_template_seeds/default.json", '{"name": "default-v2"}\n'),
                ("products/surveys/backend/console.py", "GROUPS = ['a', 'b']\n"),
            ]:
                with self.subTest(mutated=rel):
                    target = repo / rel
                    original = target.read_text(encoding="utf-8")
                    try:
                        target.write_text(updated, encoding="utf-8")
                        self.assertIsNone(
                            _LMC.select_pg_base(store, repo, tpl_key, "15"),
                            f"Editing {rel} must reject stale live-pg base snapshot",
                        )
                        self.assertNotEqual(_LMC.compute_pg_key(repo, tpl_key, "15"), orig_key)
                    finally:
                        target.write_text(original, encoding="utf-8")
                    # Restoring original content restores exact match.
                    self.assertEqual(_LMC.select_pg_base(store, repo, tpl_key, "15"), gen_dir)

    def test_host_root_adopts_restored_snapshots_without_touching_its_own(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, host, restored = tmp / "repo", tmp / "host" / "pg-templates", tmp / "home" / "snapshots"
            _make_fake_pg_repo(repo)
            tpl_key = "a" * 64
            key, restored_gen = _publish_pg_snapshot(restored / "live-v1", repo, tpl_key)
            _LMC.publish_generation(restored / "ch-v1", "ch-test", "c" * 64, "", {"ddl.json": b"[]"})
            (restored / "live-v1" / ("d" * 64)).mkdir()  # no pointer: never a snapshot

            # The host lacks the key, so a job there would migrate from zero.
            self.assertIsNone(_LMC.select_pg_base(host / "live-v1", repo, tpl_key, "15"))
            self.assertEqual(
                _LP.adopt_restored_snapshots(host, restored), [f"live-v1/{key}", f"ch-v1/{'c' * 64}"]
            )
            adopted = _LMC.select_pg_base(host / "live-v1", repo, tpl_key, "15")
            self.assertEqual(adopted, host / "live-v1" / key / restored_gen.name)
            self.assertEqual(sorted(p.name for p in host.iterdir()), ["ch-v1", "live-v1"], "staging left behind")

            # A key the host already has keeps its own generation, even if the restored one differs.
            _publish_pg_snapshot(restored / "live-v1", repo, tpl_key)
            self.assertEqual(_LP.adopt_restored_snapshots(host, restored), [])
            self.assertEqual(_LMC.select_pg_base(host / "live-v1", repo, tpl_key, "15"), adopted)

            # Hosted runners read the restored root itself; an absent one changes nothing.
            self.assertEqual(_LP.adopt_restored_snapshots(restored, restored), [])
            self.assertEqual(_LP.adopt_restored_snapshots(host, tmp / "absent"), [])

    def test_adopt_restored_checkout_depth_parity_and_nothing_adopted_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            fake_repo = tmp / "fake_repo"
            _make_fake_pg_repo(fake_repo)
            tpl_key = "a" * 64
            ch_key = "c" * 64
            cases = [
                (
                    "gh-hosted",
                    tmp / "home" / "runner" / "work" / "posthog" / "posthog",
                    tmp / "home" / "runner" / ".cache" / "enact" / "snapshots",
                ),
                (
                    "ax102",
                    tmp / "cache" / "repo" / "_work" / "current" / "posthog" / "posthog",
                    tmp / "cache" / "repo" / "pg-templates",
                ),
            ]
            for label, checkout, snap_root in cases:
                with self.subTest(runner=label):
                    restored = checkout / ".enact" / "state" / "restored-live-snapshots"
                    pg_key, pg_gen = _publish_pg_snapshot(restored / "live-v1", fake_repo, tpl_key)
                    _LMC.publish_generation(restored / "ch-v1", _LMC.CH_FORMAT_PREFIX, ch_key, "ch26.9", {"ddl.json": b"[]"})

                    # 1. Fresh checkout adopts both stores regardless of checkout depth.
                    buf = io.StringIO()
                    with contextlib.redirect_stderr(buf):
                        rc = _LP.main(
                            ["adopt-restored", "--snapshot-root", str(snap_root), "--restored-root", str(restored)]
                        )
                    self.assertEqual(rc, 0)
                    err = buf.getvalue()
                    self.assertIn(f"adopted the restored live-v1/{pg_key}", err)
                    self.assertIn(f"adopted the restored ch-v1/{ch_key}", err)
                    self.assertNotIn("nothing adopted", err)
                    self.assertEqual(_LMC.select_pg_base(snap_root / "live-v1", fake_repo, tpl_key, "15"), snap_root / "live-v1" / pg_key / pg_gen.name)
                    self.assertIsNotNone(
                        _LMC.resolve_verified_generation(
                            snap_root / "ch-v1", _LMC.CH_FORMAT_PREFIX, ch_key, ("ddl.json",), expected_runtime_tag="ch26.9"
                        )
                    )

                    # 2. Re-running when keys already exist logs explicit diagnostic with counts.
                    buf2 = io.StringIO()
                    with contextlib.redirect_stderr(buf2):
                        rc2 = _LP.main(
                            ["adopt-restored", "--snapshot-root", str(snap_root), "--restored-root", str(restored)]
                        )
                    self.assertEqual(rc2, 0)
                    err2 = buf2.getvalue()
                    self.assertIn("live-snapshots: nothing adopted", err2)
                    self.assertIn(f"snapshot_root={snap_root}", err2)
                    self.assertIn(f"restored_root={restored}", err2)
                    self.assertIn("exists=True", err2)

                    # 3. Missing restored_root logs exists=False explicitly.
                    missing = checkout / ".enact" / "state" / "missing-live-snapshots"
                    buf3 = io.StringIO()
                    with contextlib.redirect_stderr(buf3):
                        rc3 = _LP.main(
                            ["adopt-restored", "--snapshot-root", str(snap_root), "--restored-root", str(missing)]
                        )
                    self.assertEqual(rc3, 0)
                    err3 = buf3.getvalue()
                    self.assertIn("live-snapshots: nothing adopted", err3)
                    self.assertIn(f"restored_root={missing}", err3)
                    self.assertIn("exists=False", err3)

    def test_ci_cue_live_snapshot_caches_use_checkout_relative_transport_path(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")

        def _extract_block(label: str) -> str:
            start = ci_text.find(f'"{label}":')
            assert start != -1, f"{label} block not found"
            open_idx = ci_text.find("{", start)
            depth = 0
            for idx in range(open_idx, len(ci_text)):
                if ci_text[idx] == "{":
                    depth += 1
                elif ci_text[idx] == "}":
                    depth -= 1
                    if depth == 0:
                        return ci_text[open_idx : idx + 1]
            raise AssertionError(f"unterminated block for {label}")

        for label, version, store in (
            ("live-pg-migrations", "3", "live-v1"),
            ("live-ch-migrations", "4", "ch-v1"),
        ):
            block = _extract_block(label)
            self.assertIn(f'version:    "{version}"', block)
            self.assertIn(f'paths:      [".enact/state/restored-live-snapshots/{store}"]', block)
            self.assertIn('--snapshot-root .enact/state/restored-live-snapshots', block)
            self.assertIn('\\".enact/state/restored-live-snapshots\\"', block)
            self.assertNotIn("~/.cache/enact/snapshots", block)
            self.assertNotIn("$HOME/.cache/enact/snapshots", block)

    def test_legacy_v1_non_migration_hash_snapshot_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            store = tmp / "snaps" / "live-v1"
            _make_fake_pg_repo(repo)
            tpl_key = "b" * 64
            applied = [["posthog", "0001_initial"], ["surveys", "0001_initial"]]
            legacy_key = hashlib.sha256(b"legacy-v1-snapshot").hexdigest()
            legacy_meta = {
                "template_key": tpl_key,
                "routed_apps": _LMC.routed_apps(repo),
                "applied": applied,
                "applied_hashes": _LMC.build_pg_applied_hashes(repo, applied),
                "non_migration_hash": "0" * 64,  # simulates pre-seed-fingerprint v1 hash
            }
            _LMC.publish_generation(
                store,
                _LMC.PG_FORMAT_PREFIX,
                legacy_key,
                "pg15",
                {
                    "live-postgres.dump": b"PGDMP-legacy",
                    "live-migrations.json": json.dumps(legacy_meta, sort_keys=True).encode("utf-8"),
                },
            )
            self.assertIsNone(_LMC.select_pg_base(store, repo, tpl_key, "15"))

    def test_diagnose_snapshot_miss_distinguishes_missing_stale_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            store = tmp / "snaps" / "live-v1"
            _make_fake_pg_repo(repo)
            key = _LMC.compute_pg_key(repo, "c" * 64, "15")

            # Missing store
            self.assertEqual(
                _LMC.diagnose_snapshot_miss(store, _LMC.PG_FORMAT_PREFIX, key, _LMC.PG_REQUIRED_FILES, "pg15"),
                "missing",
            )

            # Stale: another key exists, expected key absent
            other_key = "d" * 64
            _LMC.publish_generation(
                store,
                _LMC.PG_FORMAT_PREFIX,
                other_key,
                "pg15",
                {"live-postgres.dump": b"PGDMP", "live-migrations.json": b"{}"},
            )
            self.assertEqual(
                _LMC.diagnose_snapshot_miss(store, _LMC.PG_FORMAT_PREFIX, key, _LMC.PG_REQUIRED_FILES, "pg15"),
                "stale",
            )

            # Corrupt: expected key exists but dump is tampered
            _, gen_dir = _publish_pg_snapshot(store, repo, "c" * 64)
            (gen_dir / "live-postgres.dump").write_bytes(b"CORRUPTED")
            self.assertEqual(
                _LMC.diagnose_snapshot_miss(store, _LMC.PG_FORMAT_PREFIX, key, _LMC.PG_REQUIRED_FILES, "pg15"),
                "corrupt",
            )

    def test_migrate_pg_emits_visible_fallback_on_missing_stale_and_corrupt(self) -> None:
        for case in ("missing", "stale", "corrupt"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo = tmp / "repo"
                snap_root = tmp / "snaps"
                _make_fake_pg_repo(repo)
                tpl_key = "e" * 64
                key = _LMC.compute_pg_key(repo, tpl_key, "15")
                if case == "stale":
                    _LMC.publish_generation(
                        snap_root / "live-v1",
                        _LMC.PG_FORMAT_PREFIX,
                        "f" * 64,
                        "pg15",
                        {"live-postgres.dump": b"PGDMP", "live-migrations.json": b"{}"},
                    )
                elif case == "corrupt":
                    _, gen_dir = _publish_pg_snapshot(snap_root / "live-v1", repo, tpl_key)
                    (gen_dir / "live-postgres.dump").write_bytes(b"TAMPERED")

                def fake_query(db: str, sql: str, **kw) -> str:
                    if "SHOW server_version_num" in sql:
                        return "150019"
                    if "pg_database" in sql or "pg_stat_activity" in sql:
                        return "0"
                    return ""

                def fake_runner(cmd, **kw) -> subprocess.CompletedProcess[str]:
                    argv = list(cmd)
                    if len(argv) >= 3 and "live_migrate_cache.py" in str(argv[1]):
                        sub = argv[2]
                        if sub == "pg-key":
                            return subprocess.CompletedProcess(argv, 0, stdout=f"{key}\n", stderr="")
                        if sub in ("pg-verify", "pg-base"):
                            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                        if sub == "routed-apps":
                            return subprocess.CompletedProcess(argv, 0, stdout="'surveys'\n", stderr="")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

                stderr_buf = io.StringIO()
                with contextlib.redirect_stderr(stderr_buf):
                    status = _LP.migrate_pg(
                        repo=repo,
                        snapshot_root=snap_root,
                        live_db="test_posthog_e2e_1",
                        template_key=tpl_key,
                        env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog", "GITHUB_ACTIONS": "true"},
                        live_db_is_base_clone=True,
                        runner=fake_runner,
                        query_fn=fake_query,
                    )
                self.assertEqual(status, "cold")
                self.assertIn(
                    f"live_posthog: snapshot miss (pg, {case}) — falling back to local migrations",
                    stderr_buf.getvalue(),
                )

    def test_migrate_ch_emits_visible_fallback_on_missing_and_corrupt(self) -> None:
        for case in ("missing", "corrupt"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo = tmp / "repo"
                snap_root = tmp / "snaps"
                _write(repo / "infra" / "clickhouse" / "config.xml", "<clickhouse/>\n")
                ch_key = _LMC.compute_ch_key(repo, "26.9.5.2")
                if case == "corrupt":
                    gen_dir = _LMC.publish_generation(
                        snap_root / "ch-v1",
                        _LMC.CH_FORMAT_PREFIX,
                        ch_key,
                        "ch26.9",
                        {
                            "ddl.json": b"{}",
                            "migrations.json": b"{}",
                            "seed_rows.json.gz": gzip.compress(b"{}"),
                        },
                    )
                    (gen_dir / "ddl.json").write_bytes(b"CORRUPT")

                def fake_runner(cmd, **kw) -> subprocess.CompletedProcess[str]:
                    argv = list(cmd)
                    if "SELECT version()" in argv:
                        return subprocess.CompletedProcess(argv, 0, stdout="26.9.5.2\n", stderr="")
                    if len(argv) >= 3 and "live_migrate_cache.py" in str(argv[1]):
                        sub = argv[2]
                        if sub == "ch-key":
                            return subprocess.CompletedProcess(argv, 0, stdout=f"{ch_key}\n", stderr="")
                        if sub == "ch-restore":
                            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="miss\n")
                        if sub == "ch-capture":
                            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

                stderr_buf = io.StringIO()
                with contextlib.redirect_stderr(stderr_buf):
                    status = _LP.migrate_ch(
                        repo=repo,
                        snapshot_root=snap_root,
                        ch_cmd=["clickhouse-client", "--port", "9000"],
                        ch_db="posthog_e2e_1",
                        live_worker="e2e_1",
                        logs_dir=tmp / "logs",
                        env={"CLICKHOUSE_HTTP_PORT": "8123", "KAFKA_HOSTS": "127.0.0.1:9092"},
                        runner=fake_runner,
                    )
                self.assertEqual(status, "cold")
                self.assertIn(
                    f"live_posthog: snapshot miss (ch, {case}) — falling back to local migrations",
                    stderr_buf.getvalue(),
                )

    def test_outer_live_pg_cache_key_covers_all_template_inputs_and_cache_pack_false(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        e2e_text = (_OVERLAY / ".enact" / "comp_e2e.cue").read_text(encoding="utf-8")

        def _extract_brace_block(text: str, label: str) -> str:
            start = text.find(f'"{label}":')
            assert start != -1, f"{label} block not found"
            open_idx = text.find("{", start)
            assert open_idx != -1
            depth = 0
            for idx in range(open_idx, len(text)):
                ch = text[idx]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return text[open_idx : idx + 1]
            raise AssertionError(f"unterminated block for {label}")

        # Both migration caches must have cache_pack: false under indexed_packs.
        for cache_id in ("live-pg-migrations", "live-ch-migrations"):
            block = _extract_brace_block(ci_text, cache_id)
            self.assertRegex(
                block,
                r"cache_pack:\s*false\b",
                f"{cache_id} must set cache_pack: false so indexed_packs does not drop it",
            )

        # Every SCHEMA_FILES and SCHEMA_GLOBS entry in template_inputs.py must appear in ci.cue's
        # _pgSeedKeyGlobs or live-pg-migrations.key so seed edits rotate producer & consumer keys.
        seed_m = re.search(r"_pgSeedKeyGlobs:\s*\[(.*?)\]", ci_text, re.S)
        assert seed_m, "_pgSeedKeyGlobs not found in .enact/ci.cue"
        live_pg_block = _extract_brace_block(ci_text, "live-pg-migrations")
        outer_patterns = set(re.findall(r'"((?:[^"\\]|\\.)*)"', seed_m.group(1))) | set(
            re.findall(r'"((?:[^"\\]|\\.)*)"', live_pg_block)
        )

        def _covered(entry: str) -> bool:
            if entry in outer_patterns:
                return True
            for pat in outer_patterns:
                if pat.endswith("/**") and entry.startswith(pat[:-2]):
                    return True
            return False

        missing = [e for e in (*_TI.SCHEMA_FILES, *_TI.SCHEMA_GLOBS) if not _covered(e)]
        self.assertEqual(
            missing,
            [],
            f"template_inputs.py entries missing from outer live-pg-migrations key in ci.cue: {missing}",
        )

        # The snapshots are taken from the template these two build, so both rotate the key.
        for script in ("build_test_db_template.sh", "restore_prior_test_db_template.py"):
            self.assertTrue((_SCRIPTS / script).is_file(), script)
            self.assertIn(f"showcase/scripts/{script}", outer_patterns)

        # e2e workspace_scope.include must contain .enact/env/py so outer hashFiles('.enact/env/py/enve.lock', ...)
        # matches between warm-cache-live-*-migrations and e2e:test shards.
        self.assertIn('".enact/env/py"', e2e_text)

    def test_py_and_e2e_enve_locks_match_pg_and_ch_versions(self) -> None:
        env_root = _OVERLAY / ".enact" / "env"
        py_lock = json.loads((env_root / "py" / "enve.lock").read_text(encoding="utf-8"))
        e2e_lock = json.loads((env_root / "e2e" / "enve.lock").read_text(encoding="utf-8"))

        def _extract_versions(lock_doc: dict, plat: str) -> tuple[str, str]:
            names = [c["hash_name"] for c in lock_doc["platforms"][plat]["closures"]]
            pg = next((re.search(r"-postgresql-(\d+)\.", n).group(1) for n in names if re.search(r"-postgresql-(\d+)\.", n)), "")
            ch = next((re.search(r"-clickhouse-(\d+\.\d+)\.", n).group(1) for n in names if re.search(r"-clickhouse-(\d+\.\d+)\.", n)), "")
            return pg, ch

        for plat in ("x86_64-linux", "aarch64-linux"):
            py_pg, py_ch = _extract_versions(py_lock, plat)
            e2e_pg, e2e_ch = _extract_versions(e2e_lock, plat)
            self.assertTrue(py_pg and py_ch, f"Missing PG/CH versions in py/enve.lock for {plat}")
            self.assertEqual((py_pg, py_ch), (e2e_pg, e2e_ch), f"PG/CH version drift between py and e2e on {plat}")

    def test_ch_seed_files_rotate_ch_key_and_oversized_seed_table_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            _write(repo / "uv.lock", '[[package]]\nname = "infi-clickhouse-orm"\nversion = "2.1.3"\n')
            _write(repo / "infra" / "clickhouse" / "config.xml", "<clickhouse/>\n")
            _write(repo / "posthog" / "clickhouse" / "migrations" / "0001_initial.py", "operations = []\n")
            _write(repo / "posthog" / "models" / "exchange_rate" / "historical.csv", "2020-01-01,EUR,0.89\n")

            k1 = _LMC.compute_ch_key(repo, "26.9.5.2")
            nm1 = _LMC.compute_ch_non_migration_hash(repo, "26.9.5.2")
            _write(repo / "posthog" / "models" / "exchange_rate" / "historical.csv", "2020-01-01,EUR,0.91\n")
            k2 = _LMC.compute_ch_key(repo, "26.9.5.2")
            nm2 = _LMC.compute_ch_non_migration_hash(repo, "26.9.5.2")
            self.assertNotEqual(k1, k2)
            self.assertNotEqual(nm1, nm2)

            orig_query = _LMC.ch_http_query
            orig_max = _LMC.MAX_SEED_TABLE_ROWS
            try:
                _LMC.MAX_SEED_TABLE_ROWS = 100

                def _fake_query(url, sql, **kw):
                    if "system.tables" in sql:
                        return json.dumps(
                            {
                                "data": [
                                    {
                                        "name": "exchange_rate",
                                        "engine": "ReplacingMergeTree",
                                        "create_table_query": "CREATE TABLE db.exchange_rate (x Int32) ENGINE=MergeTree ORDER BY x",
                                        "total_rows": 500,
                                    }
                                ]
                            }
                        ).encode("utf-8")
                    return b'{"package_name":"posthog.clickhouse.migrations","module_name":"0001_initial"}\n'

                _LMC.ch_http_query = _fake_query
                with self.assertRaisesRegex(RuntimeError, "exchange_rate.*500.*MAX_SEED_TABLE_ROWS"):
                    _LMC.capture_ch_snapshot(
                        Path(d) / "snaps",
                        repo,
                        k2,
                        "26.9.5.2",
                        "http://127.0.0.1:8123",
                        "db",
                        "wk_",
                        "127.0.0.1:9092",
                        "default",
                        "",
                    )
            finally:
                _LMC.ch_http_query = orig_query
                _LMC.MAX_SEED_TABLE_ROWS = orig_max

    def test_ch_schema_support_globs_cover_outer_key_e2e_scope_and_reject_stale_base_on_sql_edit(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        e2e_text = (_OVERLAY / ".enact" / "comp_e2e.cue").read_text(encoding="utf-8")
        start = ci_text.find('"live-ch-migrations":')
        assert start != -1
        open_idx = ci_text.find("{", start)
        depth = 0
        block = ""
        for idx in range(open_idx, len(ci_text)):
            if ci_text[idx] == "{":
                depth += 1
            elif ci_text[idx] == "}":
                depth -= 1
                if depth == 0:
                    block = ci_text[open_idx : idx + 1]
                    break
        outer_ch_patterns = set(re.findall(r'"((?:[^"\\]|\\.)*)"', block))
        missing_outer = [g for g in _LMC.CH_SCHEMA_SUPPORT_GLOBS if g not in outer_ch_patterns]
        self.assertEqual(missing_outer, [], f"CH_SCHEMA_SUPPORT_GLOBS missing from outer live-ch-migrations.key: {missing_outer}")

        e2e_includes = set(re.findall(r'"((?:[^"\\]|\\.)*)"', e2e_text))
        for g in _LMC.CH_SCHEMA_SUPPORT_GLOBS:
            if g.startswith("products/"):
                self.assertIn(g, e2e_includes, f"products CH key glob {g!r} missing from e2e.workspace_scope.include")

        # Editing posthog/models/event/sql.py must rotate exact CH key AND reject select_ch_base (stale base).
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snaps = tmp / "snaps"
            _write(repo / "uv.lock", '[[package]]\nname = "infi-clickhouse-orm"\nversion = "2.1.3"\n')
            _write(repo / "infra" / "clickhouse" / "config.xml", "<clickhouse/>\n")
            _write(repo / "posthog" / "clickhouse" / "migrations" / "0001_initial.py", "from posthog.models.event.sql import EVENTS_TABLE_SQL\noperations = []\n")
            _write(repo / "posthog" / "models" / "event" / "sql.py", "EVENTS_TABLE_SQL = 'CREATE TABLE events (x Int32) ENGINE=MergeTree ORDER BY x'\n")

            k1 = _LMC.compute_ch_key(repo, "26.9.5.2")
            nm1 = _LMC.compute_ch_non_migration_hash(repo, "26.9.5.2")
            applied = [["posthog.clickhouse.migrations", "0001_initial"]]
            _LMC.publish_generation(
                snaps / "ch-v1",
                _LMC.CH_FORMAT_PREFIX,
                k1,
                "ch26.9",
                {
                    "ddl.json": b'{"database_ddl":"","statements":[]}',
                    "migrations.json": json.dumps(
                        {
                            "ch_major_minor": "26.9",
                            "applied": applied,
                            "applied_hashes": _LMC.build_ch_applied_hashes(repo, applied),
                            "non_migration_hash": nm1,
                            "applied_jsonl": "",
                        }
                    ).encode("utf-8"),
                    "seed_rows.json.gz": gzip.compress(b"{}"),
                },
            )
            self.assertIsNotNone(_LMC.select_ch_base(snaps / "ch-v1", repo, "26.9.5.2"))

            # Edit column in posthog/models/event/sql.py -> key rotates and select_ch_base returns None!
            _write(repo / "posthog" / "models" / "event" / "sql.py", "EVENTS_TABLE_SQL = 'CREATE TABLE events (x Int32, y String) ENGINE=MergeTree ORDER BY x'\n")
            k2 = _LMC.compute_ch_key(repo, "26.9.5.2")
            self.assertNotEqual(k1, k2)
            self.assertIsNone(_LMC.select_ch_base(snaps / "ch-v1", repo, "26.9.5.2"))

        # When run inside an actual PostHog repo (or via POSTHOG_REPO_ROOT), AST-walk 2 levels deep
        # from all ClickHouse migrations and assert 0 missing direct or 2nd-level DDL imports.
        candidate_repo = Path(os.environ.get("POSTHOG_REPO_ROOT", ""))
        if not candidate_repo.is_dir():
            for cand in (Path.cwd(), _OVERLAY.parent.parent.parent):
                if (cand / "posthog" / "clickhouse" / "migrations").is_dir():
                    candidate_repo = cand
                    break
        if candidate_repo.is_dir() and (candidate_repo / "posthog" / "clickhouse" / "migrations").is_dir():
            import ast

            repo_root = candidate_repo.resolve()
            inner = {p.resolve() for p in list(_LMC.ch_migration_files(repo_root)) + list(_LMC.ch_seed_files(repo_root))}

            def _resolve_mod(name: str) -> Path | None:
                base = repo_root / Path(*name.split("."))
                for c in (base.with_suffix(".py"), base / "__init__.py"):
                    if c.is_file():
                        return c.resolve()
                return None

            def _imports_of(path: Path) -> set[Path]:
                out: set[str] = set()
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"))
                except (OSError, SyntaxError):
                    return set()
                pk = path.relative_to(repo_root).parent.parts
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        out |= {a.name for a in node.names}
                    elif isinstance(node, ast.ImportFrom):
                        base = (
                            ".".join(pk[: len(pk) - node.level + 1] + ((node.module,) if node.module else ()))
                            if node.level
                            else (node.module or "")
                        )
                        out.add(base)
                        out |= {f"{base}.{a.name}" for a in node.names}
                return {r for r in (_resolve_mod(n) for n in out) if r is not None}

            def _has_ddl(path: Path) -> bool:
                txt = path.read_text(encoding="utf-8", errors="ignore")
                return any(k in txt for k in ("CREATE TABLE", "CREATE MATERIALIZED", "ALTER TABLE", "INSERT INTO", "ENGINE", "SELECT"))

            migs = set(p.resolve() for p in _LMC.ch_migration_files(repo_root))
            d1 = set().union(*(_imports_of(p) for p in migs)) - migs
            d2 = set().union(*(_imports_of(p) for p in d1 if _has_ddl(p))) - d1 - migs
            missing_d1 = sorted(str(p.relative_to(repo_root)) for p in (d1 - inner))
            missing_d2_sql = sorted(
                str(p.relative_to(repo_root))
                for p in (d2 - inner)
                if _has_ddl(p) and ("sql" in p.name or "clickhouse" in str(p))
            )
            self.assertEqual(missing_d1, [], f"Direct CH migration imports missing from inner key: {missing_d1}")
            self.assertEqual(missing_d2_sql, [], f"2nd-level SQL imports missing from inner key: {missing_d2_sql}")


class ProductDbRoutingParserTests(unittest.TestCase):
    def test_routed_apps_handles_missing_empty_commented_incomplete_and_quoted_routes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            repo.mkdir()

            # Missing db_routing.yaml -> no routes.
            self.assertEqual(_LMC.routed_apps(repo), [])

            # Empty / comments-only / empty mapping / empty routes list -> no routes.
            for content in (
                "",
                "# routes:\n#   - app_label: stamphog\n#     database: stamphog\n",
                "{}\n",
                "routes: []\n",
            ):
                _write(repo / "products" / "db_routing.yaml", content)
                self.assertEqual(_LMC.routed_apps(repo), [], msg=f"unexpected routes for {content!r}")

            # Mix of unquoted, double-quoted, single-quoted, commented-out, duplicate, and incomplete entries.
            _write(
                repo / "products" / "db_routing.yaml",
                (
                    "routes:\n"
                    "  # - app_label: commented_out\n"
                    "  #   database: commented_out\n"
                    "  - app_label: stamphog\n"
                    "    database: stamphog\n"
                    '  - app_label: "visual_review"\n'
                    '    database: "visual_review"\n'
                    "  - app_label: 'ui_customization'\n"
                    "    database: 'ui_customization'\n"
                    "  - app_label: warehouse_sources_queue  # inline comment\n"
                    "    database: warehouse_sources_queue\n"
                    "  - app_label: stamphog\n"
                    "    database: stamphog\n"
                    "  - app_label: missing_db_only\n"
                    "  - database: missing_label_only\n"
                    "  - app_label: blank_db\n"
                    '    database: ""\n'
                    '  - app_label: ""\n'
                    "    database: blank_label\n"
                ),
            )
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                got = _LMC.routed_apps(repo)
            self.assertEqual(
                got,
                ["stamphog", "ui_customization", "visual_review", "warehouse_sources_queue"],
            )
            stderr_text = stderr_buf.getvalue()
            self.assertIn("missing_db_only", stderr_text)
            self.assertIn("missing_label_only", stderr_text)
            self.assertIn("blank_db", stderr_text)
            self.assertIn("blank_label", stderr_text)

            # CLI routed-apps prints single-quoted sorted SQL literals.
            stdout_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(io.StringIO()):
                rc = _LMC.main(["routed-apps", "--repo", str(repo)])
            self.assertEqual(rc, 0)
            self.assertEqual(
                stdout_buf.getvalue().strip(),
                "'stamphog','ui_customization','visual_review','warehouse_sources_queue'",
            )

    def test_routed_apps_rejects_invalid_labels_including_apostrophe_and_malformed_yaml(self) -> None:
        cases = [
            (
                "literal_apostrophe",
                'routes:\n  - app_label: "stamp\'hog"\n    database: stamphog\n',
            ),
            (
                "sql_injection_apostrophe",
                "routes:\n  - app_label: \"a'); DROP TABLE django_migrations; --\"\n    database: stamphog\n",
            ),
            (
                "uppercase_label",
                "routes:\n  - app_label: StampHog\n    database: stamphog\n",
            ),
            (
                "leading_digit_label",
                "routes:\n  - app_label: 1app\n    database: app\n",
            ),
            (
                "hyphen_label",
                "routes:\n  - app_label: stamp-hog\n    database: stamphog\n",
            ),
            (
                "newline_in_label",
                'routes:\n  - app_label: "stamp\\nhog"\n    database: stamphog\n',
            ),
            (
                "unparsable_yaml",
                "routes: [unterminated\n",
            ),
            (
                "top_level_list",
                "- app_label: stamphog\n  database: stamphog\n",
            ),
            (
                "top_level_scalar",
                '"not a mapping"\n',
            ),
            (
                "wrong_top_level_key",
                "apps:\n  - app_label: surveys\n    database: surveys\n",
            ),
            (
                "routes_null",
                "routes:\n",
            ),
            (
                "routes_not_a_list",
                'routes: "stamphog"\n',
            ),
            (
                "route_entry_not_mapping",
                "routes:\n  - stamphog\n",
            ),
            (
                "non_string_app_label",
                "routes:\n  - app_label: [stamphog]\n    database: stamphog\n",
            ),
            (
                "non_string_database",
                "routes:\n  - app_label: stamphog\n    database: 123\n",
            ),
            (
                "null_database_empty_value",
                "routes:\n  - app_label: stamphog\n    database:\n",
            ),
            (
                "null_database_explicit",
                "routes:\n  - app_label: stamphog\n    database: null\n",
            ),
            (
                "null_app_label_empty_value",
                "routes:\n  - app_label:\n    database: stamphog\n",
            ),
            (
                "null_app_label_explicit",
                "routes:\n  - app_label: null\n    database: stamphog\n",
            ),
        ]
        for name, content in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as d:
                repo = Path(d) / "repo"
                _write(repo / "products" / "db_routing.yaml", content)
                with self.assertRaises(ValueError):
                    _LMC.routed_apps(repo)

    def test_routed_apps_missing_pyyaml_errors_instead_of_returning_empty(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            _write(
                repo / "products" / "db_routing.yaml",
                "routes:\n  - app_label: stamphog\n    database: stamphog\n",
            )
            with mock.patch.dict(sys.modules, {"yaml": None}):
                with self.assertRaisesRegex(RuntimeError, "PyYAML is required"):
                    _LMC.routed_apps(repo)
                # Even when db_routing.yaml is absent, missing PyYAML fails loudly.
                (repo / "products" / "db_routing.yaml").unlink()
                with self.assertRaisesRegex(RuntimeError, "PyYAML is required"):
                    _LMC.routed_apps(repo)

    def test_malformed_routing_and_apostrophe_label_stop_live_clone_before_sql_and_migrate(self) -> None:
        for case, routing_text in (
            ("malformed_yaml", "routes: [unterminated\n"),
            ("apostrophe_label", 'routes:\n  - app_label: "stamp\'hog"\n    database: stamphog\n'),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo = tmp / "repo"
                snap_root = tmp / "snaps"
                _make_fake_pg_repo(repo)
                _write(repo / "products" / "db_routing.yaml", routing_text)

                executed_sql: list[str] = []
                executed_cmds: list[list[str]] = []

                def fake_query(db: str, sql: str, _sql=executed_sql, **kw) -> str:
                    _sql.append(sql)
                    if "SHOW server_version_num" in sql:
                        return "150019"
                    return ""

                def real_lmc_runner(cmd, _cmds=executed_cmds, **kw) -> subprocess.CompletedProcess[str]:
                    argv = list(cmd)
                    _cmds.append(argv)
                    if len(argv) >= 3 and "live_migrate_cache.py" in str(argv[1]):
                        res = subprocess.run(
                            argv,
                            cwd=kw.get("cwd"),
                            env=kw.get("env"),
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        if kw.get("check") and res.returncode != 0:
                            raise subprocess.CalledProcessError(
                                res.returncode, argv, output=res.stdout, stderr=res.stderr
                            )
                        return res
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

                with self.assertRaises(subprocess.CalledProcessError):
                    _LP.migrate_pg(
                        repo=repo,
                        snapshot_root=snap_root,
                        live_db="test_posthog_e2e_1",
                        template_key="a" * 64,
                        env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog"},
                        live_db_is_base_clone=True,
                        runner=real_lmc_runner,
                        query_fn=fake_query,
                    )

                self.assertFalse(any("DELETE FROM django_migrations" in s for s in executed_sql))
                self.assertFalse(any("manage.py" in " ".join(c) for c in executed_cmds))

        # Defense-in-depth at SQL interpolation site in live_posthog.py even if pg-key succeeded.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            snap_root = tmp / "snaps"
            _make_fake_pg_repo(repo)
            executed_sql = []

            def fake_query_sql(db: str, sql: str, **kw) -> str:
                executed_sql.append(sql)
                if "SHOW server_version_num" in sql:
                    return "150019"
                if "pg_database" in sql or "pg_stat_activity" in sql:
                    return "0"
                return ""

            def poisoned_routed_runner(cmd, **kw) -> subprocess.CompletedProcess[str]:
                argv = list(cmd)
                if len(argv) >= 3 and "live_migrate_cache.py" in str(argv[1]):
                    sub = argv[2]
                    if sub == "pg-key":
                        return subprocess.CompletedProcess(argv, 0, stdout="a" * 64 + "\n", stderr="")
                    if sub in ("pg-verify", "pg-base"):
                        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                    if sub == "routed-apps":
                        return subprocess.CompletedProcess(argv, 0, stdout="'stamp'hog'\n", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

            with self.assertRaisesRegex(ValueError, "Refusing invalid routed-apps SQL list"):
                _LP.migrate_pg(
                    repo=repo,
                    snapshot_root=snap_root,
                    live_db="test_posthog_e2e_1",
                    template_key="a" * 64,
                    env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "posthog", "GITHUB_ACTIONS": "true"},
                    live_db_is_base_clone=True,
                    runner=poisoned_routed_runner,
                    query_fn=fake_query_sql,
                )
            self.assertFalse(any("DELETE FROM django_migrations" in s for s in executed_sql))

    def test_second_migration_only_edit_after_removing_route_rotates_key_and_selects_new_base(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            store = tmp / "snaps" / "live-v1"
            _make_fake_pg_repo(repo)
            _write(
                repo / "products" / "db_routing.yaml",
                (
                    "routes:\n"
                    "  - app_label: stamphog\n"
                    "    database: stamphog\n"
                    "  - app_label: visual_review\n"
                    "    database: visual_review\n"
                ),
            )
            _write(repo / "products" / "stamphog" / "backend" / "migrations" / "0001_initial.py", "# sh1\n")
            _write(repo / "products" / "visual_review" / "backend" / "migrations" / "0001_initial.py", "# vr1\n")
            tpl_key = "b" * 64

            # Initial snapshot S1 with both stamphog and visual_review routed.
            k1, s1 = _publish_pg_snapshot(store, repo, tpl_key)
            self.assertEqual(_LMC.routed_apps(repo), ["stamphog", "visual_review"])

            # Edit 1: comment out stamphog in db_routing.yaml -> routed_apps drops stamphog,
            # key rotates, and old snapshot S1 is rejected as a base.
            _write(
                repo / "products" / "db_routing.yaml",
                (
                    "routes:\n"
                    "  # - app_label: stamphog\n"
                    "  #   database: stamphog\n"
                    "  - app_label: visual_review\n"
                    "    database: visual_review\n"
                ),
            )
            self.assertEqual(_LMC.routed_apps(repo), ["visual_review"])
            k2 = _LMC.compute_pg_key(repo, tpl_key, "15")
            self.assertNotEqual(k2, k1)
            self.assertIsNone(_LMC.select_pg_base(store, repo, tpl_key, "15"))

            # Publish new snapshot S2 reflecting the removed route.
            k2_pub, s2 = _publish_pg_snapshot(store, repo, tpl_key)
            self.assertEqual(k2_pub, k2)
            self.assertEqual(_LMC.select_pg_base(store, repo, tpl_key, "15"), s2)

            # Edit 2 (migration-only, db_routing.yaml untouched): add a second migration for stamphog.
            # Confirm routed_apps still excludes commented stamphog, key rotates again, and base stays S2 (not S1).
            _write(repo / "products" / "stamphog" / "backend" / "migrations" / "0002_add_field.py", "# sh2\n")
            self.assertEqual(_LMC.routed_apps(repo), ["visual_review"])
            k3 = _LMC.compute_pg_key(repo, tpl_key, "15")
            self.assertNotEqual(k3, k2)
            self.assertNotEqual(k3, k1)
            self.assertEqual(_LMC.select_pg_base(store, repo, tpl_key, "15"), s2)

    def test_live_pg_callers_invoke_uv_run_python_for_pyyaml(self) -> None:
        live_sh = (_OVERLAY / "showcase" / "scripts" / "live_posthog.sh").read_text(encoding="utf-8")
        self.assertIn('uv run --no-sync python "$_LIVE_POSTHOG_PY" migrate-pg', live_sh)
        ci_cue = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        self.assertIn(
            '"uv run --no-sync python .enact/e2e/live_posthog.py seed-snapshots --snapshot-root .enact/state/restored-live-snapshots --only pg"',
            ci_cue,
        )
        warm_yml = (_OVERLAY / ".github" / "workflows" / "enact-warm.yml").read_text(encoding="utf-8")
        self.assertIn(
            "uv run --no-sync python .enact/e2e/live_posthog.py seed-snapshots --snapshot-root .enact/state/restored-live-snapshots --only pg",
            warm_yml,
        )


if __name__ == "__main__":
    unittest.main()

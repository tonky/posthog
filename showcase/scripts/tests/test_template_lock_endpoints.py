"""Tests for per-endpoint Postgres lock identity and publish.lock (fd 8) dump guard in template_lock.sh."""

from __future__ import annotations

import os
import sys
import time
import shutil
import hashlib
import tempfile
import subprocess
from pathlib import Path

import unittest

_SCRIPTS = Path(__file__).resolve().parents[1]
TEMPLATE_KEY = "a" * 64
GEN_NAME = "v3.abc12345"
PG_VERSION_NUM = "150007"
TIMEOUT_SECONDS = 10.0


def _write_file_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | 0o755)


def _install_toolchain(bin_dir: Path, log_dir: Path) -> None:
    """Install a real fcntl.flock-backed `flock` CLI (with lock-event logging) and minimal pg stubs."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    # Real kernel flock via fcntl.flock on the inherited fd, plus optional event logging
    # so tests can verify lock order (fd 9 -> fd 8) and ensure no duplicate fd on publish.lock.
    _write_file_exec(
        bin_dir / "flock",
        f"""#!{sys.executable}
import fcntl
import os
import sys
import time

args = sys.argv[1:]
mode = fcntl.LOCK_EX
mode_name = "x"
nonblock = False
fd = None
for a in args:
    if a == "-s":
        mode = fcntl.LOCK_SH
        mode_name = "s"
    elif a == "-x":
        mode = fcntl.LOCK_EX
        mode_name = "x"
    elif a == "-u":
        mode = fcntl.LOCK_UN
        mode_name = "u"
    elif a == "-n":
        nonblock = True
    else:
        fd = int(a)

if fd is None:
    sys.stderr.write(f"flock shim: missing fd in {{args}}\\n")
    sys.exit(2)

if nonblock and mode != fcntl.LOCK_UN:
    mode |= fcntl.LOCK_NB

def fd_path(fd_num):
    proc_link = f"/proc/self/fd/{{fd_num}}"
    if os.path.exists(proc_link):
        try:
            return os.readlink(proc_link)
        except OSError:
            pass
    # macOS fallback: F_GETPATH (50) returns the resolved path for an open fd.
    try:
        raw = fcntl.fcntl(fd_num, 50, b"\\x00" * 1024)
        return raw.split(b"\\x00", 1)[0].decode("utf-8", "replace")
    except OSError:
        return f"fd:{{fd_num}}"

path = fd_path(fd)
caller = os.environ.get("TEST_CALLER_ID", "unknown")
log_file = os.environ.get("TEST_FLOCK_LOG", "")

fcntl.flock(fd, mode)
if log_file:
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(f"{{time.monotonic():.6f}} {{caller}} fd={{fd}} mode={{mode_name}} path={{path}}\\n")
""",
    )

    _write_file_exec(
        bin_dir / "psql",
        f"""#!/usr/bin/env bash
set -euo pipefail
sql=""
for arg in "$@"; do
    sql="$arg"
done
case "$sql" in
    *"SHOW server_version_num"*)
        echo "{PG_VERSION_NUM}"
        ;;
    *"shobj_description"*)
        if [ "${{TEST_TEMPLATE_READY:-1}}" = "1" ]; then
            echo "2"
        else
            echo "0"
        fi
        ;;
    *"to_regclass"*)
        if [ "${{TEST_TEMPLATE_READY:-1}}" = "1" ]; then
            echo "t"
        else
            echo "f"
        fi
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

    _write_file_exec(
        bin_dir / "sqlx",
        "#!/usr/bin/env bash\nexit 0\n",
    )

    if shutil.which("sha256sum") is None:
        _write_file_exec(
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
    _install_toolchain(bin_dir, log_dir)
    return repo, snap_root, bin_dir, log_dir


def _seed_snapshot(snap_root: Path, key: str = TEMPLATE_KEY) -> Path:
    key_dir = snap_root / "v3" / key
    gen_dir = key_dir / GEN_NAME
    gen_dir.mkdir(parents=True, exist_ok=True)
    for name in ("postgres.dump", "persons.dump", "migrations.json"):
        (gen_dir / name).write_bytes(b"stub\n")
    digest = hashlib.sha256(b"stub\n").hexdigest()
    (gen_dir / "manifest").write_text(
        f"enact-test-template-v3:{key} pg15\n"
        f"{digest}  postgres.dump\n"
        f"{digest}  persons.dump\n"
        f"{digest}  migrations.json\n",
        encoding="utf-8",
    )
    (key_dir / "current-v3").write_text(f"{GEN_NAME}\n", encoding="utf-8")
    return key_dir


def _wait_for(predicate, *, timeout: float = TIMEOUT_SECONDS, desc: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {desc} after {timeout}s")


def _base_env(bin_dir: Path, snap_root: Path, log_dir: Path, caller_id: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("ENACT_TEST_DB_LOCK", None)
    env.pop("ENACT_PROTECTED_SNAPSHOT_DIR", None)
    env.pop("ENACT_STRICT_PROTECTED_REHYDRATE", None)
    env.pop("PGHOST", None)
    env.pop("PGPORT", None)
    env.pop("PGUSER", None)
    env.pop("CLICKHOUSE_TCP_PORT", None)
    env.pop("CLICKHOUSE_HOST", None)
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "ENACT_TEMPLATE_SNAPSHOT_DIR": str(snap_root),
            "SNAPSHOT_ROOT": str(snap_root),
            "PGUSER": "posthog",
            "TEST_CALLER_ID": caller_id,
            "TEST_FLOCK_LOG": str(log_dir / "flock.log"),
            "TEST_EVENT_LOG": str(log_dir / "events.log"),
        }
    )
    return env


def _spawn_caller(
    repo: Path,
    env: dict[str, str],
    body: str,
) -> subprocess.Popen[str]:
    script = f"""
set -euo pipefail
source showcase/scripts/test_databases.sh
source showcase/scripts/template_lock.sh
current_template_key() {{ printf '%s\\n' '{TEMPLATE_KEY}'; }}
wait_templates_free() {{ return 0; }}
sync_sqlx_migrations() {{ return 0; }}
{body}
"""
    return subprocess.Popen(
        ["bash", "-c", script],
        cwd=str(repo),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _read_flock_events(log_dir: Path, caller_id: str) -> list[tuple[int, str, str]]:
    log_path = log_dir / "flock.log"
    if not log_path.is_file():
        return []
    out: list[tuple[int, str, str]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        parts = line.split(" ", 4)
        if len(parts) < 5 or parts[1] != caller_id:
            continue
        fd = int(parts[2].split("=", 1)[1])
        mode = parts[3].split("=", 1)[1]
        path = parts[4].split("=", 1)[1]
        out.append((fd, mode, path))
    return out


def _cleanup_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=TIMEOUT_SECONDS)
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()


class TemplateLockEndpointsTest(unittest.TestCase):
    def test_lock_path_canonicalization_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)

            def resolve(extra: dict[str, str]) -> str:
                env = _base_env(bin_dir, snap_root, log_dir, "resolve")
                env.pop("PGUSER", None)
                env.update(extra)
                proc = subprocess.run(
                    [
                        "bash",
                        "-c",
                        "set -euo pipefail; source showcase/scripts/test_databases.sh; "
                        "source showcase/scripts/template_lock.sh; test_db_lock_path",
                    ],
                    cwd=str(repo),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=TIMEOUT_SECONDS,
                )
                return proc.stdout.strip()

            expected_default = ".enact/state/test-databases/pg-127.0.0.1-5432.lock"
            self.assertEqual(resolve({}), expected_default)
            self.assertEqual(resolve({"PGHOST": "", "PGPORT": ""}), expected_default)
            self.assertEqual(resolve({"PGHOST": "localhost", "PGPORT": "5432"}), expected_default)
            self.assertEqual(resolve({"PGHOST": "LOCALHOST", "PGPORT": "5432"}), expected_default)
            self.assertEqual(
                resolve(
                    {
                        "PGHOST": "127.0.0.1",
                        "PGPORT": "5432",
                        "PGUSER": "alice",
                        "CLICKHOUSE_TCP_PORT": "9001",
                    }
                ),
                expected_default,
            )
            self.assertEqual(
                resolve(
                    {
                        "PGHOST": "localhost",
                        "PGPORT": "5432",
                        "PGUSER": "bob",
                        "CLICKHOUSE_TCP_PORT": "9002",
                    }
                ),
                expected_default,
            )
            self.assertEqual(
                resolve({"PGHOST": "127.0.0.1", "PGPORT": "5433"}),
                ".enact/state/test-databases/pg-127.0.0.1-5433.lock",
            )
            self.assertEqual(
                resolve({"PGHOST": "/var/run/postgresql", "PGPORT": "5432"}),
                ".enact/state/test-databases/pg-_var_run_postgresql-5432.lock",
            )
            self.assertEqual(
                resolve({"ENACT_TEST_DB_LOCK": "/custom/path/override.lock", "PGPORT": "5433"}),
                "/custom/path/override.lock",
            )
            self.assertEqual(
                resolve({"ENACT_TEST_DB_LOCK": "", "PGHOST": "127.0.0.1", "PGPORT": "5434"}),
                ".enact/state/test-databases/pg-127.0.0.1-5434.lock",
            )

    def test_distinct_pg_endpoints_run_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            a_in = tmp / "a_entered"
            b_in = tmp / "b_entered"

            def barrier_body(me: Path, other: Path, tag: str) -> str:
                return f"""
cb() {{
    : > "{me}"
    deadline=$((SECONDS + 8))
    while [ ! -f "{other}" ]; do
        [ "$SECONDS" -lt "$deadline" ] || exit 99
        sleep 0.02
    done
    echo "ok:{tag}"
}}
with_templates cb
"""

            env_a = _base_env(bin_dir, snap_root, log_dir, "A")
            env_a.update({"PGHOST": "127.0.0.1", "PGPORT": "5432", "TEST_TEMPLATE_READY": "1"})
            env_b = _base_env(bin_dir, snap_root, log_dir, "B")
            env_b.update({"PGHOST": "127.0.0.1", "PGPORT": "5433", "TEST_TEMPLATE_READY": "1"})

            proc_a = _spawn_caller(repo, env_a, barrier_body(a_in, b_in, "A"))
            proc_b = _spawn_caller(repo, env_b, barrier_body(b_in, a_in, "B"))
            out_a, err_a = proc_a.communicate(timeout=TIMEOUT_SECONDS)
            out_b, err_b = proc_b.communicate(timeout=TIMEOUT_SECONDS)

            self.assertEqual(proc_a.returncode, 0, f"A stderr: {err_a}")
            self.assertEqual(proc_b.returncode, 0, f"B stderr: {err_b}")
            self.assertEqual(out_a, "ok:A\n")
            self.assertEqual(out_b, "ok:B\n")

    def _assert_serialized(
        self,
        repo: Path,
        tmp: Path,
        env_a: dict[str, str],
        env_b: dict[str, str],
        log_dir: Path,
    ) -> None:
        a_in = tmp / "a_entered"
        a_rel = tmp / "a_release"
        b_in = tmp / "b_entered"
        events = log_dir / "events.log"

        body_a = f"""
cb_a() {{
    echo "enter:A" >> "{events}"
    : > "{a_in}"
    deadline=$((SECONDS + 8))
    while [ ! -f "{a_rel}" ]; do
        [ "$SECONDS" -lt "$deadline" ] || exit 99
        sleep 0.02
    done
    echo "exit:A" >> "{events}"
}}
with_templates cb_a
"""
        body_b = f"""
cb_b() {{
    echo "enter:B" >> "{events}"
    : > "{b_in}"
    echo "exit:B" >> "{events}"
}}
with_templates cb_b
"""
        proc_a = _spawn_caller(repo, env_a, body_a)
        try:
            _wait_for(a_in.exists, desc="caller A to enter with_templates")
            proc_b = _spawn_caller(repo, env_b, body_b)
            try:
                # Confirm B remains blocked while A holds the lock.
                time.sleep(0.3)
                self.assertFalse(b_in.exists(), "caller B entered while caller A held the lock")
                self.assertIsNone(proc_b.poll(), "caller B exited while caller A held the lock")
                a_rel.touch()
                out_a, err_a = proc_a.communicate(timeout=TIMEOUT_SECONDS)
                out_b, err_b = proc_b.communicate(timeout=TIMEOUT_SECONDS)
                self.assertEqual(proc_a.returncode, 0, f"A stderr: {err_a}")
                self.assertEqual(proc_b.returncode, 0, f"B stderr: {err_b}")
                self.assertEqual(out_a, "")
                self.assertEqual(out_b, "")
            finally:
                _cleanup_proc(proc_b)
        finally:
            _cleanup_proc(proc_a)

        self.assertEqual(
            events.read_text(encoding="utf-8").splitlines(),
            ["enter:A", "exit:A", "enter:B", "exit:B"],
        )

    def test_same_pg_endpoint_serializes_across_user_ch_and_host_aliases(self) -> None:
        cases = [
            (
                "localhost_diff_user_and_ch",
                {"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "user1", "CLICKHOUSE_TCP_PORT": "9001"},
                {"PGHOST": "localhost", "PGPORT": "5432", "PGUSER": "user2", "CLICKHOUSE_TCP_PORT": "9002"},
            ),
            (
                "empty_host_alias",
                {"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "user1", "CLICKHOUSE_TCP_PORT": "9001"},
                {"PGHOST": "", "PGPORT": "5432", "PGUSER": "user3"},
            ),
        ]
        for label, extra_a, extra_b in cases:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as d:
                    tmp = Path(d)
                    repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
                    env_a = _base_env(bin_dir, snap_root, log_dir, "A")
                    env_a.update(extra_a)
                    env_a["TEST_TEMPLATE_READY"] = "1"
                    env_b = _base_env(bin_dir, snap_root, log_dir, "B")
                    env_b.update(extra_b)
                    env_b["TEST_TEMPLATE_READY"] = "1"
                    self._assert_serialized(repo, tmp, env_a, env_b, log_dir)

    def test_explicit_enact_test_db_lock_override_serializes_distinct_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            custom_lock = tmp / "custom" / "explicit.lock"
            env_a = _base_env(bin_dir, snap_root, log_dir, "A")
            env_a.update(
                {
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                    "ENACT_TEST_DB_LOCK": str(custom_lock),
                    "TEST_TEMPLATE_READY": "1",
                }
            )
            env_b = _base_env(bin_dir, snap_root, log_dir, "B")
            env_b.update(
                {
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5433",
                    "ENACT_TEST_DB_LOCK": str(custom_lock),
                    "TEST_TEMPLATE_READY": "1",
                }
            )
            self._assert_serialized(repo, tmp, env_a, env_b, log_dir)
            self.assertTrue(custom_lock.is_file())
            ev_a = _read_flock_events(log_dir, "A")
            ev_b = _read_flock_events(log_dir, "B")
            self.assertTrue(ev_a and ev_a[0][0] == 9 and ev_a[0][2].endswith("explicit.lock"))
            self.assertTrue(ev_b and ev_b[0][0] == 9 and ev_b[0][2].endswith("explicit.lock"))

    def test_dump_snapshots_serializes_with_restore_on_publish_lock_and_orders_fd9_before_fd8(self) -> None:
        for dump_first in (True, False):
            with self.subTest(dump_first=dump_first):
                with tempfile.TemporaryDirectory() as d:
                    tmp = Path(d)
                    repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
                    _seed_snapshot(snap_root)
                    first_in = tmp / "first_entered"
                    first_rel = tmp / "first_release"
                    second_in = tmp / "second_entered"
                    events = log_dir / "events.log"

                    env_dump = _base_env(bin_dir, snap_root, log_dir, "DUMP")
                    env_dump.update({"PGHOST": "127.0.0.1", "PGPORT": "5432", "TEST_TEMPLATE_READY": "1"})
                    env_restore = _base_env(bin_dir, snap_root, log_dir, "RESTORE")
                    env_restore.update({"PGHOST": "127.0.0.1", "PGPORT": "5433", "TEST_TEMPLATE_READY": "0"})

                    def make_dump_body(tag: str, marker: Path, release: Path | None) -> str:
                        wait = ""
                        if release is not None:
                            wait = (
                                f'deadline=$((SECONDS + 8)); '
                                f'while [ ! -f "{release}" ]; do [ "$SECONDS" -lt "$deadline" ] || exit 99; sleep 0.02; done'
                            )
                        return f"""
dump_snapshots() {{
    echo "enter:{tag}" >> "{events}"
    : > "{marker}"
    {wait}
    echo "exit:{tag}" >> "{events}"
}}
with_templates dump_snapshots
"""

                    def make_restore_body(tag: str, marker: Path, release: Path | None) -> str:
                        wait = ""
                        if release is not None:
                            wait = (
                                f'deadline=$((SECONDS + 8)); '
                                f'while [ ! -f "{release}" ]; do [ "$SECONDS" -lt "$deadline" ] || exit 99; sleep 0.02; done'
                            )
                        return f"""
restore_from_snapshots() {{
    echo "enter:{tag}" >> "{events}"
    : > "{marker}"
    {wait}
    echo "exit:{tag}" >> "{events}"
}}
noop_cb() {{ return 0; }}
with_templates noop_cb
"""

                    if dump_first:
                        p1 = _spawn_caller(repo, env_dump, make_dump_body("DUMP", first_in, first_rel))
                        p2_env, p2_body = env_restore, make_restore_body("RESTORE", second_in, None)
                        expected = ["enter:DUMP", "exit:DUMP", "enter:RESTORE", "exit:RESTORE"]
                    else:
                        p1 = _spawn_caller(repo, env_restore, make_restore_body("RESTORE", first_in, first_rel))
                        p2_env, p2_body = env_dump, make_dump_body("DUMP", second_in, None)
                        expected = ["enter:RESTORE", "exit:RESTORE", "enter:DUMP", "exit:DUMP"]

                    try:
                        _wait_for(first_in.exists, desc="first caller to enter critical section")
                        p2 = _spawn_caller(repo, p2_env, p2_body)
                        try:
                            time.sleep(0.3)
                            self.assertFalse(
                                second_in.exists(),
                                "second caller bypassed publish.lock while first held it",
                            )
                            self.assertIsNone(p2.poll())
                            first_rel.touch()
                            _, err1 = p1.communicate(timeout=TIMEOUT_SECONDS)
                            _, err2 = p2.communicate(timeout=TIMEOUT_SECONDS)
                            self.assertEqual(p1.returncode, 0, f"p1 stderr: {err1}")
                            self.assertEqual(p2.returncode, 0, f"p2 stderr: {err2}")
                        finally:
                            _cleanup_proc(p2)
                    finally:
                        _cleanup_proc(p1)

                    self.assertEqual(events.read_text(encoding="utf-8").splitlines(), expected)

                    for caller, expected_port in (("DUMP", "5432"), ("RESTORE", "5433")):
                        fl = _read_flock_events(log_dir, caller)
                        self.assertGreaterEqual(len(fl), 2, f"{caller} flock events: {fl}")
                        self.assertEqual(fl[0][0], 9, f"{caller} did not acquire fd 9 first: {fl}")
                        self.assertIn(f"pg-127.0.0.1-{expected_port}.lock", fl[0][2])
                        self.assertEqual(fl[1][0], 8, f"{caller} did not acquire fd 8 second: {fl}")
                        self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fl[1][2])
                        fds = [fd for fd, _, _ in fl]
                        # Ensure fd 9 is never acquired after fd 8.
                        first_8 = fds.index(8)
                        self.assertNotIn(9, fds[first_8:], f"{caller} violated fd 9 -> fd 8 order: {fl}")

    def test_cold_build_calling_dump_snapshots_does_not_self_deadlock(self) -> None:
        for callback in ("noop_cb", "dump_snapshots"):
            with self.subTest(callback=callback):
                with tempfile.TemporaryDirectory() as d:
                    tmp = Path(d)
                    repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
                    events = log_dir / "events.log"
                    env = _base_env(bin_dir, snap_root, log_dir, "COLD")
                    env.update({"PGHOST": "127.0.0.1", "PGPORT": "5432", "TEST_TEMPLATE_READY": "0"})

                    body = f"""
seed_snapshot_from_artifact() {{ return 1; }}
seed_snapshot_from_verified_sibling() {{ return 1; }}
rehydrate_from_protected_snapshots() {{ return 1; }}
dump_snapshots() {{
    echo "dump_snapshots_called" >> "{events}"
}}
bootstrap_templates() {{
    echo "bootstrap_started" >> "{events}"
    dump_snapshots
    echo "bootstrap_finished" >> "{events}"
}}
noop_cb() {{
    echo "noop_cb_called" >> "{events}"
}}
with_templates {callback}
"""
                    proc = _spawn_caller(repo, env, body)
                    _, err = proc.communicate(timeout=TIMEOUT_SECONDS)
                    self.assertEqual(proc.returncode, 0, f"stderr: {err}")

                    ev_lines = events.read_text(encoding="utf-8").splitlines()
                    if callback == "noop_cb":
                        self.assertEqual(
                            ev_lines,
                            ["bootstrap_started", "dump_snapshots_called", "bootstrap_finished", "noop_cb_called"],
                        )
                    else:
                        self.assertEqual(
                            ev_lines,
                            ["bootstrap_started", "dump_snapshots_called", "bootstrap_finished", "dump_snapshots_called"],
                        )

                    fl = _read_flock_events(log_dir, "COLD")
                    # Strictly fd 9 first, then fd 8 (shared miss -> unlock -> exclusive),
                    # and NEVER a second exclusive fd 8 open on publish.lock.
                    self.assertEqual(fl[0][0], 9)
                    fd8_ex_events = [e for e in fl if e[0] == 8 and e[1] == "x"]
                    self.assertEqual(
                        len(fd8_ex_events),
                        1,
                        f"expected exactly one exclusive fd 8 acquisition (no re-open/self-deadlock): {fl}",
                    )
                    self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fd8_ex_events[0][2])

    def test_test_db_lock_path_has_single_definition_in_test_databases_sh(self) -> None:
        db_text = (_SCRIPTS / "test_databases.sh").read_text(encoding="utf-8")
        lock_text = (_SCRIPTS / "template_lock.sh").read_text(encoding="utf-8")
        self.assertIn("test_db_lock_path() {", db_text)
        self.assertNotIn("test_db_lock_path() {", lock_text)
        self.assertNotIn("_lock_key_segment() {", lock_text)
        self.assertIn("template_key_lock_path() {", db_text)
        self.assertNotIn("template_key_lock_path() {", lock_text)

    def test_standalone_snapshot_and_restore_use_same_lock_file_as_with_templates(self) -> None:
        cases = [
            ("default_localhost", {"PGHOST": "localhost", "PGPORT": "5432"}, "pg-127.0.0.1-5432.lock"),
            ("port_5433", {"PGHOST": "127.0.0.1", "PGPORT": "5433"}, "pg-127.0.0.1-5433.lock"),
            ("explicit_override", {"PGHOST": "127.0.0.1", "PGPORT": "5434"}, "override.lock"),
        ]
        for label, extra, expected_suffix in cases:
            for subcmd in ("snapshot", "restore"):
                with self.subTest(label=label, subcmd=subcmd):
                    with tempfile.TemporaryDirectory() as d:
                        tmp = Path(d)
                        repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
                        _seed_snapshot(snap_root)
                        (repo / "showcase" / "scripts" / "template_inputs.py").write_text(
                            f"""#!/usr/bin/env python3
import json, sys
sub = sys.argv[1]
if sub == "key":
    print("{TEMPLATE_KEY}")
elif sub == "migrations":
    print(json.dumps({{"format": 2, "seed_fingerprint": "s", "migrations": {{}}}}))
else:
    sys.exit(1)
""",
                            encoding="utf-8",
                        )
                        _write_file_exec(
                            bin_dir / "pg_dump",
                            """#!/usr/bin/env bash
set -euo pipefail
out=""
while [ "$#" -gt 0 ]; do
    if [ "$1" = "-f" ]; then
        out="$2"
        shift 2
    else
        shift
    fi
done
printf 'stub\\n' > "$out"
""",
                        )
                        _write_file_exec(bin_dir / "pg_restore", "#!/usr/bin/env bash\nexit 0\n")

                        env = _base_env(bin_dir, snap_root, log_dir, f"CLI_{subcmd}")
                        env.update(extra)
                        env["TEST_TEMPLATE_READY"] = "1"
                        if label == "explicit_override":
                            env["ENACT_TEST_DB_LOCK"] = str(tmp / "override.lock")

                        proc = subprocess.run(
                            ["bash", "showcase/scripts/test_databases.sh", subcmd],
                            cwd=str(repo),
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=TIMEOUT_SECONDS,
                        )
                        self.assertEqual(proc.returncode, 0, f"{subcmd} stderr: {proc.stderr}")

                        fl = _read_flock_events(log_dir, f"CLI_{subcmd}")
                        self.assertTrue(fl and fl[0][0] == 9, f"expected fd 9 lock first, got: {fl}")
                        self.assertTrue(
                            fl[0][2].endswith(expected_suffix),
                            f"expected lock ending with {expected_suffix}, got {fl[0][2]}",
                        )

                        # Confirm standalone resolver matches with_templates() lock path verbatim.
                        resolve_env = dict(env)
                        resolve_env["TEST_CALLER_ID"] = f"WT_{subcmd}"
                        wt = subprocess.run(
                            [
                                "bash",
                                "-c",
                                "set -euo pipefail; source showcase/scripts/test_databases.sh; "
                                "source showcase/scripts/template_lock.sh; test_db_lock_path",
                            ],
                            cwd=str(repo),
                            env=resolve_env,
                            capture_output=True,
                            text=True,
                            check=True,
                            timeout=TIMEOUT_SECONDS,
                        )
                        wt_lock = wt.stdout.strip()
                        self.assertEqual(Path(fl[0][2]).name, Path(wt_lock).name)
                        if Path(wt_lock).is_absolute():
                            self.assertEqual(os.path.realpath(fl[0][2]), os.path.realpath(wt_lock))

                        expected_mode = "x" if subcmd == "snapshot" else "s"
                        self.assertGreaterEqual(len(fl), 2, f"expected fd 9 and fd 8 locks, got: {fl}")
                        self.assertEqual(fl[1][0], 8, f"expected fd 8 lock second, got: {fl}")
                        self.assertEqual(fl[1][1], expected_mode, f"expected mode {expected_mode}, got: {fl}")
                        self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fl[1][2])

    def test_standalone_snapshot_waits_for_shared_publish_lock_and_restore_shares_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, snap_root, bin_dir, log_dir = _setup_repo(tmp)
            _seed_snapshot(snap_root)
            (repo / "showcase" / "scripts" / "template_inputs.py").write_text(
                f"""#!/usr/bin/env python3
import json, sys
sub = sys.argv[1]
if sub == "key":
    print("{TEMPLATE_KEY}")
elif sub == "migrations":
    print(json.dumps({{"format": 2, "seed_fingerprint": "s", "migrations": {{}}}}))
else:
    sys.exit(1)
""",
                encoding="utf-8",
            )
            dump_marker = tmp / "dump_started"
            _write_file_exec(
                bin_dir / "pg_dump",
                f"""#!/usr/bin/env bash
set -euo pipefail
: > "{dump_marker}"
out=""
while [ "$#" -gt 0 ]; do
    if [ "$1" = "-f" ]; then out="$2"; shift 2; else shift; fi
done
printf 'stub\\n' > "$out"
""",
            )
            _write_file_exec(bin_dir / "pg_restore", "#!/usr/bin/env bash\nexit 0\n")

            key_lock = snap_root / "locks" / "v3" / TEMPLATE_KEY / "publish.lock"
            key_lock.parent.mkdir(parents=True, exist_ok=True)
            holder_in = tmp / "holder_locked"
            holder_rel = tmp / "holder_release"
            holder_env = _base_env(bin_dir, snap_root, log_dir, "HOLDER")
            holder = subprocess.Popen(
                [
                    "bash",
                    "-c",
                    f"""
set -euo pipefail
exec 8>>"{key_lock}"
flock -s 8
: > "{holder_in}"
deadline=$((SECONDS + 8))
while [ ! -f "{holder_rel}" ]; do
    [ "$SECONDS" -lt "$deadline" ] || exit 99
    sleep 0.02
done
""",
                ],
                cwd=str(repo),
                env=holder_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                _wait_for(holder_in.exists, desc="holder to acquire shared publish.lock")

                # Standalone restore takes -s and runs immediately alongside another -s holder.
                restore_env = _base_env(bin_dir, snap_root, log_dir, "CLI_RESTORE_SHARED")
                restore_env.update({"PGHOST": "127.0.0.1", "PGPORT": "5433", "TEST_TEMPLATE_READY": "1"})
                restore_proc = subprocess.run(
                    ["bash", "showcase/scripts/test_databases.sh", "restore"],
                    cwd=str(repo),
                    env=restore_env,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
                self.assertEqual(restore_proc.returncode, 0, f"restore stderr: {restore_proc.stderr}")
                fl_r = _read_flock_events(log_dir, "CLI_RESTORE_SHARED")
                self.assertGreaterEqual(len(fl_r), 2)
                self.assertEqual((fl_r[0][0], fl_r[1][0], fl_r[1][1]), (9, 8, "s"))
                self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fl_r[1][2])

                # Standalone snapshot takes -x and must wait until holder releases -s.
                snap_env = _base_env(bin_dir, snap_root, log_dir, "CLI_SNAP_WAIT")
                snap_env.update({"PGHOST": "127.0.0.1", "PGPORT": "5434", "TEST_TEMPLATE_READY": "1"})
                snap_proc = subprocess.Popen(
                    ["bash", "showcase/scripts/test_databases.sh", "snapshot"],
                    cwd=str(repo),
                    env=snap_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    time.sleep(0.3)
                    self.assertIsNone(snap_proc.poll(), "snapshot bypassed shared publish.lock")
                    self.assertFalse(dump_marker.exists(), "pg_dump ran while shared publish.lock was held")
                    holder_rel.touch()
                    _, snap_err = snap_proc.communicate(timeout=TIMEOUT_SECONDS)
                    _, holder_err = holder.communicate(timeout=TIMEOUT_SECONDS)
                    self.assertEqual(snap_proc.returncode, 0, f"snapshot stderr: {snap_err}")
                    self.assertEqual(holder.returncode, 0, f"holder stderr: {holder_err}")
                    self.assertTrue(dump_marker.exists())
                finally:
                    _cleanup_proc(snap_proc)

                fl_s = _read_flock_events(log_dir, "CLI_SNAP_WAIT")
                self.assertGreaterEqual(len(fl_s), 2)
                self.assertEqual((fl_s[0][0], fl_s[1][0], fl_s[1][1]), (9, 8, "x"))
                self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fl_s[1][2])
            finally:
                holder_rel.touch()
                _cleanup_proc(holder)

            # Second direction: standalone restore takes -s and must wait while publisher holds -x.
            restore_marker = tmp / "restore_started"
            _write_file_exec(
                bin_dir / "pg_restore",
                f"""#!/usr/bin/env bash
set -euo pipefail
: > "{restore_marker}"
""",
            )
            pub_in = tmp / "pub_locked"
            pub_rel = tmp / "pub_release"
            pub_env = _base_env(bin_dir, snap_root, log_dir, "PUBLISHER")
            pub = subprocess.Popen(
                [
                    "bash",
                    "-c",
                    f"""
set -euo pipefail
exec 8>>"{key_lock}"
flock -x 8
: > "{pub_in}"
deadline=$((SECONDS + 8))
while [ ! -f "{pub_rel}" ]; do
    [ "$SECONDS" -lt "$deadline" ] || exit 99
    sleep 0.02
done
""",
                ],
                cwd=str(repo),
                env=pub_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                _wait_for(pub_in.exists, desc="publisher to acquire exclusive publish.lock")
                r_wait_env = _base_env(bin_dir, snap_root, log_dir, "CLI_RESTORE_WAIT")
                r_wait_env.update({"PGHOST": "127.0.0.1", "PGPORT": "5435", "TEST_TEMPLATE_READY": "1"})
                r_wait_proc = subprocess.Popen(
                    ["bash", "showcase/scripts/test_databases.sh", "restore"],
                    cwd=str(repo),
                    env=r_wait_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    time.sleep(0.3)
                    self.assertIsNone(r_wait_proc.poll(), "restore bypassed exclusive publish.lock")
                    self.assertFalse(restore_marker.exists(), "pg_restore ran while exclusive publish.lock was held")
                    pub_rel.touch()
                    _, r_err = r_wait_proc.communicate(timeout=TIMEOUT_SECONDS)
                    _, pub_err = pub.communicate(timeout=TIMEOUT_SECONDS)
                    self.assertEqual(r_wait_proc.returncode, 0, f"restore stderr: {r_err}")
                    self.assertEqual(pub.returncode, 0, f"publisher stderr: {pub_err}")
                    self.assertTrue(restore_marker.exists())
                finally:
                    _cleanup_proc(r_wait_proc)

                fl_rw = _read_flock_events(log_dir, "CLI_RESTORE_WAIT")
                self.assertGreaterEqual(len(fl_rw), 2)
                self.assertEqual((fl_rw[0][0], fl_rw[1][0], fl_rw[1][1]), (9, 8, "s"))
                self.assertIn(f"locks/v3/{TEMPLATE_KEY}/publish.lock", fl_rw[1][2])
            finally:
                pub_rel.touch()
                _cleanup_proc(pub)


if __name__ == "__main__":
    unittest.main()

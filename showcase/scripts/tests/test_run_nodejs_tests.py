import os
import json
import stat
import time
import fcntl
import shutil
import signal
import tempfile
import threading
import subprocess
from pathlib import Path

import unittest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "run_nodejs_tests.sh"

UPSTREAM_PARALLEL = (
    "SHARD_IDX=${SHARD_INDEX:-1}; SHARD_TOTAL=${SHARD_COUNT:-1}; "
    "echo parallel $SHARD_IDX/$SHARD_TOTAL; "
    "JEST_JUNIT_OUTPUT_NAME=${JEST_JUNIT_OUTPUT_NAME%.xml}-parallel.xml "
    "jest --config jest.config.js --maxWorkers=4 --passWithNoTests --forceExit "
    "--shard=$SHARD_IDX/$SHARD_TOTAL "
    "--testPathIgnorePatterns='postgres-parity|service-e2e|<rootDir>/(src|tests)(/.*)?/dev/'"
)

UPSTREAM_SERIAL = (
    "SHARD_IDX=${SHARD_INDEX:-1}; SHARD_TOTAL=${SHARD_COUNT:-1}; "
    "echo serial $SHARD_IDX/$SHARD_TOTAL; "
    "JEST_JUNIT_OUTPUT_NAME=${JEST_JUNIT_OUTPUT_NAME%.xml}-serial.xml "
    "jest --config jest.serial.config.js --runInBand --forceExit "
    "--shard=$SHARD_IDX/$SHARD_TOTAL "
    "--testPathIgnorePatterns='postgres-parity|service-e2e|<rootDir>/(src|tests)(/.*)?/dev/'"
)


def extract_helpers() -> str:
    lines = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("set_now_ms()"))
    end = next(i for i, line in enumerate(lines) if line.startswith("# The broker list settings"))
    return "\n".join(lines[start:end])


def extract_primary_lock_helpers() -> str:
    lines = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("resolve_env_file()"))
    end = next(i for i, line in enumerate(lines) if line.startswith("# Reuse enact's already-booted service stack"))
    return "\n".join(lines[start:end])


def extract_primary_lock_guard() -> str:
    lines = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('if [ -n "${ENACT_SERVICES_ACTIVE:-}" ]'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "fi") + 1
    return "\n".join(lines[start:end])


def make_fake_nodejs(
    root: Path,
    *,
    parallel_script: str = UPSTREAM_PARALLEL,
    serial_script: str = UPSTREAM_SERIAL,
    jest_exit: int = 0,
    create_jest_bin: bool = True,
) -> Path:
    nodejs = root / "nodejs"
    (nodejs / "src" / "cdp" / "dev").mkdir(parents=True)
    (nodejs / "tests" / "dev").mkdir(parents=True)
    (nodejs / "tests" / "service-e2e").mkdir(parents=True)
    (nodejs / "src" / "common" / "personhog").mkdir(parents=True)
    (nodejs / "src" / "ingestion" / "pipelines" / "sessionreplay" / "ml-mirror-image-scrub-sidecar").mkdir(parents=True)
    (nodejs / ".tmp").mkdir(parents=True)

    (nodejs / "package.json").write_text(
        json.dumps(
            {
                "name": "@posthog/nodejs",
                "scripts": {
                    "test:parallel": parallel_script,
                    "test:serial": serial_script,
                },
            }
        ),
        encoding="utf-8",
    )
    (nodejs / "jest.config.js").write_text(
        "module.exports = { testMatch: ['<rootDir>/tests/**/!(*.serial).test.ts', '<rootDir>/src/**/!(*.serial).test.ts'] }\n",
        encoding="utf-8",
    )
    (nodejs / "jest.serial.config.js").write_text(
        "module.exports = { testMatch: ['<rootDir>/tests/**/*.serial.test.ts', '<rootDir>/src/**/*.serial.test.ts'] }\n",
        encoding="utf-8",
    )

    if create_jest_bin:
        jest_bin = nodejs / "node_modules" / ".bin" / "jest"
        jest_bin.parent.mkdir(parents=True)
        jest_bin.write_text(
            "#!/usr/bin/env bash\n"
            'printf "INVOKED=jest\\n"\n'
            'printf "PWD=%s\\n" "$PWD"\n'
            'printf "NODE_OPTIONS=%s\\n" "${NODE_OPTIONS:-}"\n'
            'printf "JEST_JUNIT_OUTPUT_NAME=%s\\n" "${JEST_JUNIT_OUTPUT_NAME:-}"\n'
            'for a in "$@"; do printf "ARG=%s\\n" "$a"; done\n'
            f"exit {jest_exit}\n",
            encoding="utf-8",
        )
        jest_bin.chmod(jest_bin.stat().st_mode | stat.S_IXUSR)

    fake_bin = root / "fake-bin"
    fake_bin.mkdir(parents=True)
    pnpm_bin = fake_bin / "pnpm"
    pnpm_bin.write_text(
        '#!/usr/bin/env bash\nprintf "INVOKED=pnpm\\n"\nfor a in "$@"; do printf "ARG=%s\\n" "$a"; done\n',
        encoding="utf-8",
    )
    pnpm_bin.chmod(pnpm_bin.stat().st_mode | stat.S_IXUSR)
    return nodejs


def run_bash(
    helpers: str, body: str, *, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    script = f"set -euo pipefail\n{helpers}\n{body}\n"
    return subprocess.run(
        ["bash", "-c", script],
        cwd=str(cwd),
        env=merged_env,
        text=True,
        capture_output=True,
    )


def make_fake_primary_lock_repo(root: Path, *, jest_exit: int = 0) -> tuple[Path, Path]:
    nodejs = make_fake_nodejs(root, jest_exit=jest_exit)
    test_file = nodejs / "src" / "cdp" / "a.test.ts"
    test_file.write_text("", encoding="utf-8")

    scripts = root / "showcase" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(SCRIPT_PATH, scripts / "run_nodejs_tests.sh")
    (scripts / "test_databases.sh").write_text(
        'fresh_django_clone() { :; }\nwith_templates() { "$@"; }\n',
        encoding="utf-8",
    )
    build_hogvm = scripts / "build_hogvm.sh"
    build_hogvm.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    build_hogvm.chmod(build_hogvm.stat().st_mode | stat.S_IXUSR)
    (scripts / "create_test_kafka_topics.mjs").write_text("", encoding="utf-8")

    migrate = root / "rust" / "bin" / "migrate-entry"
    migrate.parent.mkdir(parents=True)
    migrate.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    migrate.chmod(migrate.stat().st_mode | stat.S_IXUSR)

    ch_schema = root / ".enact" / "state" / "pg-templates" / "v3" / "stub" / "clickhouse-schema.sql"
    ch_schema.parent.mkdir(parents=True)
    ch_schema.write_text("", encoding="utf-8")

    env_file = root / ".enact" / "env" / "nodejs" / "enve.cue"
    env_file.parent.mkdir(parents=True)
    env_file.write_text("", encoding="utf-8")

    ch_client = root / "fake-bin" / "clickhouse-client"
    ch_client.write_text(
        '#!/usr/bin/env bash\nif [ "${3:-}" = "-q" ]; then echo 1; fi\nexit 0\n',
        encoding="utf-8",
    )
    ch_client.chmod(ch_client.stat().st_mode | stat.S_IXUSR)

    jest_bin = nodejs / "node_modules" / ".bin" / "jest"
    jest_bin.write_text(
        "#!/usr/bin/env bash\n"
        'printf "JEST_STDOUT_OK\\n"\n'
        'printf "JEST_STDERR_OK\\n" >&2\n'
        'printf "NESTED_FLAG=%s\\n" "${NODEJS_NESTED_FDS-<unset>}" > "${TEST_PROBE_OUT:?}"\n'
        'if [ -n "${TEST_LOCK_ROOT:-}" ]; then\n'
        '    python3 - "${TEST_LOCK_ROOT}" "${TEST_PROBE_OUT}" <<\'PY\'\n'
        "import fcntl, glob, os, sys\n"
        "lock_root, probe_path = sys.argv[1], sys.argv[2]\n"
        'locks = sorted(glob.glob(os.path.join(lock_root, "*.primary.lock")))\n'
        "assert len(locks) == 1, locks\n"
        "lock_path = locks[0]\n"
        "target_st = os.stat(lock_path)\n"
        "matching = []\n"
        "for fd in range(256):\n"
        "    try:\n"
        "        st = os.fstat(fd)\n"
        "    except OSError:\n"
        "        continue\n"
        "    if (st.st_dev, st.st_ino) == (target_st.st_dev, target_st.st_ino):\n"
        "        matching.append(fd)\n"
        "try:\n"
        "    os.fstat(3)\n"
        '    fd3_state = "open"\n'
        "except OSError:\n"
        '    fd3_state = "closed"\n'
        "cfd = os.open(lock_path, os.O_RDWR)\n"
        "try:\n"
        "    try:\n"
        "        fcntl.flock(cfd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        '        contender = "FREE"\n'
        "    except BlockingIOError:\n"
        '        contender = "BUSY"\n'
        "finally:\n"
        "    os.close(cfd)\n"
        'with open(probe_path, "a", encoding="utf-8") as out:\n'
        '    out.write(f"LOCK_FDS={matching}\\nFD3={fd3_state}\\nCONTENDER={contender}\\n")\n'
        "PY\n"
        "fi\n"
        f"exit {jest_exit}\n",
        encoding="utf-8",
    )
    jest_bin.chmod(jest_bin.stat().st_mode | stat.S_IXUSR)
    return nodejs, test_file


class RunNodejsTestsHelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.helpers = extract_helpers()

    def test_script_syntax_is_valid(self) -> None:
        proc = subprocess.run(["bash", "-n", str(SCRIPT_PATH)], text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_set_now_ms_uses_epochrealtime_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = run_bash(
                self.helpers,
                'set_now_ms a; set_now_ms b; unset EPOCHREALTIME; set_now_ms c; printf "%s %s %s\\n" "$a" "$b" "$c"',
                cwd=Path(td),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parts = proc.stdout.strip().split()
            self.assertEqual(len(parts), 3)
            a, b, c = (int(x) for x in parts)
            self.assertGreater(a, 1_700_000_000_000)
            self.assertLessEqual(a, b)
            self.assertLessEqual(b, c)
            self.assertLess(c - a, 5_000)

    def test_load_jest_lane_args_parses_upstream_and_preserves_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root)
            proc = run_bash(
                self.helpers,
                'load_jest_lane_args "$PWD"\n'
                'echo "READY=$JEST_DIRECT_READY"\n'
                'SHARD_INDEX=3 SHARD_COUNT=10 explicit_files=false JEST_JUNIT_OUTPUT_NAME="report.xml" NODE_OPTIONS="--max-old-space-size=2048" '
                "run_jest_lane parallel --reporters=default --ci src/cdp/a.test.ts\n",
                cwd=nodejs,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = proc.stdout.splitlines()
            self.assertIn("READY=true", lines)
            self.assertIn("parallel 3/10", lines)
            self.assertIn("INVOKED=jest", lines)
            self.assertIn(f"PWD={nodejs.resolve()}", lines)
            self.assertIn("NODE_OPTIONS=--max-old-space-size=2048", lines)
            self.assertIn("JEST_JUNIT_OUTPUT_NAME=report-parallel.xml", lines)
            self.assertIn("ARG=--config", lines)
            self.assertIn("ARG=jest.config.js", lines)
            self.assertIn("ARG=--maxWorkers=4", lines)
            self.assertIn("ARG=--passWithNoTests", lines)
            self.assertIn("ARG=--forceExit", lines)
            self.assertIn("ARG=--shard=3/10", lines)
            self.assertIn(
                "ARG=--testPathIgnorePatterns=postgres-parity|service-e2e|<rootDir>/(src|tests)(/.*)?/dev/",
                lines,
            )

    def test_explicit_1_of_1_drops_pass_with_no_tests_and_propagates_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root, jest_exit=1)
            proc = run_bash(
                self.helpers,
                'load_jest_lane_args "$PWD"\n'
                "SHARD_INDEX=1 SHARD_COUNT=1 explicit_files=true run_jest_lane parallel --ci src/cdp/a.test.ts\n",
                cwd=nodejs,
            )
            self.assertEqual(proc.returncode, 1)
            lines = proc.stdout.splitlines()
            self.assertIn("INVOKED=jest", lines)
            self.assertIn("ARG=--forceExit", lines)
            self.assertNotIn("ARG=--passWithNoTests", lines)

    def test_falls_back_to_pnpm_when_package_json_drifts(self) -> None:
        drifted_cases = [
            UPSTREAM_PARALLEL.replace("--forceExit ", ""),
            UPSTREAM_PARALLEL + " && echo extra",
            "FOO=1 " + UPSTREAM_PARALLEL,
        ]
        for drifted in drifted_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                nodejs = make_fake_nodejs(root, parallel_script=drifted)
                env = {"PATH": f"{root / 'fake-bin'}:{os.environ['PATH']}"}
                proc = run_bash(
                    self.helpers,
                    'load_jest_lane_args "$PWD"\n'
                    'echo "READY=$JEST_DIRECT_READY"\n'
                    "run_jest_lane parallel --ci src/cdp/a.test.ts\n",
                    cwd=nodejs,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = proc.stdout.splitlines()
                self.assertIn("READY=false", lines)
                self.assertIn("INVOKED=pnpm", lines)

    def test_classify_explicit_lanes_matches_exclusions_and_lanes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root)
            nodejs_real = nodejs.resolve()
            files = {
                "p": nodejs_real / "src" / "cdp" / "ok.test.ts",
                "s": nodejs_real / "src" / "cdp" / "ok.serial.test.ts",
                "dev": nodejs_real / "src" / "cdp" / "dev" / "bench.test.ts",
                "tdev": nodejs_real / "tests" / "dev" / "bench.test.ts",
                "parity": nodejs_real / "src" / "common" / "personhog" / "personhog-postgres-parity.serial.test.ts",
                "e2e": nodejs_real / "tests" / "service-e2e" / "rust-ingestion-consumer.serial.test.ts",
                "sidecar": nodejs_real
                / "src"
                / "ingestion"
                / "pipelines"
                / "sessionreplay"
                / "ml-mirror-image-scrub-sidecar"
                / "x.test.ts",
                "tmp": nodejs_real / ".tmp" / "x.test.ts",
                "outside": root.resolve() / "outside.test.ts",
            }
            for f in files.values():
                f.write_text("", encoding="utf-8")

            cases = [
                (["p"], " parallel"),
                (["s"], " serial"),
                (["p", "s"], " parallel serial"),
                (["p", "dev", "parity"], " parallel"),
                (["dev", "tdev", "parity", "e2e", "sidecar", "tmp", "outside"], ""),
            ]
            for keys, expected in cases:
                args = " ".join(f'"{files[k]}"' for k in keys)
                proc = run_bash(
                    self.helpers,
                    f'load_jest_lane_args "$PWD"\nclassify_explicit_lanes "$PWD" {args}\nprintf "[%s]\\n" "$lanes"\n',
                    cwd=nodejs_real,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), f"[{expected}]", f"keys={keys}")

    def test_classify_explicit_lanes_falls_back_on_config_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root)
            (nodejs / "jest.config.js").write_text(
                "module.exports = { testMatch: ['**/*.spec.ts'] }\n", encoding="utf-8"
            )
            proc = run_bash(
                self.helpers,
                'load_jest_lane_args "$PWD"\n'
                'if classify_explicit_lanes "$PWD" "$PWD/src/cdp/a.test.ts"; then echo OK; else echo FALLBACK; fi\n',
                cwd=nodejs.resolve(),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "FALLBACK")

    def test_warm_jest_haste_indexes_warms_active_recording_lanes_untraced(self) -> None:
        script_text = SCRIPT_PATH.read_text(encoding="utf-8")
        # Must call warm_jest_haste_indexes inside the recording branch before the trace loop,
        # and never outside recording mode.
        self.assertIn("warm_jest_haste_indexes", script_text)
        rec_start = script_text.index('if [ "$suite" = jest ] && [ "$#" -gt 0 ] && [ -n "${ENACT_FOOTPRINT_DIR:-}" ]')
        trace_call = script_text.index("trace run --node-functions", rec_start)
        warm_call = script_text.index('warm_jest_haste_indexes "$@"', rec_start)
        self.assertLess(warm_call, trace_call)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root)
            nodejs_real = nodejs.resolve()
            p1 = nodejs_real / "src" / "cdp" / "a.test.ts"
            p2 = nodejs_real / "src" / "cdp" / "b.test.ts"
            s1 = nodejs_real / "src" / "cdp" / "c.serial.test.ts"
            s2 = nodejs_real / "src" / "cdp" / "d.serial.test.ts"
            for f in (p1, p2, s1, s2):
                f.write_text("", encoding="utf-8")

            # Case 1: both parallel and serial wanted -> exactly 1 --listTests per active lane
            proc_both = run_bash(
                self.helpers,
                f'load_jest_lane_args "$PWD"\nwarm_jest_haste_indexes "{p1}" "{p2}" "{s1}" "{s2}"\n',
                cwd=nodejs_real,
            )
            self.assertEqual(proc_both.returncode, 0, proc_both.stderr)
            self.assertEqual(proc_both.stdout.count("INVOKED=jest"), 2)
            self.assertEqual(proc_both.stdout.count("ARG=--listTests"), 2)
            self.assertIn("ARG=jest.config.js", proc_both.stdout)
            self.assertIn("ARG=jest.serial.config.js", proc_both.stdout)

            # Case 2: ENACT_FOOTPRINT_TARGETS selects only a serial target -> only serial warms
            wanted = root / "wanted.txt"
            wanted.write_text("nodejs/src/cdp/c.serial.test.ts\n", encoding="utf-8")
            proc_serial = run_bash(
                self.helpers,
                'load_jest_lane_args "$PWD"\n'
                f'ENACT_FOOTPRINT_TARGETS="{wanted}" warm_jest_haste_indexes "{p1}" "{s1}" "{s2}"\n',
                cwd=nodejs_real,
            )
            self.assertEqual(proc_serial.returncode, 0, proc_serial.stderr)
            self.assertEqual(proc_serial.stdout.count("INVOKED=jest"), 1)
            self.assertNotIn("ARG=jest.config.js", proc_serial.stdout)
            self.assertIn("ARG=jest.serial.config.js", proc_serial.stdout)

            # Case 3: ENACT_FOOTPRINT_TARGETS matches none -> 0 warm invocations
            wanted.write_text("nodejs/src/cdp/other.serial.test.ts\n", encoding="utf-8")
            proc_none = run_bash(
                self.helpers,
                'load_jest_lane_args "$PWD"\n'
                f'ENACT_FOOTPRINT_TARGETS="{wanted}" warm_jest_haste_indexes "{p1}" "{s1}"\n',
                cwd=nodejs_real,
            )
            self.assertEqual(proc_none.returncode, 0, proc_none.stderr)
            self.assertEqual(proc_none.stdout.count("INVOKED=jest"), 0)

            # Case 4: already warmed by outer fallback -> 0 extra warm invocations
            proc_already = run_bash(
                self.helpers,
                f'load_jest_lane_args "$PWD"\nENACT_JEST_INDEX_WARMED=1 warm_jest_haste_indexes "{p1}" "{s1}"\n',
                cwd=nodejs_real,
            )
            self.assertEqual(proc_already.returncode, 0, proc_already.stderr)
            self.assertEqual(proc_already.stdout.count("INVOKED=jest"), 0)

    def test_primary_lock_keeps_fd_high_and_fd4_isolated(self) -> None:
        for exit_code in (0, 7):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _nodejs, test_file = make_fake_primary_lock_repo(root, jest_exit=exit_code)
                lock_root = root / ".enact" / "state" / "nodejs"
                fd4_path = root / "enact-fd4.log"
                fd4_path.write_text("ENACT_FD4\n", encoding="utf-8")
                probe_path = root / "probe.txt"
                env = os.environ.copy()
                env.pop("NODEJS_SHARD_INSTANCE", None)
                env.pop("NODEJS_NESTED_FDS", None)
                env.update(
                    {
                        "PATH": f"{root / 'fake-bin'}:{os.environ['PATH']}",
                        "ENACT_SERVICES_ACTIVE": "1",
                        "ENVE_INSTANCE": "enact-0",
                        "ENACT_SERVICE_GENERATION": "gen-1",
                        "ENACT_ENVIRONMENT_FILE": str(root / ".enact" / "env" / "nodejs" / "enve.cue"),
                        "ENACT_PREPARED": "node",
                        "ENACT_COMPONENT": "nodejs_logs",
                        "PGUSER": "posthog",
                        "PGHOST": "127.0.0.1",
                        "PGPORT": "5432",
                        "CLICKHOUSE_TCP_PORT": "9000",
                        "KAFKA_HOSTS": "127.0.0.1:9092",
                        "TEST_LOCK_ROOT": str(lock_root),
                        "TEST_PROBE_OUT": str(probe_path),
                    }
                )
                # Mirror enact: fd 4 already open, fd 3 closed before entering primary.lock.
                proc = subprocess.run(
                    [
                        "bash",
                        "-c",
                        'exec 3>&- 4>>"$1"; exec bash showcase/scripts/run_nodejs_tests.sh "$2"',
                        "_",
                        str(fd4_path),
                        str(test_file),
                    ],
                    cwd=str(root),
                    env=env,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, exit_code, proc.stderr)
                self.assertIn("JEST_STDOUT_OK", proc.stdout)
                self.assertIn("JEST_STDERR_OK", proc.stderr)
                self.assertEqual(fd4_path.read_text(encoding="utf-8"), "ENACT_FD4\n")

                probe = dict(line.split("=", 1) for line in probe_path.read_text(encoding="utf-8").splitlines())
                self.assertEqual(probe["NESTED_FLAG"], "<unset>")
                self.assertEqual(probe["FD3"], "closed")
                self.assertEqual(probe["CONTENDER"], "BUSY")
                lock_fds = json.loads(probe["LOCK_FDS"])
                self.assertEqual(len(lock_fds), 1, lock_fds)
                self.assertGreaterEqual(lock_fds[0], 64)

                locks = sorted(lock_root.glob("*.primary.lock"))
                self.assertEqual(len(locks), 1, locks)
                self.assertEqual(locks[0].stat().st_size, 0)
                gen_path = Path(str(locks[0])[: -len(".primary.lock")] + ".primary.gen")
                self.assertTrue(gen_path.exists(), gen_path)
                self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-1\n")
                fd = os.open(locks[0], os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)

    def test_nested_fds_redirect_only_when_flag_is_set(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _nodejs, test_file = make_fake_primary_lock_repo(root, jest_exit=5)
            probe_path = root / "probe.txt"
            nested_out = root / "nested.out"
            nested_err = root / "nested.err"
            svc_log = root / "services.log"
            env = os.environ.copy()
            env.update(
                {
                    "PATH": f"{root / 'fake-bin'}:{os.environ['PATH']}",
                    "NODEJS_SHARD_INSTANCE": "enact-0-nodejs1",
                    "ENVE_INSTANCE": "enact-0-nodejs1",
                    "NODEJS_LANES": " parallel",
                    "NODEJS_SUITE": "jest",
                    "NODEJS_NESTED_FDS": "1",
                    "NODEJS_DJANGO_DATABASE_URL": "postgres://posthog:posthog@127.0.0.1:5432/test_posthog",
                    "PGUSER": "posthog",
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "5432",
                    "CLICKHOUSE_TCP_PORT": "9000",
                    "KAFKA_HOSTS": "127.0.0.1:9092",
                    "TEST_PROBE_OUT": str(probe_path),
                }
            )
            proc = subprocess.run(
                [
                    "bash",
                    "-c",
                    'exec bash showcase/scripts/run_nodejs_tests.sh "$4" 3>"$1" 4>"$2" >"$3" 2>&1',
                    "_",
                    str(nested_out),
                    str(nested_err),
                    str(svc_log),
                    str(test_file),
                ],
                cwd=str(root),
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 5, svc_log.read_text(encoding="utf-8"))
            self.assertIn("JEST_STDOUT_OK", nested_out.read_text(encoding="utf-8"))
            self.assertIn("JEST_STDERR_OK", nested_err.read_text(encoding="utf-8"))
            self.assertNotIn("JEST_STDOUT_OK", svc_log.read_text(encoding="utf-8"))
            self.assertNotIn("JEST_STDERR_OK", svc_log.read_text(encoding="utf-8"))
            self.assertEqual(probe_path.read_text(encoding="utf-8").strip(), "NESTED_FLAG=<unset>")


class PrimaryGenerationClaimTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.helpers = extract_primary_lock_helpers()
        cls.guard = extract_primary_lock_guard()

    def _lock_path(self, lock_root: Path, instance: str, env_file: Path) -> Path:
        proc = run_bash(
            self.helpers,
            f'primary_lock_path "{lock_root}" "{instance}" "{env_file}"',
            cwd=lock_root.parent,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return Path(proc.stdout.strip())

    def _gen_path(self, lock_path: Path) -> Path:
        self.assertTrue(str(lock_path).endswith(".primary.lock"), lock_path)
        return Path(str(lock_path)[: -len(".primary.lock")] + ".primary.gen")

    def _make_stub_cmd(self, root: Path, name: str, body: str) -> Path:
        stub = root / f"{name}.sh"
        stub.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}\n", encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        return stub

    def _run_claim(
        self,
        lock_path: Path,
        marker: Path,
        gen: str,
        cmd: list[str],
        *,
        cwd: Path,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                "-c",
                f'set -euo pipefail\n{self.helpers}\ntry_run_with_primary_lock "$@"\n',
                "_",
                str(lock_path),
                str(marker),
                gen,
                *cmd,
            ],
            cwd=str(cwd),
            text=True,
            capture_output=True,
        )

    def test_1_fresh_generation_single_consumer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            marker = root / "marker"
            ran = root / "ran"
            stub = self._make_stub_cmd(
                root,
                "stub",
                f'test -f "{marker}" && test -f "{gen_path}" && cat "{gen_path}" > "{ran}"',
            )

            proc = self._run_claim(lock_path, marker, "gen-1", [str(stub)], cwd=root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(marker.exists())
            self.assertTrue(gen_path.exists())
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-1\n")
            self.assertEqual(ran.read_text(encoding="utf-8"), "gen-1\n")
            self.assertEqual(list(lock_root.glob(".primary.gen.tmp.*")), [])

    def test_2_simultaneous_race_same_fresh_generation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            entered = root / "entered"
            release = root / "release"
            stub = self._make_stub_cmd(
                root,
                "race",
                f'echo "$$" >> "{entered}"\nwhile [ ! -f "{release}" ]; do sleep 0.01; done\n',
            )
            markers = [root / "marker-0", root / "marker-1"]
            barrier = threading.Barrier(2)
            results: list[subprocess.CompletedProcess[str] | None] = [None, None]

            def worker(idx: int) -> None:
                barrier.wait(timeout=5)
                results[idx] = self._run_claim(lock_path, markers[idx], "gen-race:1", [str(stub)], cwd=root)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
            for t in threads:
                t.start()

            deadline = 5.0
            start = time.monotonic()
            while not entered.exists() and time.monotonic() - start < deadline:
                time.sleep(0.01)
            self.assertTrue(entered.exists(), "neither racer entered primary")
            # Give the other racer time to hit LOCK_EX or .primary.gen check.
            time.sleep(0.15)
            release.write_text("go\n", encoding="utf-8")
            for t in threads:
                t.join(timeout=5)
                self.assertFalse(t.is_alive())

            for r in results:
                assert r is not None
                self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sum(m.exists() for m in markers), 1)
            self.assertEqual(len(entered.read_text(encoding="utf-8").splitlines()), 1)
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-race:1\n")
            self.assertEqual(list(lock_root.glob(".primary.gen.tmp.*")), [])

    def test_3_sequential_second_consumer_after_exit_zero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            ran = root / "ran"
            stub = self._make_stub_cmd(root, "seq", f'echo hit >> "{ran}"')

            m1, m2 = root / "m1", root / "m2"
            p1 = self._run_claim(lock_path, m1, "gen-seq.1", [str(stub)], cwd=root)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(m1.exists())

            p2 = self._run_claim(lock_path, m2, "gen-seq.1", [str(stub)], cwd=root)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertFalse(m2.exists())
            self.assertEqual(ran.read_text(encoding="utf-8").splitlines(), ["hit"])
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-seq.1\n")

    def test_4_sigkill_after_claim_never_reoffers_primary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            ready = root / "ready"
            ran = root / "ran"
            stub = self._make_stub_cmd(
                root,
                "crash",
                f'echo "$$" >> "{ran}"\ntouch "{ready}"\nsleep 30\n',
            )
            m1, m2 = root / "m1", root / "m2"
            p1 = subprocess.Popen(
                [
                    "bash",
                    "-c",
                    f'set -euo pipefail\n{self.helpers}\ntry_run_with_primary_lock "$@"\n',
                    "_",
                    str(lock_path),
                    str(m1),
                    "gen-crash",
                    str(stub),
                ],
                cwd=str(root),
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            start = time.monotonic()
            while not ready.exists() and time.monotonic() - start < 5.0:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "first consumer never reached stub")
            self.assertTrue(m1.exists())
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-crash\n")

            os.killpg(p1.pid, signal.SIGKILL)
            p1.wait(timeout=5)
            # Confirm kernel released LOCK_EX before running the second consumer.
            cfd = os.open(lock_path, os.O_RDWR)
            try:
                fcntl.flock(cfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(cfd)

            p2 = self._run_claim(lock_path, m2, "gen-crash", [str(stub)], cwd=root)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertFalse(m2.exists())
            self.assertEqual(len(ran.read_text(encoding="utf-8").splitlines()), 1)
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-crash\n")

    def test_5_fresh_generation_reclaims_after_consumed_old_generation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            ran = root / "ran"
            stub = self._make_stub_cmd(root, "roll", f'echo "$1" >> "{ran}"')

            m1, m2, m3 = root / "m1", root / "m2", root / "m3"
            p1 = self._run_claim(lock_path, m1, "gen-1", [str(stub), "gen-1"], cwd=root)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(m1.exists())
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-1\n")

            p2 = self._run_claim(lock_path, m2, "gen-2", [str(stub), "gen-2"], cwd=root)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertTrue(m2.exists())
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-2\n")

            p3 = self._run_claim(lock_path, m3, "gen-2", [str(stub), "gen-2-dup"], cwd=root)
            self.assertEqual(p3.returncode, 0, p3.stderr)
            self.assertFalse(m3.exists())
            self.assertEqual(ran.read_text(encoding="utf-8").splitlines(), ["gen-1", "gen-2"])
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-2\n")

    def test_6_invalid_generation_or_corrupt_sidecar_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_file = root / ".enact" / "env" / "nodejs" / "enve.cue"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("", encoding="utf-8")
            lock_path = self._lock_path(lock_root, "enact-0", env_file)
            gen_path = self._gen_path(lock_path)
            ran = root / "ran"
            stub = self._make_stub_cmd(root, "never", f'echo bad >> "{ran}"')

            # Unset and empty ENACT_SERVICE_GENERATION fail closed at the line-918 guard.
            for gen_env in (None, ""):
                env = os.environ.copy()
                env.pop("ENACT_SERVICE_GENERATION", None)
                env.update(
                    {
                        "ENACT_SERVICES_ACTIVE": "1",
                        "ENVE_INSTANCE": "enact-0",
                        "CLICKHOUSE_TCP_PORT": "9000",
                        "KAFKA_HOSTS": "127.0.0.1:9092",
                        "lanes": " parallel",
                        "suite": "jest",
                        "shard": "s1",
                    }
                )
                if gen_env is not None:
                    env["ENACT_SERVICE_GENERATION"] = gen_env
                proc = subprocess.run(
                    [
                        "bash",
                        "-c",
                        f"set -euo pipefail\n{self.helpers}\n{self.guard}\necho FELL_THROUGH\n",
                    ],
                    cwd=str(root),
                    env=env,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("FELL_THROUGH", proc.stdout)
                self.assertFalse((root / ".enact" / "state" / "nodejs").exists())

            # Malformed current_gen fails closed without creating or mutating .primary.gen.
            for bad_gen in ("", "gen 1", "gen/1", "gen-1\n", "../gen", "gen;id"):
                m = root / "m-bad"
                m.unlink(missing_ok=True)
                p = self._run_claim(lock_path, m, bad_gen, [str(stub)], cwd=root)
                self.assertEqual(p.returncode, 0, f"bad_gen={bad_gen!r}: {p.stderr}")
                self.assertFalse(m.exists(), bad_gen)
                self.assertFalse(gen_path.exists(), bad_gen)

            gen_path.write_text("gen-prev\n", encoding="utf-8")
            m = root / "m-bad-existing"
            p = self._run_claim(lock_path, m, "bad gen!", [str(stub)], cwd=root)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertFalse(m.exists())
            self.assertEqual(gen_path.read_text(encoding="utf-8"), "gen-prev\n")

            # Corrupt sidecar payloads fail closed without mutating .primary.gen.
            for raw_payload in (b"", b"\xff\xfe", b"bad gen!\n", b"gen-1\nextra\n", b"gen-1\n\n"):
                gen_path.write_bytes(raw_payload)
                m = root / "m-corrupt"
                m.unlink(missing_ok=True)
                p = self._run_claim(lock_path, m, "gen-fresh", [str(stub)], cwd=root)
                self.assertEqual(p.returncode, 0, f"payload={raw_payload!r}: {p.stderr}")
                self.assertFalse(m.exists(), repr(raw_payload))
                self.assertEqual(gen_path.read_bytes(), raw_payload)

            # Unreadable sidecar fails closed (skip chmod check only if running as root).
            if os.geteuid() != 0:
                gen_path.write_bytes(b"gen-prev\n")
                gen_path.chmod(0)
                try:
                    m = root / "m-unreadable"
                    p = self._run_claim(lock_path, m, "gen-fresh", [str(stub)], cwd=root)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertFalse(m.exists())
                finally:
                    gen_path.chmod(0o600)
                self.assertEqual(gen_path.read_bytes(), b"gen-prev\n")

            self.assertFalse(ran.exists())

    def test_7_same_instance_different_env_dirs_are_independent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_root = root / "locks"
            env_a = root / "env" / "nodejs" / "enve.cue"
            env_b = root / "env" / "nodejs-dynamodb" / "enve.cue"
            for ef in (env_a, env_b):
                ef.parent.mkdir(parents=True)
                ef.write_text("", encoding="utf-8")

            lock_a = self._lock_path(lock_root, "enact-0", env_a)
            lock_b = self._lock_path(lock_root, "enact-0", env_b)
            gen_a = self._gen_path(lock_a)
            gen_b = self._gen_path(lock_b)
            self.assertNotEqual(lock_a, lock_b)
            self.assertNotEqual(gen_a, gen_b)

            ready_a = root / "ready-a"
            release_a = root / "release-a"
            stub_a = self._make_stub_cmd(
                root,
                "a",
                f'touch "{ready_a}"\nwhile [ ! -f "{release_a}" ]; do sleep 0.01; done\n',
            )
            stub_b = self._make_stub_cmd(root, "b", "exit 0")
            m_a, m_b = root / "m-a", root / "m-b"
            proc_a = subprocess.Popen(
                [
                    "bash",
                    "-c",
                    f'set -euo pipefail\n{self.helpers}\ntry_run_with_primary_lock "$@"\n',
                    "_",
                    str(lock_a),
                    str(m_a),
                    "gen-shared",
                    str(stub_a),
                ],
                cwd=str(root),
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                start = time.monotonic()
                while not ready_a.exists() and time.monotonic() - start < 5.0:
                    time.sleep(0.01)
                self.assertTrue(ready_a.exists())

                proc_b = self._run_claim(lock_b, m_b, "gen-shared", [str(stub_b)], cwd=root)
                self.assertEqual(proc_b.returncode, 0, proc_b.stderr)
                self.assertTrue(m_a.exists())
                self.assertTrue(m_b.exists())
                self.assertEqual(gen_a.read_text(encoding="utf-8"), "gen-shared\n")
                self.assertEqual(gen_b.read_text(encoding="utf-8"), "gen-shared\n")
            finally:
                release_a.write_text("go\n", encoding="utf-8")
                proc_a.wait(timeout=5)
            self.assertEqual(proc_a.returncode, 0)


if __name__ == "__main__":
    unittest.main()

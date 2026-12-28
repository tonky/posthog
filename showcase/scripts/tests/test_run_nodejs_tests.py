import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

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
    (
        nodejs
        / "src"
        / "ingestion"
        / "pipelines"
        / "sessionreplay"
        / "ml-mirror-image-scrub-sidecar"
    ).mkdir(parents=True)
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
        "#!/usr/bin/env bash\n"
        'printf "INVOKED=pnpm\\n"\n'
        'for a in "$@"; do printf "ARG=%s\\n" "$a"; done\n',
        encoding="utf-8",
    )
    pnpm_bin.chmod(pnpm_bin.stat().st_mode | stat.S_IXUSR)
    return nodejs


def run_bash(helpers: str, body: str, *, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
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
                'set_now_ms a; set_now_ms b; '
                'unset EPOCHREALTIME; set_now_ms c; '
                'printf "%s %s %s\\n" "$a" "$b" "$c"',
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
                'run_jest_lane parallel --reporters=default --ci src/cdp/a.test.ts\n',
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
                'SHARD_INDEX=1 SHARD_COUNT=1 explicit_files=true run_jest_lane parallel --ci src/cdp/a.test.ts\n',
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
                    'run_jest_lane parallel --ci src/cdp/a.test.ts\n',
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
                "sidecar": nodejs_real / "src" / "ingestion" / "pipelines" / "sessionreplay" / "ml-mirror-image-scrub-sidecar" / "x.test.ts",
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
                    'load_jest_lane_args "$PWD"\n'
                    f'classify_explicit_lanes "$PWD" {args}\n'
                    'printf "[%s]\\n" "$lanes"\n',
                    cwd=nodejs_real,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), f"[{expected}]", f"keys={keys}")

    def test_classify_explicit_lanes_falls_back_on_config_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nodejs = make_fake_nodejs(root)
            (nodejs / "jest.config.js").write_text("module.exports = { testMatch: ['**/*.spec.ts'] }\n", encoding="utf-8")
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
        trace_call = script_text.index('trace run --node-functions', rec_start)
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
                'load_jest_lane_args "$PWD"\n'
                f'warm_jest_haste_indexes "{p1}" "{p2}" "{s1}" "{s2}"\n',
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
                'load_jest_lane_args "$PWD"\n'
                f'ENACT_JEST_INDEX_WARMED=1 warm_jest_haste_indexes "{p1}" "{s1}"\n',
                cwd=nodejs_real,
            )
            self.assertEqual(proc_already.returncode, 0, proc_already.stderr)
            self.assertEqual(proc_already.stdout.count("INVOKED=jest"), 0)


if __name__ == "__main__":
    unittest.main()

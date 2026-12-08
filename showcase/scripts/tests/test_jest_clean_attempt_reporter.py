"""Contract & negative-control tests for Jest 30.0.5 clean-attempt reporter and shard aggregator.

Proves all 5 controls from 058-opus / 059-sol through the real `jest_clean_attempt_reporter.cjs`
and the real `run_nodejs_tests.sh` shard boundary:
  a. Clean single-attempt pass (parallel + serial both clean) -> emits __ENACT_CLEAN_FIRST_ATTEMPT__ once.
  b. Forced jest.retryTimes(1) recovered flake with logErrorsBeforeRetry OFF (retryReasons=[], invocations=2)
     -> does NOT emit __ENACT_CLEAN_FIRST_ATTEMPT__.
  c. Missing serial report (parallel clean, serial report missing)
     -> does NOT emit __ENACT_CLEAN_FIRST_ATTEMPT__.
  d. All-skipped target file (0 passed/failed, >0 pending or 0 tests)
     -> does NOT emit __ENACT_CLEAN_FIRST_ATTEMPT__.
  e. Missing `invocations` metadata (older/opaque runner)
     -> fails closed (all_invocations_present=false), does NOT emit __ENACT_CLEAN_FIRST_ATTEMPT__.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "showcase/scripts/run_nodejs_tests.sh"
FRONTEND_RUNNER = ROOT / "showcase/scripts/run_frontend_tests.sh"
REPORTER = ROOT / "showcase/scripts/jest_clean_attempt_reporter.cjs"
CLEAN_MARKER = "__ENACT_CLEAN_FIRST_ATTEMPT__"


def find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    # Fallback: resolve node from the repo's nodejs enve environment if available.
    enve = shutil.which("enve")
    env_file = ROOT / ".enact/env/nodejs/enve.cue"
    if enve and env_file.is_file():
        res = subprocess.run(
            [enve, "run", "--locked", "-f", str(env_file), "--", "which", "node"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    return None


NODE_BIN = find_node()


# Stub for `pnpm` that simulates Jest invoking the real EnactJestCleanAttemptReporter in Node,
# using per-lane synthetic AggregatedResult fixtures from $FIXTURE_DIR/<lane>.json.
PNPM_JEST_STUB = r'''import json, os, subprocess, sys
from pathlib import Path

tool, args = Path(sys.argv[0]).name, sys.argv[1:]
if tool == "uname":
    print("Linux")
    sys.exit(0)
if tool == "clickhouse-client":
    print("0")
    sys.exit(0)
if tool != "pnpm":
    sys.exit(0)

lane = "serial" if "test:serial" in args else "parallel"
with open(os.environ["CALL_LOG"], "a") as f:
    f.write(json.dumps({
        "lane": lane,
        "args": args,
        "report_path": os.environ.get("ENACT_JEST_ATTEMPT_REPORT"),
    }) + "\n")

fixture_path = Path(os.environ["FIXTURE_DIR"]) / f"{lane}.json"
if not fixture_path.exists():
    # Intentionally skip writing the report (missing report control).
    print(f"PASS {lane} (no report written)")
    sys.exit(int(os.environ.get(f"EXIT_{lane.upper()}", "0")))

reporter_args = [a.split("=", 1)[1] for a in args if a.startswith("--reporters=")]
clean_reporters = [r for r in reporter_args if r.endswith("jest_clean_attempt_reporter.cjs")]
if clean_reporters:
    node_script = (
        "const fs = require('node:fs');"
        "const Reporter = require(process.argv[1]);"
        "const results = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));"
        "const rep = new Reporter();"
        "rep.onRunComplete(new Set(), results);"
    )
    res = subprocess.run(
        [os.environ["NODE_BIN"], "-e", node_script, clean_reporters[0], str(fixture_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    # Reporter must never emit the clean marker directly on stdout/stderr.
    sys.stdout.write(res.stdout)
    sys.stderr.write(res.stderr)

print(f"PASS nodejs/src/{lane}.test.ts")
sys.exit(int(os.environ.get(f"EXIT_{lane.upper()}", "0")))
'''


def make_result(
    test_file: str,
    assertions: list[dict],
    *,
    skipped: bool = False,
    success: bool = False,
    num_failed_suites: int = 0,
    num_runtime_error_suites: int = 0,
    test_exec_error: dict | None = None,
    snapshot_failure: bool = False,
    was_interrupted: bool = False,
    run_exec_error: dict | None = None,
) -> dict:
    passed = sum(1 for a in assertions if a.get("status") == "passed")
    failed = sum(1 for a in assertions if a.get("status") == "failed")
    pending = sum(1 for a in assertions if a.get("status") in ("pending", "skipped", "disabled"))
    todo = sum(1 for a in assertions if a.get("status") == "todo")
    return {
        "numTotalTests": len(assertions),
        "numPassedTests": passed,
        "numFailedTests": failed,
        "numPendingTests": pending,
        "numTodoTests": todo,
        "numFailedTestSuites": num_failed_suites,
        "numRuntimeErrorTestSuites": num_runtime_error_suites,
        "snapshot": {"failure": snapshot_failure},
        "wasInterrupted": was_interrupted,
        "runExecError": run_exec_error,
        "success": success,
        "testResults": [
            {
                "testFilePath": test_file,
                "skipped": skipped,
                "testExecError": test_exec_error,
                "numPassingTests": passed,
                "numFailingTests": failed,
                "numPendingTests": pending,
                "numTodoTests": todo,
                "testResults": assertions,
            }
        ],
    }


@unittest.skipUnless(NODE_BIN is not None, "needs node")
class JestCleanAttemptReporterTest(unittest.TestCase):
    def _run_shard(
        self,
        fixtures: dict[str, dict | None],
        *,
        lanes: str = "parallel serial",
        junit_dir: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            scripts = root / "showcase/scripts"
            scripts.mkdir(parents=True)
            (scripts / "run_nodejs_tests.sh").write_text(RUNNER.read_text(), encoding="utf-8")
            (scripts / "jest_clean_attempt_reporter.cjs").write_text(
                REPORTER.read_text(), encoding="utf-8"
            )

            tools = root / "bin"
            tools.mkdir()
            stub = tools / "tool.py"
            stub.write_text(f"#!{sys.executable}\n" + PNPM_JEST_STUB, encoding="utf-8")
            stub.chmod(0o755)
            for name in ("pnpm", "uname", "uv", "clickhouse-client"):
                (tools / name).symlink_to(stub)
            migrate = root / "rust/bin/migrate-entry"
            migrate.parent.mkdir(parents=True)
            migrate.symlink_to(stub)

            (root / "nodejs/src/common/kafka").mkdir(parents=True)
            (root / "nodejs/src/common/kafka/config.ts").write_text("", encoding="utf-8")

            fixture_dir = root / "fixtures"
            fixture_dir.mkdir()
            for lane, payload in fixtures.items():
                if payload is not None:
                    (fixture_dir / f"{lane}.json").write_text(
                        json.dumps(payload), encoding="utf-8"
                    )

            log = root / "calls.jsonl"
            node_dir = str(Path(NODE_BIN).parent)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("ENACT_", "ENVE_", "JEST_"))}
            env.update(
                PATH=f"{tools}:{node_dir}:{env['PATH']}",
                NODE_BIN=NODE_BIN,
                CALL_LOG=str(log),
                FIXTURE_DIR=str(fixture_dir),
                NODEJS_SHARD_INSTANCE="fixture",
                ENVE_INSTANCE="fixture",
                NODEJS_LANES=lanes,
                PGUSER="posthog",
                PGHOST="127.0.0.1",
                PGPORT="1",
                NODEJS_DJANGO_DATABASE_URL="postgres://fixture",
                KAFKA_HOSTS="127.0.0.1:1",
                CLICKHOUSE_TCP_PORT="1",
                ENACT_SHARD_INDEX="1",
                ENACT_SHARD_TOTAL="1",
                ENVE_SERVICE_VALKEY_CLUSTER_PORT="1",
                ENVE_SERVICE_SEAWEEDFS_OPEN_PORT="1",
                ENVE_SERVICE_DYNAMODB_PORT="1",
                ENVE_SERVICE_MAILDEV_PORT="1",
                ENVE_SERVICE_MAILDEV_PORT_SMTP="1",
            )
            if junit_dir is not None:
                env["JEST_JUNIT_OUTPUT_DIR"] = junit_dir
            if extra_env:
                env.update(extra_env)

            result = subprocess.run(
                ["bash", str(scripts / "run_nodejs_tests.sh")],
                cwd=root / "nodejs",
                env=env,
                capture_output=True,
                text=True,
            )
            calls = (
                [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                if log.exists()
                else []
            )
            return result, calls

    def test_a_clean_single_attempt_parallel_and_serial_emits_marker_once(self) -> None:
        clean_parallel = make_result(
            "nodejs/src/a.test.ts",
            [
                {"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []},
                {"fullName": "a skipped sibling", "status": "pending", "retryReasons": []},
            ],
        )
        clean_serial = make_result(
            "nodejs/src/b.serial.test.ts",
            [{"fullName": "b passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, calls = self._run_shard({"parallel": clean_parallel, "serial": clean_serial})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotEqual(calls[0]["report_path"], calls[1]["report_path"])
        self.assertEqual(result.stdout.count(CLEAN_MARKER), 1, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)
        # Default reporter preserved; jest-junit not added when JEST_JUNIT_OUTPUT_DIR is unset.
        for call in calls:
            self.assertIn("--reporters=default", call["args"])
            self.assertNotIn("--reporters=jest-junit", call["args"])

    def test_b_forced_retry_with_log_errors_before_retry_off_blocks_marker(self) -> None:
        clean_parallel = make_result(
            "nodejs/src/a.test.ts",
            [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        # Recovered flake via jest.retryTimes(1) with logErrorsBeforeRetry: false:
        # retryReasons is empty [], but Jest 30.0.5 Circus sets invocations === 2.
        retried_serial = make_result(
            "nodejs/src/flaky.serial.test.ts",
            [{"fullName": "flaky recovers", "status": "passed", "invocations": 2, "retryReasons": []}],
        )
        result, calls = self._run_shard({"parallel": clean_parallel, "serial": retried_serial})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotIn(CLEAN_MARKER, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)

    def test_c_missing_serial_report_blocks_marker(self) -> None:
        clean_parallel = make_result(
            "nodejs/src/a.test.ts",
            [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        # Parallel writes a clean report; serial writes NO report file.
        result, calls = self._run_shard({"parallel": clean_parallel, "serial": None})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotIn(CLEAN_MARKER, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)

    def test_d_all_skipped_target_file_blocks_marker(self) -> None:
        for case_name, assertions in (
            ("all_pending", [{"fullName": "skipped test", "status": "pending", "retryReasons": []}]),
            ("zero_tests", []),
        ):
            with self.subTest(case=case_name):
                clean_parallel = make_result(
                    "nodejs/src/a.test.ts",
                    [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
                )
                all_skipped_serial = make_result("nodejs/src/skipped.serial.test.ts", assertions)
                result, _calls = self._run_shard(
                    {"parallel": clean_parallel, "serial": all_skipped_serial}
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn(CLEAN_MARKER, result.stdout)
                self.assertNotIn(CLEAN_MARKER, result.stderr)

    def test_e_missing_invocations_metadata_fails_closed(self) -> None:
        # Older/opaque runner omits `invocations` from AssertionResult.
        opaque_parallel = make_result(
            "nodejs/src/opaque.test.ts",
            [{"fullName": "opaque pass", "status": "passed", "retryReasons": []}],
        )
        clean_serial = make_result(
            "nodejs/src/b.serial.test.ts",
            [{"fullName": "b passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, _calls = self._run_shard({"parallel": opaque_parallel, "serial": clean_serial})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(CLEAN_MARKER, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)

        # Also verify the reporter's JSON explicitly sets all_invocations_present: false.
        probe = subprocess.run(
            [
                NODE_BIN,
                "-e",
                (
                    "const Reporter = require(process.argv[1]);"
                    "const s = Reporter.summarizeResults(JSON.parse(process.argv[2]));"
                    "process.stdout.write(JSON.stringify(s));"
                ),
                str(REPORTER),
                json.dumps(opaque_parallel),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        summary = json.loads(probe.stdout)
        self.assertFalse(summary["all_invocations_present"])
        self.assertFalse(summary["all_single_invocation"])

    def test_junit_reporter_preserved_when_env_set(self) -> None:
        clean_parallel = make_result(
            "nodejs/src/a.test.ts",
            [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, calls = self._run_shard(
            {"parallel": clean_parallel},
            lanes="parallel",
            junit_dir="/tmp/junit-out",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--reporters=default", calls[0]["args"])
        self.assertIn("--reporters=jest-junit", calls[0]["args"])
        self.assertEqual(result.stdout.count(CLEAN_MARKER), 1, result.stdout)

    def test_nonzero_exit_code_suppresses_clean_marker(self) -> None:
        clean_parallel = make_result(
            "nodejs/src/a.test.ts",
            [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, _calls = self._run_shard(
            {"parallel": clean_parallel},
            lanes="parallel",
            extra_env={"EXIT_PARALLEL": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(CLEAN_MARKER, result.stdout)

    def test_jest30_on_run_complete_failure_indicators_suppress_marker(self) -> None:
        # Real Jest 30 passes `success: false` into `onRunComplete` (success is computed afterwards),
        # so the reporter must allow `success: false` when clean, while still rejecting snapshot
        # failures, interrupted runs, and top-level runExecError.
        for case_name, kwargs in (
            ("snapshot_failure", {"snapshot_failure": True}),
            ("was_interrupted", {"was_interrupted": True}),
            ("run_exec_error", {"run_exec_error": {"message": "boom"}}),
        ):
            with self.subTest(case=case_name):
                bad_parallel = make_result(
                    "nodejs/src/a.test.ts",
                    [{"fullName": "a passes", "status": "passed", "invocations": 1, "retryReasons": []}],
                    **kwargs,
                )
                result, _calls = self._run_shard({"parallel": bad_parallel}, lanes="parallel")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn(CLEAN_MARKER, result.stdout)
                self.assertNotIn(CLEAN_MARKER, result.stderr)


FRONTEND_JEST_STUB = r'''import json, os, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
call_log = Path(os.environ["CALL_LOG"])
idx = len(call_log.read_text(encoding="utf-8").splitlines()) if call_log.exists() else 0
with call_log.open("a", encoding="utf-8") as f:
    f.write(json.dumps({
        "index": idx,
        "args": args,
        "report_path": os.environ.get("ENACT_JEST_ATTEMPT_REPORT"),
    }) + "\n")

fixture_path = Path(os.environ["FIXTURE_DIR"]) / f"inv-{idx}.json"
if fixture_path.exists():
    reporter_args = [a.split("=", 1)[1] for a in args if a.startswith("--reporters=")]
    clean_reporters = [r for r in reporter_args if r.endswith("jest_clean_attempt_reporter.cjs")]
    if clean_reporters:
        node_script = (
            "const fs = require('node:fs');"
            "const Reporter = require(process.argv[1]);"
            "const results = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));"
            "const rep = new Reporter();"
            "rep.onRunComplete(new Set(), results);"
        )
        res = subprocess.run(
            [os.environ["NODE_BIN"], "-e", node_script, clean_reporters[0], str(fixture_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        sys.stdout.write(res.stdout)
        sys.stderr.write(res.stderr)

print(f"PASS frontend invocation {idx}")
sys.exit(int(os.environ.get(f"EXIT_INV_{idx}", "0")))
'''


@unittest.skipUnless(NODE_BIN is not None, "needs node")
class FrontendCleanAttemptReporterTest(unittest.TestCase):
    def _run_frontend(
        self,
        fixtures: list[dict | None],
        *,
        targets: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            scripts = root / "showcase/scripts"
            scripts.mkdir(parents=True)
            runner = scripts / "run_frontend_tests.sh"
            runner.write_text(FRONTEND_RUNNER.read_text(encoding="utf-8"), encoding="utf-8")
            runner.chmod(0o755)
            (scripts / "jest_clean_attempt_reporter.cjs").write_text(
                REPORTER.read_text(encoding="utf-8"), encoding="utf-8"
            )

            frontend_dir = root / "frontend"
            frontend_dir.mkdir(parents=True)
            (frontend_dir / "jest.config.js").write_text("module.exports = {};\n", encoding="utf-8")

            bin_dir = root / "bin"
            bin_dir.mkdir()
            jest_stub = bin_dir / "jest"
            jest_stub.write_text(f"#!{sys.executable}\n" + FRONTEND_JEST_STUB, encoding="utf-8")
            jest_stub.chmod(0o755)

            realpath_stub = bin_dir / "realpath"
            realpath_stub.write_text('#!/usr/bin/env bash\necho "${!#}"\n', encoding="utf-8")
            realpath_stub.chmod(0o755)

            fake_enact = bin_dir / "fake-enact"
            fake_enact.write_text(
                "#!/usr/bin/env bash\n"
                'while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
                '[ "$#" -gt 0 ] && shift\n'
                'exec "$@"\n',
                encoding="utf-8",
            )
            fake_enact.chmod(0o755)

            recorders_dir = root / "recorders/js"
            recorders_dir.mkdir(parents=True)
            (recorders_dir / "jest-attribution.cjs").write_text("", encoding="utf-8")
            (recorders_dir / "jest-marker.cjs").write_text("", encoding="utf-8")

            fixture_dir = root / "fixtures"
            fixture_dir.mkdir()
            for idx, payload in enumerate(fixtures):
                if payload is not None:
                    (fixture_dir / f"inv-{idx}.json").write_text(
                        json.dumps(payload), encoding="utf-8"
                    )

            cmd = ["bash", str(runner)]
            if targets is not None:
                for rel in targets:
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("test()\n", encoding="utf-8")
                targets_file = root / "targets.txt"
                targets_file.write_text("\n".join(targets) + "\n", encoding="utf-8")
                cmd.append(f"@{targets_file}")

            log = root / "calls.jsonl"
            node_dir = str(Path(NODE_BIN).parent)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("ENACT_", "ENVE_", "JEST_"))}
            env.update(
                PATH=f"{bin_dir}:{node_dir}:{env['PATH']}",
                NODE_BIN=NODE_BIN,
                CALL_LOG=str(log),
                FIXTURE_DIR=str(fixture_dir),
                ENACT_EXE=str(fake_enact),
                ENACT_RECORDERS_DIR=str(root / "recorders"),
            )
            if extra_env:
                for k, v in extra_env.items():
                    if k == "ENACT_FOOTPRINT_DIR" and v == "__AUTO__":
                        fp = root / "fp"
                        fp.mkdir(exist_ok=True)
                        env[k] = str(fp)
                    else:
                        env[k] = v

            result = subprocess.run(
                cmd,
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
            )
            calls = (
                [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                if log.exists()
                else []
            )
            return result, calls

    def test_frontend_clean_single_attempt_emits_marker_once(self) -> None:
        clean = make_result(
            "frontend/src/a.test.tsx",
            [{"fullName": "renders", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, calls = self._run_frontend([clean], targets=["frontend/src/a.test.tsx"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--reporters=default", calls[0]["args"])
        self.assertEqual(result.stdout.count(CLEAN_MARKER), 1, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)

    def test_frontend_retry_suppresses_marker(self) -> None:
        retried = make_result(
            "frontend/src/flaky.test.tsx",
            [{"fullName": "flaky recovers", "status": "passed", "invocations": 2, "retryReasons": []}],
        )
        result, calls = self._run_frontend([retried], targets=["frontend/src/flaky.test.tsx"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn(CLEAN_MARKER, result.stdout)
        self.assertNotIn(CLEAN_MARKER, result.stderr)

    def test_frontend_traced_plus_batched_shard_aggregates_all_invocations(self) -> None:
        clean_0 = make_result(
            "frontend/src/t0.test.tsx",
            [{"fullName": "t0", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        clean_1 = make_result(
            "frontend/src/t1.test.tsx",
            [{"fullName": "t1", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        env = {
            "ENACT_FOOTPRINT_DIR": "__AUTO__",
            "ENACT_FRONTEND_FORCE_TRACE": "Linux",
            "ENACT_RECORD": "auto",
            "ENACT_MAX_AUTO_TRACE_FILES": "1",
        }
        result, calls = self._run_frontend(
            [clean_0, clean_1],
            targets=["frontend/src/t0.test.tsx", "frontend/src/t1.test.tsx"],
            extra_env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotEqual(calls[0]["report_path"], calls[1]["report_path"])
        self.assertEqual(result.stdout.count(CLEAN_MARKER), 1, result.stdout)

        # If the batched second invocation retried, marker must be suppressed across the shard.
        retried_1 = make_result(
            "frontend/src/t1.test.tsx",
            [{"fullName": "t1 flaky", "status": "passed", "invocations": 2, "retryReasons": []}],
        )
        result2, calls2 = self._run_frontend(
            [clean_0, retried_1],
            targets=["frontend/src/t0.test.tsx", "frontend/src/t1.test.tsx"],
            extra_env=env,
        )
        self.assertEqual(result2.returncode, 0, result2.stdout + result2.stderr)
        self.assertEqual(len(calls2), 2, calls2)
        self.assertNotIn(CLEAN_MARKER, result2.stdout)

    def test_frontend_batched_marker_mode_emits_marker_when_clean(self) -> None:
        clean = make_result(
            "frontend/src/t0.test.tsx",
            [{"fullName": "t0", "status": "passed", "invocations": 1, "retryReasons": []}],
        )
        result, calls = self._run_frontend(
            [clean],
            targets=["frontend/src/t0.test.tsx"],
            extra_env={
                "ENACT_FOOTPRINT_DIR": "__AUTO__",
                "ENACT_FRONTEND_FORCE_TRACE": "Linux",
                "ENACT_JEST_BATCHED_MARKER": "1",
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(result.stdout.count(CLEAN_MARKER), 1, result.stdout)


if __name__ == "__main__":
    unittest.main()

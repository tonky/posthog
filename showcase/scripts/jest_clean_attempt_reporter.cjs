'use strict';

const fs = require('node:fs');
const path = require('node:path');

const SCHEMA_VERSION = 1;
const CLEAN_MARKER = '__ENACT_CLEAN_FIRST_ATTEMPT__';
const TARGET_MS_PREFIX = '__ENACT_TARGET_MS__';
const SKIPPED_STATUSES = new Set(['pending', 'skipped', 'todo', 'disabled']);

function isPositiveInteger(value) {
  return typeof value === 'number' && Number.isFinite(value) && Number.isInteger(value) && value >= 1;
}

function summarizeResults(results) {
  const rawFiles = Array.isArray(results?.testResults) ? results.testResults : [];
  const files = [];
  let executedAssertions = 0;
  let allInvocationsPresent = true;
  let allSingleInvocation = true;
  let anyAllSkippedFile = false;

  if (rawFiles.length === 0) {
    anyAllSkippedFile = true;
    allInvocationsPresent = false;
    allSingleInvocation = false;
  }

  for (const fileResult of rawFiles) {
    const rawAssertions = Array.isArray(fileResult?.testResults) ? fileResult.testResults : [];
    const assertions = [];
    let passedInFile = 0;
    let failedInFile = 0;
    let pendingInFile = 0;

    for (const assertion of rawAssertions) {
      const status = typeof assertion?.status === 'string' ? assertion.status : 'unknown';
      const retryReasons = Array.isArray(assertion?.retryReasons)
        ? assertion.retryReasons.map((reason) => String(reason).slice(0, 256))
        : [];
      const hasValidInvocations = isPositiveInteger(assertion?.invocations);
      const invocations = hasValidInvocations ? assertion.invocations : null;

      if (SKIPPED_STATUSES.has(status)) {
        pendingInFile += 1;
      } else {
        executedAssertions += 1;
        if (status === 'passed') {
          passedInFile += 1;
        } else {
          failedInFile += 1;
        }
        if (!hasValidInvocations) {
          allInvocationsPresent = false;
          allSingleInvocation = false;
        } else if (invocations !== 1 || retryReasons.length > 0) {
          allSingleInvocation = false;
        }
      }

      assertions.push({
        fullName: String(assertion?.fullName ?? assertion?.title ?? ''),
        status,
        invocations,
        retryReasons,
      });
    }

    const hasExecError = fileResult?.testExecError != null;
    if (hasExecError) {
      allSingleInvocation = false;
    }
    const allSkipped =
      fileResult?.skipped === true || (!hasExecError && passedInFile === 0 && failedInFile === 0);
    if (allSkipped) {
      anyAllSkippedFile = true;
    }

    files.push({
      testFilePath: String(fileResult?.testFilePath ?? ''),
      skipped: Boolean(fileResult?.skipped),
      testExecError: hasExecError,
      numPassingTests: passedInFile,
      numFailingTests: failedInFile,
      numPendingTests: pendingInFile,
      allSkipped,
      assertions,
    });
  }

  if (executedAssertions === 0) {
    allInvocationsPresent = false;
    allSingleInvocation = false;
  }

  const numFailedTests = Number(results?.numFailedTests ?? 0);
  const numFailedTestSuites = Number(results?.numFailedTestSuites ?? 0);
  const numRuntimeErrorTestSuites = Number(results?.numRuntimeErrorTestSuites ?? 0);
  const snapshotFailure = Boolean(results?.snapshot?.failure);
  const wasInterrupted = Boolean(results?.wasInterrupted);
  const hasRunExecError = results?.runExecError != null;
  // Jest 30 (@jest/core TestScheduler) initializes `aggregatedResults.success = false` and only
  // computes `aggregatedResults.success = !(anyTestFailures || snapshot.failure || anyReporterErrors)`
  // *after* `onRunComplete` returns. Derive success from the populated failure indicators instead
  // of reading the not-yet-computed `results.success` field.
  const derivedSuccess =
    numFailedTests === 0 &&
    numFailedTestSuites === 0 &&
    numRuntimeErrorTestSuites === 0 &&
    !snapshotFailure &&
    !wasInterrupted &&
    !hasRunExecError;

  return {
    schema_version: SCHEMA_VERSION,
    numTotalTests: Number(results?.numTotalTests ?? 0),
    numPassedTests: Number(results?.numPassedTests ?? 0),
    numFailedTests,
    numPendingTests: Number(results?.numPendingTests ?? 0),
    numTodoTests: Number(results?.numTodoTests ?? 0),
    numFailedTestSuites,
    numRuntimeErrorTestSuites,
    snapshot_failure: snapshotFailure,
    was_interrupted: wasInterrupted,
    has_run_exec_error: hasRunExecError,
    success: derivedSuccess,
    all_invocations_present: allInvocationsPresent,
    all_single_invocation: allSingleInvocation,
    any_all_skipped_file: anyAllSkippedFile,
    files,
  };
}

function resolveRepoRoot() {
  const configured = process.env.ENACT_JEST_REPO_ROOT || process.env.ENACT_REPO_ROOT;
  return path.resolve(configured || path.join(__dirname, '..', '..'));
}

function tryRealpath(targetPath) {
  try {
    return fs.realpathSync(targetPath);
  } catch {
    return null;
  }
}

function toRepoRelativePosix(repoRoot, testFilePath) {
  const resolvedRoot = path.resolve(repoRoot);
  const candidates = [[resolvedRoot, testFilePath]];
  const realRoot = tryRealpath(resolvedRoot);
  const realFile = tryRealpath(testFilePath);
  if (realRoot && realFile && (realRoot !== resolvedRoot || realFile !== testFilePath)) {
    candidates.push([realRoot, realFile]);
  }
  for (const [root, file] of candidates) {
    const rel = path.relative(root, file).split(path.sep).join('/');
    if (rel && rel !== '..' && !rel.startsWith('../') && !path.isAbsolute(rel)) {
      return rel;
    }
  }
  return '';
}

function emitTargetTimings(results, repoRoot = resolveRepoRoot()) {
  const rawFiles = Array.isArray(results?.testResults) ? results.testResults : [];
  for (const fileResult of rawFiles) {
    if (!fileResult || fileResult.skipped || fileResult.testExecError != null) {
      continue;
    }
    const testFilePath = typeof fileResult.testFilePath === 'string' ? fileResult.testFilePath : '';
    if (!testFilePath) {
      continue;
    }
    const perf = fileResult.perfStats;
    let runtimeMs = perf && typeof perf.runtime === 'number' && Number.isFinite(perf.runtime)
      ? perf.runtime
      : perf && typeof perf.end === 'number' && typeof perf.start === 'number' && Number.isFinite(perf.end - perf.start)
        ? perf.end - perf.start
        : null;
    if (runtimeMs == null || runtimeMs < 0) {
      continue;
    }
    const ms = Math.max(1, Math.round(runtimeMs));
    const relPath = toRepoRelativePosix(repoRoot, testFilePath);
    if (relPath) {
      process.stdout.write(`${TARGET_MS_PREFIX}\t${relPath}\t${ms}\n`);
    }
  }
}

class EnactJestCleanAttemptReporter {
  onRunComplete(_testContexts, results) {
    emitTargetTimings(results);
    const outPath = process.env.ENACT_JEST_ATTEMPT_REPORT;
    if (!outPath) {
      return;
    }
    const summary = summarizeResults(results);
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    const tmpPath = `${outPath}.tmp.${process.pid}`;
    fs.writeFileSync(tmpPath, `${JSON.stringify(summary)}\n`, 'utf8');
    fs.renameSync(tmpPath, outPath);
  }
}

function isCleanReport(report) {
  if (!report || typeof report !== 'object') return false;
  if (report.schema_version !== SCHEMA_VERSION) return false;
  if (report.success !== true) return false;
  if (report.snapshot_failure === true) return false;
  if (report.was_interrupted === true) return false;
  if (report.has_run_exec_error === true) return false;
  if (report.all_invocations_present !== true) return false;
  if (report.all_single_invocation !== true) return false;
  if (report.any_all_skipped_file !== false) return false;
  if (report.numFailedTests !== 0) return false;
  if (report.numFailedTestSuites !== 0) return false;
  if (report.numRuntimeErrorTestSuites !== 0) return false;
  if (typeof report.numPassedTests !== 'number' || report.numPassedTests <= 0) return false;
  if (!Array.isArray(report.files) || report.files.length === 0) return false;
  return true;
}

function evaluateShardReports(expectedInvocations, reportPaths) {
  if (!isPositiveInteger(expectedInvocations)) {
    return { clean: false, reason: 'invalid_expected_invocations' };
  }
  if (!Array.isArray(reportPaths) || reportPaths.length !== expectedInvocations) {
    return { clean: false, reason: 'invocation_count_mismatch' };
  }

  let totalPassed = 0;
  for (const reportPath of reportPaths) {
    if (!reportPath || !fs.existsSync(reportPath)) {
      return { clean: false, reason: 'missing_report' };
    }
    let report;
    try {
      report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
    } catch {
      return { clean: false, reason: 'invalid_json' };
    }
    if (!isCleanReport(report)) {
      return { clean: false, reason: 'unclean_report' };
    }
    totalPassed += report.numPassedTests;
  }

  if (totalPassed <= 0) {
    return { clean: false, reason: 'no_passed_tests' };
  }
  return { clean: true, reason: 'clean' };
}

EnactJestCleanAttemptReporter.summarizeResults = summarizeResults;
EnactJestCleanAttemptReporter.isCleanReport = isCleanReport;
EnactJestCleanAttemptReporter.evaluateShardReports = evaluateShardReports;
EnactJestCleanAttemptReporter.emitTargetTimings = emitTargetTimings;
EnactJestCleanAttemptReporter.resolveRepoRoot = resolveRepoRoot;
EnactJestCleanAttemptReporter.toRepoRelativePosix = toRepoRelativePosix;
EnactJestCleanAttemptReporter.CLEAN_MARKER = CLEAN_MARKER;
EnactJestCleanAttemptReporter.TARGET_MS_PREFIX = TARGET_MS_PREFIX;

module.exports = EnactJestCleanAttemptReporter;

if (require.main === module) {
  const args = process.argv.slice(2);
  if (args[0] === '--aggregate') {
    const expected = Number(args[1]);
    const reportPaths = args.slice(2);
    const verdict = evaluateShardReports(expected, reportPaths);
    if (verdict.clean) {
      process.stdout.write(`${CLEAN_MARKER}\n`);
    }
  } else {
    process.stderr.write(
      'Usage: jest_clean_attempt_reporter.cjs --aggregate <expected_count> <report_file>...\n'
    );
    process.exitCode = 64;
  }
}

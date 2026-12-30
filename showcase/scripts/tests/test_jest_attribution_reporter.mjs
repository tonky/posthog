import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const runNodejsPath = path.resolve(__dirname, '..', 'run_nodejs_tests.sh');

const CORE_FILTER = '^(?!.*through the hog and dead letter workers)';
const HOG_FILTER = 'through the hog and dead letter workers';

function loadReporterClass() {
  const script = fs.readFileSync(runNodejsPath, 'utf8');
  const match = script.match(/cat >"\$reporter" <<'JEST_REPORTER'\n([\s\S]*?)\nJEST_REPORTER/);
  assert.ok(match, 'expected JEST_REPORTER heredoc in run_nodejs_tests.sh');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'jest-attr-reporter-'));
  const file = path.join(dir, 'reporter.cjs');
  fs.writeFileSync(file, match[1], 'utf8');
  const require = createRequire(import.meta.url);
  const Reporter = require(file);
  return { Reporter, cleanup: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

function runCase({ globalConfig, envPattern, result }) {
  const { Reporter, cleanup } = loadReporterClass();
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'jest-attr-out-'));
  const outFile = path.join(outDir, 'skips.jsonl');
  const prevSkips = process.env.ENACT_SKIPS_FILE;
  const prevPattern = process.env.ENACT_JEST_TEST_NAME_PATTERN;
  try {
    process.env.ENACT_SKIPS_FILE = outFile;
    if (envPattern === undefined) {
      delete process.env.ENACT_JEST_TEST_NAME_PATTERN;
    } else {
      process.env.ENACT_JEST_TEST_NAME_PATTERN = envPattern;
    }
    const reporter = new Reporter(globalConfig);
    reporter.onTestResult({}, result);
    const error = typeof reporter.getLastError === 'function' ? reporter.getLastError() : undefined;
    const lines = fs.readFileSync(outFile, 'utf8').trim().split('\n');
    assert.equal(lines.length, 1);
    return {
      record: JSON.parse(lines[0]),
      error,
      exitCode: error instanceof Error || result.testExecError != null || result.numFailingTests > 0 ? 1 : 0,
    };
  } finally {
    if (prevSkips === undefined) delete process.env.ENACT_SKIPS_FILE;
    else process.env.ENACT_SKIPS_FILE = prevSkips;
    if (prevPattern === undefined) delete process.env.ENACT_JEST_TEST_NAME_PATTERN;
    else process.env.ENACT_JEST_TEST_NAME_PATTERN = prevPattern;
    fs.rmSync(outDir, { recursive: true, force: true });
    cleanup();
  }
}

const FILE = '/repo/nodejs/src/cdp/batch-quarantine-e2e.serial.test.ts';

test('unfiltered pass reports passed and skipped=false with exitCode=0', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: {},
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core case' },
        { status: 'passed', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.deepEqual(record, { target: FILE, outcome: 'passed', skipped: false, reads: [] });
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('complementary core filter excludes only out-of-scope hog pending results', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.deepEqual(record, { target: FILE, outcome: 'passed', skipped: false, reads: [] });
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('complementary hog filter excludes only out-of-scope core pending results', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: HOG_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'pending', fullName: 'core' },
        { status: 'passed', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.deepEqual(record, { target: FILE, outcome: 'passed', skipped: false, reads: [] });
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('real in-scope it.skip in core half keeps skipped=true without failing Jest', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core pass' },
        { status: 'pending', fullName: 'core skipped' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('real in-scope it.skip in hog half keeps skipped=true without failing Jest', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: HOG_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'pending', fullName: 'core' },
        { status: 'passed', fullName: 'through the hog and dead letter workers pass' },
        { status: 'pending', fullName: 'through the hog and dead letter workers skipped' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('matched-but-all-skipped in-scope case stays distinct from zero-match (no getLastError)', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'pending', fullName: 'core skipped' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.deepEqual(record, { target: FILE, outcome: 'skipped', skipped: true, reads: [] });
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('todo stays conservative even when fullName does not match filter', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'todo', fullName: 'through the hog and dead letter workers todo' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('missing fullName on pending test stays conservative', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'pending' },
        { status: 'pending', fullName: '' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('invalid regex falls back to conservative unfiltered behavior', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: '[unclosed' },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('whole-file skip without assertion results stays skipped without zero-match error', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      skipped: true,
      numFailingTests: 0,
      testResults: [],
    },
  });
  assert.equal(record.outcome, 'skipped');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('empty testResults on non-skipped file stays conservative (skipped=true, outcome=skipped)', () => {
  const unfiltered = runCase({
    globalConfig: {},
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [],
    },
  });
  assert.deepEqual(unfiltered.record, { target: FILE, outcome: 'skipped', skipped: true, reads: [] });
  assert.equal(unfiltered.error, undefined);
  assert.equal(unfiltered.exitCode, 0);

  const filtered = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [],
    },
  });
  assert.deepEqual(filtered.record, { target: FILE, outcome: 'skipped', skipped: true, reads: [] });
  assert.ok(filtered.error instanceof Error);
  assert.match(filtered.error.message, /matched zero in-scope tests/);
  assert.equal(filtered.exitCode, 1);
});

test('all-filtered run matching nothing in file stays conservative AND fails Jest via getLastError', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: 'definitely-no-matching-test-name' },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'pending', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.deepEqual(record, { target: FILE, outcome: 'skipped', skipped: true, reads: [] });
  assert.ok(error instanceof Error);
  assert.match(error.message, /matched zero in-scope tests/);
  assert.equal(exitCode, 1);
});

test('failures are never hidden when filter is active', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: CORE_FILTER },
    result: {
      testFilePath: FILE,
      numFailingTests: 1,
      testResults: [
        { status: 'failed', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.equal(record.outcome, 'failed');
  assert.equal(record.skipped, false);
  assert.equal(error, undefined);
  assert.equal(exitCode, 1);
});

test('case-insensitive regex matching matches Jest semantics', () => {
  const { record, error, exitCode } = runCase({
    globalConfig: { testNamePattern: 'Through The Hog' },
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'through the hog pass' },
        { status: 'pending', fullName: 'THROUGH THE HOG skipped' },
      ],
    },
  });
  assert.equal(record.outcome, 'passed');
  assert.equal(record.skipped, true);
  assert.equal(error, undefined);
  assert.equal(exitCode, 0);
});

test('ignores outer ENACT_JEST_TEST_NAME_PATTERN env var when globalConfig omits testNamePattern', () => {
  const fromEnvOnly = runCase({
    globalConfig: {},
    envPattern: CORE_FILTER,
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.equal(fromEnvOnly.record.outcome, 'passed');
  assert.equal(fromEnvOnly.record.skipped, true);
  assert.equal(fromEnvOnly.error, undefined);
  assert.equal(fromEnvOnly.exitCode, 0);

  const explicitEmpty = runCase({
    globalConfig: { testNamePattern: '' },
    envPattern: CORE_FILTER,
    result: {
      testFilePath: FILE,
      numFailingTests: 0,
      testResults: [
        { status: 'passed', fullName: 'core' },
        { status: 'pending', fullName: 'through the hog and dead letter workers worker' },
      ],
    },
  });
  assert.equal(explicitEmpty.record.outcome, 'passed');
  assert.equal(explicitEmpty.record.skipped, true);
  assert.equal(explicitEmpty.error, undefined);
  assert.equal(explicitEmpty.exitCode, 0);
});

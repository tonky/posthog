import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..', '..', '..');
const require = createRequire(import.meta.url);
const Reporter = require(path.join(repoRoot, 'showcase', 'scripts', 'jest_clean_attempt_reporter.cjs'));

function captureStdout(fn) {
  const chunks = [];
  const origWrite = process.stdout.write.bind(process.stdout);
  process.stdout.write = (chunk) => {
    chunks.push(typeof chunk === 'string' ? chunk : chunk.toString('utf8'));
    return true;
  };
  try {
    fn();
  } finally {
    process.stdout.write = origWrite;
  }
  return chunks.join('');
}

function withEnvAndCwd(cwd, envOverrides, fn) {
  const prevCwd = process.cwd();
  const prevEnv = new Map();
  for (const [key, val] of Object.entries(envOverrides)) {
    prevEnv.set(key, Object.prototype.hasOwnProperty.call(process.env, key) ? process.env[key] : undefined);
    if (val === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = val;
    }
  }
  try {
    process.chdir(cwd);
    return fn();
  } finally {
    process.chdir(prevCwd);
    for (const [key, val] of prevEnv.entries()) {
      if (val === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = val;
      }
    }
  }
}

test('resolveRepoRoot defaults to two directories above showcase/scripts', () => {
  withEnvAndCwd(
    path.join(repoRoot, 'nodejs'),
    { ENACT_JEST_REPO_ROOT: undefined, ENACT_REPO_ROOT: undefined },
    () => {
      assert.equal(Reporter.resolveRepoRoot(), repoRoot);
    },
  );
});

test('emits repo-relative POSIX paths when cwd is nodejs/ or frontend/', () => {
  const reporter = new Reporter();
  const nodejsTest = path.join(repoRoot, 'nodejs', 'src', 'cdp', 'example.test.ts');
  const frontendTest = path.join(repoRoot, 'frontend', 'src', 'lib', 'utils.test.ts');

  const nodeOutput = withEnvAndCwd(
    path.join(repoRoot, 'nodejs'),
    {
      ENACT_JEST_ATTEMPT_REPORT: undefined,
      ENACT_JEST_REPO_ROOT: undefined,
      ENACT_REPO_ROOT: undefined,
    },
    () =>
      captureStdout(() =>
        reporter.onRunComplete([], {
          testResults: [
            { testFilePath: nodejsTest, perfStats: { runtime: 123.4 } },
            { testFilePath: 'src/relative.test.ts', perfStats: { start: 100, end: 145 } },
            { testFilePath: '/outside/other.test.ts', perfStats: { runtime: 50 } },
          ],
        }),
      ),
  );
  assert.equal(
    nodeOutput,
    [
      '__ENACT_TARGET_MS__\tnodejs/src/cdp/example.test.ts\t123',
      '__ENACT_TARGET_MS__\tnodejs/src/relative.test.ts\t45',
    ].join('\n') + '\n',
  );

  const frontendOutput = withEnvAndCwd(
    path.join(repoRoot, 'frontend'),
    {
      ENACT_JEST_ATTEMPT_REPORT: undefined,
      ENACT_JEST_REPO_ROOT: undefined,
      ENACT_REPO_ROOT: undefined,
    },
    () =>
      captureStdout(() =>
        reporter.onRunComplete([], {
          testResults: [
            { testFilePath: frontendTest, perfStats: { runtime: 88 } },
            { testFilePath: 'src/relative.test.ts', perfStats: { runtime: 12 } },
          ],
        }),
      ),
  );
  assert.equal(
    frontendOutput,
    [
      '__ENACT_TARGET_MS__\tfrontend/src/lib/utils.test.ts\t88',
      '__ENACT_TARGET_MS__\tfrontend/src/relative.test.ts\t12',
    ].join('\n') + '\n',
  );
});

test('handles symlinked repo root, ENACT_JEST_REPO_ROOT override, and ..-prefixed filenames', () => {
  const tmpBase = fs.mkdtempSync(path.join(os.tmpdir(), 'enact-jest-relpath-'));
  try {
    const realRepo = path.join(tmpBase, 'real-repo');
    const linkRepo = path.join(tmpBase, 'link-repo');
    const realFile = path.join(realRepo, 'nodejs', 'src', 'a.test.ts');
    const dotDotFile = path.join(realRepo, '..leading.test.ts');
    fs.mkdirSync(path.dirname(realFile), { recursive: true });
    fs.writeFileSync(realFile, '', 'utf8');
    fs.writeFileSync(dotDotFile, '', 'utf8');
    fs.symlinkSync(realRepo, linkRepo);

    assert.equal(Reporter.toRepoRelativePosix(linkRepo, realFile), 'nodejs/src/a.test.ts');
    assert.equal(Reporter.toRepoRelativePosix(realRepo, dotDotFile), '..leading.test.ts');
    assert.equal(Reporter.toRepoRelativePosix(realRepo, path.join(tmpBase, 'outside.test.ts')), '');

    const out = withEnvAndCwd(
      path.join(realRepo, 'nodejs'),
      { ENACT_JEST_REPO_ROOT: linkRepo, ENACT_REPO_ROOT: undefined },
      () =>
        captureStdout(() =>
          Reporter.emitTargetTimings({
            testResults: [{ testFilePath: realFile, perfStats: { runtime: 0 } }],
          }),
        ),
    );
    assert.equal(out, '__ENACT_TARGET_MS__\tnodejs/src/a.test.ts\t1\n');
  } finally {
    fs.rmSync(tmpBase, { recursive: true, force: true });
  }
});

import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { stripFrontendSourcemaps } from '../strip_frontend_sourcemaps.mjs'

const SCRIPT_PATH = fileURLToPath(new URL('../strip_frontend_sourcemaps.mjs', import.meta.url))

function withTempDist(files, fn) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'strip-sourcemaps-test-'))
    try {
        for (const [rel, content] of Object.entries(files)) {
            const full = path.join(dir, rel)
            fs.mkdirSync(path.dirname(full), { recursive: true })
            fs.writeFileSync(full, content, 'utf8')
        }
        return fn(dir)
    } finally {
        fs.rmSync(dir, { recursive: true, force: true })
    }
}

test('strips JS and CSS trailing directives, hashless copies, and nested relative paths', () => {
    withTempDist(
        {
            'app-ABC.js': 'console.log("app");\n//# sourceMappingURL=app-ABC.js.map\n',
            'app-ABC.js.map': '{"version":3}',
            // Hashless entrypoint copy pointing to the hashed map (PostHog createHashlessEntrypoints)
            'app.js': 'console.log("app");\n//# sourceMappingURL=app-ABC.js.map\n',
            // Stable chunk pointing via Django STATIC_URL `/static/` (PostHog commonConfig.publicPath)
            'stable-DEF.js': 'export const s = 2;\n//# sourceMappingURL=/static/stable-DEF.js.map\n',
            'stable-DEF.js.map': '{"version":3}',
            'worker.mjs': 'export const x = 1;\n//@ sourceMappingURL=./worker.mjs.map?v=1\n',
            'worker.mjs.map': '{"version":3}',
            'chunk.cjs': 'module.exports = 42;\r\n//# sourceMappingURL=chunk.cjs.map\r\n',
            'chunk.cjs.map': '{"version":3}',
            'toolbar/toolbar-app-XYZ.css': 'body{color:red}\n/*# sourceMappingURL=toolbar-app-XYZ.css.map */\n',
            'toolbar/toolbar-app-XYZ.css.map': '{"version":3}',
            // Promoted CSS one directory up pointing into toolbar/ (PostHog finalizeToolbarBuild)
            'toolbar.css': 'body{color:red}\n/*# sourceMappingURL=toolbar/toolbar-app-XYZ.css.map */\n',
            'exporter.html': '<!doctype html><script src="app.js"></script>\n',
            '.enact-build-key': 'deadbeef\n',
        },
        (dist) => {
            const res = stripFrontendSourcemaps(dist)
            assert.equal(res.removedMaps, 5)
            assert.equal(res.patchedFiles, 7)

            assert.equal(fs.existsSync(path.join(dist, 'app-ABC.js.map')), false)
            assert.equal(fs.existsSync(path.join(dist, 'stable-DEF.js.map')), false)
            assert.equal(fs.existsSync(path.join(dist, 'worker.mjs.map')), false)
            assert.equal(fs.existsSync(path.join(dist, 'chunk.cjs.map')), false)
            assert.equal(fs.existsSync(path.join(dist, 'toolbar/toolbar-app-XYZ.css.map')), false)

            assert.equal(fs.readFileSync(path.join(dist, 'app-ABC.js'), 'utf8'), 'console.log("app");\n')
            assert.equal(fs.readFileSync(path.join(dist, 'app.js'), 'utf8'), 'console.log("app");\n')
            assert.equal(fs.readFileSync(path.join(dist, 'stable-DEF.js'), 'utf8'), 'export const s = 2;\n')
            assert.equal(fs.readFileSync(path.join(dist, 'worker.mjs'), 'utf8'), 'export const x = 1;\n')
            assert.equal(fs.readFileSync(path.join(dist, 'chunk.cjs'), 'utf8'), 'module.exports = 42;\r\n')
            assert.equal(
                fs.readFileSync(path.join(dist, 'toolbar/toolbar-app-XYZ.css'), 'utf8'),
                'body{color:red}\n'
            )
            assert.equal(fs.readFileSync(path.join(dist, 'toolbar.css'), 'utf8'), 'body{color:red}\n')
            // Non-map artifacts stay completely untouched
            assert.equal(
                fs.readFileSync(path.join(dist, 'exporter.html'), 'utf8'),
                '<!doctype html><script src="app.js"></script>\n'
            )
            assert.equal(fs.readFileSync(path.join(dist, '.enact-build-key'), 'utf8'), 'deadbeef\n')
        }
    )
})

test('preserves files without a trailing newline and handles large files beyond tail buffer', () => {
    const bigBody = `const pad = "${'x'.repeat(16384)}";`
    withTempDist(
        {
            'no-eol.js': 'console.log(1);\n//# sourceMappingURL=no-eol.js.map',
            'no-eol.js.map': '{"version":3}',
            'no-eol-crlf.css': 'a{color:#000}\r\n/*# sourceMappingURL=no-eol-crlf.css.map */',
            'no-eol-crlf.css.map': '{"version":3}',
            'big.js': `${bigBody}\n//# sourceMappingURL=big.js.map`,
            'big.js.map': '{"version":3}',
            'only-directive.js': '//# sourceMappingURL=only-directive.js.map',
            'only-directive.js.map': '{"version":3}',
        },
        (dist) => {
            const res = stripFrontendSourcemaps(dist)
            assert.equal(res.removedMaps, 4)
            assert.equal(res.patchedFiles, 4)

            assert.equal(fs.readFileSync(path.join(dist, 'no-eol.js'), 'utf8'), 'console.log(1);')
            assert.equal(fs.readFileSync(path.join(dist, 'no-eol-crlf.css'), 'utf8'), 'a{color:#000}')
            assert.equal(fs.readFileSync(path.join(dist, 'big.js'), 'utf8'), bigBody)
            assert.equal(fs.readFileSync(path.join(dist, 'only-directive.js'), 'utf8'), '')
        }
    )
})

test('preserves sourceMappingURL inside string literals and non-trailing lines', () => {
    const jsWithString =
        'const marker = "//# sourceMappingURL=bundle.js.map";\n' +
        'console.log(marker);\n' +
        '//# sourceMappingURL=bundle.js.map\n'
    const jsOnlyString = 'export const s = "//# sourceMappingURL=fake.js.map";\n'
    const cssWithString =
        'body::after { content: "/*# sourceMappingURL=style.css.map */"; }\n' +
        '/*# sourceMappingURL=style.css.map */\n'
    withTempDist(
        {
            'bundle.js': jsWithString,
            'bundle.js.map': '{"version":3}',
            'only-string.js': jsOnlyString,
            'style.css': cssWithString,
            'style.css.map': '{"version":3}',
        },
        (dist) => {
            const res = stripFrontendSourcemaps(dist)
            assert.equal(res.removedMaps, 2)
            assert.equal(res.patchedFiles, 2)

            assert.equal(
                fs.readFileSync(path.join(dist, 'bundle.js'), 'utf8'),
                'const marker = "//# sourceMappingURL=bundle.js.map";\nconsole.log(marker);\n'
            )
            assert.equal(fs.readFileSync(path.join(dist, 'only-string.js'), 'utf8'), jsOnlyString)
            assert.equal(
                fs.readFileSync(path.join(dist, 'style.css'), 'utf8'),
                'body::after { content: "/*# sourceMappingURL=style.css.map */"; }\n'
            )
        }
    )
})

test('preserves inline data URL sourcemaps in JS and CSS', () => {
    const inlineJs =
        'console.log("inline");\n//# sourceMappingURL=data:application/json;base64,eyJ2ZXJzaW9uIjozfQ==\n'
    const inlineCss =
        'body{margin:0}\n/*# sourceMappingURL=data:application/json;charset=utf-8;base64,eyJ2ZXJzaW9uIjozfQ== */\n'
    // Also test an inline data URL larger than the 4 KiB tail buffer
    const hugeDataUrl = `console.log("huge");\n//# sourceMappingURL=data:application/json;base64,${'A'.repeat(8192)}\n`
    withTempDist(
        {
            'inline.js': inlineJs,
            'inline.css': inlineCss,
            'huge-inline.js': hugeDataUrl,
        },
        (dist) => {
            const res = stripFrontendSourcemaps(dist)
            assert.equal(res.removedMaps, 0)
            assert.equal(res.patchedFiles, 0)

            assert.equal(fs.readFileSync(path.join(dist, 'inline.js'), 'utf8'), inlineJs)
            assert.equal(fs.readFileSync(path.join(dist, 'inline.css'), 'utf8'), inlineCss)
            assert.equal(fs.readFileSync(path.join(dist, 'huge-inline.js'), 'utf8'), hugeDataUrl)
        }
    )
})

test('is idempotent when run repeatedly on an already-stripped dist', () => {
    const inlineJs = 'export const a = 1;\n//# sourceMappingURL=data:application/json;base64,e30=\n'
    withTempDist(
        {
            'app.js': 'export const x = "//# sourceMappingURL=app.js.map";\n//# sourceMappingURL=app.js.map\n',
            'app.js.map': '{"version":3}',
            'inline.js': inlineJs,
        },
        (dist) => {
            const first = stripFrontendSourcemaps(dist)
            assert.equal(first.removedMaps, 1)
            assert.equal(first.patchedFiles, 1)
            const snapApp = fs.readFileSync(path.join(dist, 'app.js'), 'utf8')
            const snapInline = fs.readFileSync(path.join(dist, 'inline.js'), 'utf8')

            const second = stripFrontendSourcemaps(dist)
            assert.equal(second.removedMaps, 0)
            assert.equal(second.patchedFiles, 0)
            assert.equal(fs.readFileSync(path.join(dist, 'app.js'), 'utf8'), snapApp)
            assert.equal(fs.readFileSync(path.join(dist, 'inline.js'), 'utf8'), snapInline)
        }
    )
})

test('fails closed when a trailing directive names a .map file that was not deleted', () => {
    withTempDist(
        {
            'dangling.js': 'console.log(1);\n//# sourceMappingURL=missing.js.map\n',
        },
        (dist) => {
            assert.throws(
                () => stripFrontendSourcemaps(dist),
                /post-strip audit failed.*remaining trailing sourceMappingURL in dangling\.js: missing\.js\.map/s
            )
            // File must NOT have been silently stripped because missing.js.map was not deleted.
            assert.equal(
                fs.readFileSync(path.join(dist, 'dangling.js'), 'utf8'),
                'console.log(1);\n//# sourceMappingURL=missing.js.map\n'
            )
        }
    )
})

test('fails closed when a trailing directive escapes dist or a .map symlink remains', () => {
    withTempDist(
        {
            'escape.js': 'console.log(1);\n//# sourceMappingURL=../outside.js.map\n',
        },
        (dist) => {
            assert.throws(
                () => stripFrontendSourcemaps(dist),
                /post-strip audit failed.*escape\.js: \.\.\/outside\.js\.map/s
            )
        }
    )

    withTempDist(
        {
            'real.txt': 'ok\n',
        },
        (dist) => {
            fs.symlinkSync(path.join(dist, 'real.txt'), path.join(dist, 'stray.js.map'))
            assert.throws(
                () => stripFrontendSourcemaps(dist),
                /post-strip audit failed.*remaining \.map entry: stray\.js\.map/s
            )
        }
    )
})

test('CLI prints summary on success and exits non-zero on audit failure', () => {
    withTempDist(
        {
            'toolbar.js': 'console.log("tb");\n//# sourceMappingURL=toolbar.js.map\n',
            'toolbar.js.map': '{"version":3}',
            'compact.css': 'a{display:block}\n/*# sourceMappingURL=compact.css.map*/\n\n',
            'compact.css.map': '{"version":3}',
        },
        (dist) => {
            const stdout = execFileSync(process.execPath, [SCRIPT_PATH, dist], { encoding: 'utf8' })
            assert.match(stdout, /strip_frontend_sourcemaps: removed_maps=2 .* patched_js_css=2/)
            assert.equal(fs.readFileSync(path.join(dist, 'toolbar.js'), 'utf8'), 'console.log("tb");\n')
            assert.equal(fs.readFileSync(path.join(dist, 'compact.css'), 'utf8'), 'a{display:block}\n')
        }
    )

    withTempDist(
        {
            'dangling.css': 'a{display:block}\n/*# sourceMappingURL=missing.css.map */\n',
        },
        (dist) => {
            assert.throws(
                () => execFileSync(process.execPath, [SCRIPT_PATH, dist], { encoding: 'utf8', stdio: 'pipe' }),
                (err) => {
                    assert.notEqual(err.status, 0)
                    assert.match(String(err.stderr), /post-strip audit failed.*dangling\.css: missing\.css\.map/s)
                    return true
                }
            )
        }
    )
})

test('comp_frontend.cue wires strip helper into build_once inputs, stamped command, and output key', () => {
    const compFrontendPath = path.resolve(path.dirname(SCRIPT_PATH), '../../.enact/comp_frontend.cue')
    const cue = fs.readFileSync(compFrontendPath, 'utf8')

    const cmdMatch = cue.match(/let _frontendBuildCmd = #"(.+)"#$/m)
    assert.ok(cmdMatch, 'expected _frontendBuildCmd in comp_frontend.cue')
    const cmd = cmdMatch[1]
    const [beforeDash, afterDash] = cmd.split(' -- ')
    assert.ok(beforeDash && afterDash, 'expected build_once.sh -- command split')

    assert.match(beforeDash, /frontend\/dist\/\.enact-build-key/)
    assert.match(beforeDash, /showcase\/scripts\/strip_frontend_sourcemaps\.mjs/)

    const idxBuild = afterDash.indexOf('pnpm --filter=@posthog/frontend build')
    const idxStrip = afterDash.indexOf('node showcase/scripts/strip_frontend_sourcemaps.mjs frontend/dist')
    const idxExporter = afterDash.indexOf('test -f frontend/dist/exporter.html')
    const idxToolbar = afterDash.indexOf('test -f frontend/dist/toolbar.js')
    assert.ok(idxBuild >= 0 && idxStrip > idxBuild, 'strip must run after pnpm frontend build')
    assert.ok(idxExporter > idxStrip && idxToolbar > idxStrip, 'exporter.html/toolbar.js checks must run after strip')

    const keyMatch = cue.match(/let _frontendBuildKey = list\.Concat\(\[\[(.*?)\], _frontendBuildProductsInputs/s)
    assert.ok(keyMatch, 'expected _frontendBuildKey in comp_frontend.cue')
    assert.match(keyMatch[1], /"showcase\/scripts\/strip_frontend_sourcemaps\.mjs"/)
})

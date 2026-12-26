// Strip emitted `*.map` files and their matching trailing `sourceMappingURL` directives from
// `frontend/dist` inside `frontend:build` before stamping `.enact-build-key`.
//
// Contract:
// 1. Delete every regular `*.map` file under `distDir` and record its POSIX path relative to `distDir`.
// 2. For every `.js`, `.mjs`, `.cjs`, and `.css` file under `distDir`, inspect ONLY the last
//    non-blank line. If it is a bare JS (`//# sourceMappingURL=...`) or CSS
//    (`/*# sourceMappingURL=... */`) directive naming a map file we deleted in step 1, remove
//    that last line in place while preserving original newline style (LF/CRLF and whether the
//    file had a trailing newline). Never modify `data:` URLs, non-trailing directives, or
//    occurrences inside string literals.
// 3. Re-walk `distDir` and fail closed if any `.map` entry (file or symlink) or any trailing
//    non-`data:` `sourceMappingURL` referencing a `.map` file remains.

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const TAIL_READ_BYTES = 4096

const JS_EXTENSIONS = new Set(['.js', '.mjs', '.cjs'])
const JS_DIRECTIVE_RE = /^[ \t]*\/\/[#@][ \t]*sourceMappingURL=([^\r\n]+?)[ \t]*$/
const CSS_DIRECTIVE_RE = /^[ \t]*\/\*[#@][ \t]*sourceMappingURL=([^\r\n*]+?)[ \t]*\*\/[ \t]*$/

function toPosixRel(rootDir, fullPath) {
    return path.relative(rootDir, fullPath).split(path.sep).join('/')
}

function fileKind(fileName) {
    const ext = path.extname(fileName).toLowerCase()
    if (JS_EXTENSIONS.has(ext)) {
        return 'js'
    }
    if (ext === '.css') {
        return 'css'
    }
    return null
}

/**
 * Inspect the last non-blank line of `filePath` using a bounded tail read when possible.
 * Returns `{ line, newSize }` where `newSize` is the exact byte length to truncate the file to
 * if that last line is removed while preserving trailing newline style.
 */
function inspectLastLine(filePath) {
    const stat = fs.statSync(filePath)
    const size = stat.size
    if (size === 0) {
        return { line: '', newSize: 0 }
    }

    const readLen = Math.min(size, TAIL_READ_BYTES)
    const start = size - readLen
    let buf = Buffer.allocUnsafe(readLen)
    const fd = fs.openSync(filePath, 'r')
    try {
        let offset = 0
        while (offset < readLen) {
            const n = fs.readSync(fd, buf, offset, readLen - offset, start + offset)
            if (n <= 0) {
                break
            }
            offset += n
        }
        if (offset !== readLen) {
            buf = buf.subarray(0, offset)
        }
    } finally {
        fs.closeSync(fd)
    }

    const parsed = parseTailBuffer(buf, start)
    if (parsed !== null) {
        return parsed
    }

    // The last line exceeded TAIL_READ_BYTES (or landed right on a CRLF split at `start`);
    // fall back to reading the entire file so we never mis-slice a line or UTF-8 sequence.
    const fullBuf = fs.readFileSync(filePath)
    return parseTailBuffer(fullBuf, 0)
}

function parseTailBuffer(buf, start) {
    let end = buf.length
    let hasTrailingEol = false

    // Skip any trailing blank lines at EOF while remembering whether the file ended with an EOL.
    while (end > 0) {
        let lineEnd = end
        let sawEol = false
        if (lineEnd >= 2 && buf[lineEnd - 2] === 0x0d && buf[lineEnd - 1] === 0x0a) {
            lineEnd -= 2
            sawEol = true
        } else if (buf[lineEnd - 1] === 0x0a) {
            lineEnd -= 1
            sawEol = true
        }
        if (sawEol && end === buf.length) {
            hasTrailingEol = true
        }

        const prevLf = lineEnd > 0 ? buf.lastIndexOf(0x0a, lineEnd - 1) : -1
        if (start > 0 && prevLf === -1) {
            return null
        }
        const lineStart = prevLf + 1
        let isBlank = true
        for (let i = lineStart; i < lineEnd; i += 1) {
            const b = buf[i]
            if (b !== 0x20 && b !== 0x09 && b !== 0x0d) {
                isBlank = false
                break
            }
        }
        if (isBlank && prevLf >= 0) {
            end = prevLf + 1
            continue
        }
        if (isBlank && prevLf === -1) {
            return { line: '', newSize: 0 }
        }

        // If we are going to drop the preceding `\r\n` (when `!hasTrailingEol`) and `prevLf === 0`
        // in a partial tail buffer, we cannot see the byte before `start`.
        if (start > 0 && prevLf === 0 && !hasTrailingEol) {
            return null
        }

        const line = buf.subarray(lineStart, lineEnd).toString('utf8')
        let newSize
        if (prevLf === -1) {
            newSize = 0
        } else if (hasTrailingEol) {
            // Keep the newline terminating the preceding line (preserving LF or CRLF).
            newSize = start + prevLf + 1
        } else {
            // Original file had no trailing newline; drop the line break before the last line too.
            const sepStart = prevLf > 0 && buf[prevLf - 1] === 0x0d ? prevLf - 1 : prevLf
            newSize = start + sepStart
        }
        return { line, newSize }
    }

    return { line: '', newSize: 0 }
}

export function parseDirective(line, kind) {
    const match = kind === 'js' ? JS_DIRECTIVE_RE.exec(line) : CSS_DIRECTIVE_RE.exec(line)
    if (!match) {
        return null
    }
    return match[1].trim()
}

const STATIC_URL_PREFIX = '/static/'

export function classifySourceMapUrl(fileRel, rawUrl) {
    if (/^data:/i.test(rawUrl)) {
        return { kind: 'data', url: rawUrl }
    }
    const cleanUrl = rawUrl.split(/[?#]/, 1)[0]
    let decoded = cleanUrl
    try {
        decoded = decodeURIComponent(cleanUrl)
    } catch {
        decoded = cleanUrl
    }
    const isMapRef = decoded.toLowerCase().endsWith('.map')
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(decoded)) {
        return { kind: 'external', url: rawUrl, isMapRef }
    }
    let resolved
    if (decoded.startsWith('/')) {
        // PostHog's esbuild commonConfig sets publicPath='/static' (Django STATIC_URL='/static/'),
        // so writeStableChunks / minifySeparately emit `/static/<rel>.map` rooted at frontend/dist.
        if (!decoded.startsWith(STATIC_URL_PREFIX)) {
            return { kind: 'external_or_absolute', url: rawUrl, isMapRef }
        }
        resolved = path.posix.normalize(decoded.slice(STATIC_URL_PREFIX.length))
    } else {
        const fileDir = path.posix.dirname(fileRel)
        resolved = path.posix.normalize(path.posix.join(fileDir, decoded))
    }
    if (resolved === '..' || resolved.startsWith('../')) {
        return { kind: 'outside_dist', url: rawUrl, isMapRef }
    }
    return { kind: 'relative', url: rawUrl, relPath: resolved, isMapRef }
}

function collectEntries(rootDir) {
    const mapFiles = []
    const assetFiles = []
    const stack = [rootDir]
    while (stack.length > 0) {
        const dir = stack.pop()
        const entries = fs.readdirSync(dir, { withFileTypes: true })
        entries.sort((a, b) => a.name.localeCompare(b.name))
        for (const entry of entries) {
            const fullPath = path.join(dir, entry.name)
            if (entry.isDirectory()) {
                stack.push(fullPath)
            } else if (entry.isFile()) {
                if (entry.name.endsWith('.map')) {
                    mapFiles.push(fullPath)
                } else {
                    const kind = fileKind(entry.name)
                    if (kind !== null) {
                        assetFiles.push({ fullPath, kind })
                    }
                }
            }
        }
    }
    return { mapFiles, assetFiles }
}

function auditDist(rootDir) {
    const violations = []
    const stack = [rootDir]
    while (stack.length > 0) {
        const dir = stack.pop()
        const entries = fs.readdirSync(dir, { withFileTypes: true })
        entries.sort((a, b) => a.name.localeCompare(b.name))
        for (const entry of entries) {
            const fullPath = path.join(dir, entry.name)
            const rel = toPosixRel(rootDir, fullPath)
            if (entry.name.endsWith('.map')) {
                violations.push(`remaining .map entry: ${rel}`)
                continue
            }
            if (entry.isDirectory()) {
                stack.push(fullPath)
            } else if (entry.isFile()) {
                const kind = fileKind(entry.name)
                if (kind === null) {
                    continue
                }
                const { line } = inspectLastLine(fullPath)
                const rawUrl = parseDirective(line, kind)
                if (rawUrl === null) {
                    continue
                }
                const classified = classifySourceMapUrl(rel, rawUrl)
                if (classified.kind !== 'data' && classified.isMapRef) {
                    violations.push(`remaining trailing sourceMappingURL in ${rel}: ${rawUrl}`)
                }
            }
        }
    }
    return violations
}

export function stripFrontendSourcemaps(distDir) {
    const rootDir = path.resolve(distDir)
    let rootStat
    try {
        rootStat = fs.statSync(rootDir)
    } catch (err) {
        throw new Error(`strip_frontend_sourcemaps: cannot access ${rootDir}: ${err.message}`)
    }
    if (!rootStat.isDirectory()) {
        throw new Error(`strip_frontend_sourcemaps: not a directory: ${rootDir}`)
    }

    const startNs = process.hrtime.bigint()
    const { mapFiles, assetFiles } = collectEntries(rootDir)

    const deletedMaps = new Set()
    let removedMapBytes = 0
    for (const mapPath of mapFiles) {
        removedMapBytes += fs.statSync(mapPath).size
        fs.unlinkSync(mapPath)
        deletedMaps.add(toPosixRel(rootDir, mapPath))
    }

    let patchedFiles = 0
    for (const { fullPath, kind } of assetFiles) {
        const { line, newSize } = inspectLastLine(fullPath)
        const rawUrl = parseDirective(line, kind)
        if (rawUrl === null) {
            continue
        }
        const rel = toPosixRel(rootDir, fullPath)
        const classified = classifySourceMapUrl(rel, rawUrl)
        if (classified.kind === 'relative' && deletedMaps.has(classified.relPath)) {
            fs.truncateSync(fullPath, newSize)
            patchedFiles += 1
        }
    }

    const violations = auditDist(rootDir)
    if (violations.length > 0) {
        const preview = violations.slice(0, 20).join('\n  - ')
        const extra = violations.length > 20 ? `\n  ... (+${violations.length - 20} more)` : ''
        throw new Error(
            `strip_frontend_sourcemaps: post-strip audit failed with ${violations.length} violation(s) in ${rootDir}:\n  - ${preview}${extra}`
        )
    }

    const elapsedMs = Number(process.hrtime.bigint() - startNs) / 1e6
    return {
        removedMaps: deletedMaps.size,
        removedMapBytes,
        patchedFiles,
        elapsedMs,
    }
}

function main(argv) {
    const target = argv[2]
    if (!target || argv.length > 3 || target === '-h' || target === '--help') {
        console.error('usage: node showcase/scripts/strip_frontend_sourcemaps.mjs <dist-dir>')
        process.exit(64)
    }
    const result = stripFrontendSourcemaps(target)
    const removedMiB = (result.removedMapBytes / (1024 * 1024)).toFixed(1)
    console.log(
        `strip_frontend_sourcemaps: removed_maps=${result.removedMaps} (${removedMiB} MiB) patched_js_css=${result.patchedFiles} elapsed=${(result.elapsedMs / 1000).toFixed(2)}s`
    )
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
    main(process.argv)
}

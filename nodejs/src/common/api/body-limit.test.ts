import { randomBytes, randomUUID } from 'crypto'
import net from 'net'
import supertest from 'supertest'
import type { Application, Request, Response } from 'ultimate-express'
import { brotliCompressSync, deflateSync, gzipSync } from 'zlib'

import { ModifiedRequest, setupExpressApp } from '~/common/api/router'
import { defaultConfig } from '~/common/config/config'
import { ServerCommands } from '~/common/utils/commands'
import { createRedisPoolFromConfig } from '~/common/utils/db/redis'
import { parseJSON } from '~/common/utils/json-parse'
import { PubSub } from '~/common/utils/pubsub'
import { compressTwoPartsApart, compressWithoutEnding } from '~/tests/helpers/compression'
import { waitForExpect } from '~/tests/helpers/expectations'
import { RedisPool } from '~/types'

const UPLOAD_CHUNK_SIZE = 2 * 1024
const SOCKET_TIMEOUT_MS = 5000

const parseHttpStatusCodes = (raw: string): number[] =>
    Array.from(raw.matchAll(/HTTP\/1\.[01] (\d{3})/g), (match) => Number(match[1]))

const hasCompleteChunkedBody = (body: Buffer): boolean => {
    let offset = 0
    while (offset < body.length) {
        const lineEnd = body.indexOf('\r\n', offset)
        if (lineEnd === -1) {
            return false
        }
        const sizeToken = body.subarray(offset, lineEnd).toString('latin1').split(';', 1)[0].trim()
        if (!/^[0-9a-f]+$/i.test(sizeToken)) {
            return false
        }
        const chunkSize = parseInt(sizeToken, 16)
        offset = lineEnd + 2
        if (chunkSize === 0) {
            return (
                body.subarray(offset, offset + 2).equals(Buffer.from('\r\n')) || body.indexOf('\r\n\r\n', offset) !== -1
            )
        }
        if (offset + chunkSize + 2 > body.length) {
            return false
        }
        if (body[offset + chunkSize] !== 0x0d || body[offset + chunkSize + 1] !== 0x0a) {
            return false
        }
        offset += chunkSize + 2
    }
    return false
}

const hasCompleteHttpResponse = (buf: Buffer): boolean => {
    const headerEnd = buf.indexOf('\r\n\r\n')
    if (headerEnd === -1) {
        return false
    }
    const headers = buf.subarray(0, headerEnd).toString('latin1')
    const body = buf.subarray(headerEnd + 4)
    const contentLengthMatch = headers.match(/^content-length:\s*(\d+)\s*$/im)
    if (contentLengthMatch) {
        return body.length >= Number(contentLengthMatch[1])
    }
    const transferEncodingMatch = headers.match(/^transfer-encoding:\s*([^\r\n]+)$/im)
    if (transferEncodingMatch && /\bchunked\b/i.test(transferEncodingMatch[1])) {
        return hasCompleteChunkedBody(body)
    }
    return false
}

const isComplete413Response = (buf: Buffer): boolean => {
    if (!hasCompleteHttpResponse(buf)) {
        return false
    }
    const statusCodes = parseHttpStatusCodes(buf.toString('latin1'))
    return statusCodes.length >= 1 && statusCodes[0] === 413
}

const isResetError = (err: unknown): boolean => {
    const code = (err as NodeJS.ErrnoException | undefined)?.code
    return code === 'EPIPE' || code === 'ECONNRESET'
}

const encodeChunked = (body: Buffer, chunkSize: number): Buffer => {
    const parts: Buffer[] = []
    for (let offset = 0; offset < body.length; offset += chunkSize) {
        const chunk = body.subarray(offset, offset + chunkSize)
        parts.push(Buffer.from(`${chunk.length.toString(16)}\r\n`, 'latin1'), chunk, Buffer.from('\r\n', 'latin1'))
    }
    parts.push(Buffer.from('0\r\n\r\n', 'latin1'))
    return Buffer.concat(parts)
}

// Send Transfer-Encoding: chunked without Content-Length so ultimate-express takes
// its streaming onData / inflate / stopped-guard paths instead of its Content-Length shortcut.
const postChunkedOverRawSocket = (
    port: number,
    path: string,
    headers: Record<string, string>,
    body: Buffer
): Promise<{ statusCodes: number[]; raw: string }> =>
    new Promise((resolve, reject) => {
        const socket = net.connect(port, '127.0.0.1')
        let received: Buffer = Buffer.alloc(0)
        let settled = false

        const fail = (err: Error) => {
            if (settled) {
                return
            }
            settled = true
            clearTimeout(overallTimer)
            socket.destroy()
            reject(err)
        }

        const finish = () => {
            if (settled) {
                return
            }
            settled = true
            clearTimeout(overallTimer)
            const raw = received.toString('latin1')
            if (!hasCompleteHttpResponse(received)) {
                socket.destroy()
                reject(
                    new Error(
                        `Socket closed before complete HTTP response was received (bytes=${received.length}): ${raw}`
                    )
                )
                return
            }
            socket.destroy()
            resolve({ statusCodes: parseHttpStatusCodes(raw), raw })
        }

        const overallTimer = setTimeout(() => {
            fail(new Error(`Timed out waiting for chunked upload response (bytes=${received.length})`))
        }, SOCKET_TIMEOUT_MS)

        const handleError = (err: Error) => {
            if (isResetError(err) && isComplete413Response(received)) {
                return
            }
            fail(err)
        }

        socket.on('data', (chunk) => {
            received = Buffer.concat([received, typeof chunk === 'string' ? Buffer.from(chunk, 'latin1') : chunk])
        })
        socket.on('error', handleError)
        socket.on('close', finish)
        socket.on('connect', () => {
            const requestHeaders = Object.entries({
                Host: `127.0.0.1:${port}`,
                'Content-Type': 'application/json',
                'Transfer-Encoding': 'chunked',
                Connection: 'close',
                ...headers,
            })
                .filter(([key]) => key.toLowerCase() !== 'content-length')
                .map(([key, value]) => `${key}: ${value}`)
                .join('\r\n')
            const payload = Buffer.concat([
                Buffer.from(`POST ${path} HTTP/1.1\r\n${requestHeaders}\r\n\r\n`, 'latin1'),
                encodeChunked(body, UPLOAD_CHUNK_SIZE),
            ])
            socket.write(payload, (err) => {
                if (err) {
                    handleError(err)
                }
            })
            socket.end()
        })
    })

describe('setupExpressApp JSON body limit', () => {
    let app: Application
    let server: ReturnType<Application['listen']>
    let port: number

    beforeAll(async () => {
        app = setupExpressApp({ jsonBodyLimit: '1kb', readOnlyPathPrefixes: ['/read-only/'] })
        app.post('/echo', (req: Request, res: Response) => {
            res.status(200).json({ ok: true })
        })
        app.post('/body', (req: ModifiedRequest, res: Response) => {
            res.status(200).json({ parsed: req.body, raw: req.rawBody })
        })
        port = await new Promise<number>((resolve) => {
            server = app.listen(0, () => {
                resolve((app as unknown as { address: () => { port: number } }).address().port)
            })
        })
    })

    afterAll(() => {
        // Fire-and-forget close, matching ServerLifecycle.stop — ultimate-express
        // never invokes the close callback, so awaiting it would hang.
        server.close()
    })

    // ultimate-express rejects an oversized body with a plain Error, which the
    // default handler renders as a 500. The Rust ingestion consumer treats 500
    // as retriable, so an oversized batch would retry forever — the 413 tells
    // it to split the payload instead.
    it('rejects an oversized JSON body with 413, not 500', async () => {
        const res = await supertest(app)
            .post('/echo')
            .send({ data: 'x'.repeat(2048) })

        expect(res.status).toEqual(413)
        expect(res.body).toEqual({ status: 'error', error: 'Request entity too large' })
    })

    const checkFailedGzip = (): Buffer => {
        // Exceed zlib's 16 KB output chunk so maxOutputLength trips (413) before the corrupted trailer (400).
        const body = gzipSync(JSON.stringify({ data: 'x'.repeat(64 * 1024) }))
        body[body.length - 1] ^= 0xff
        return body
    }

    it.each([
        ['a JSON body', {}, () => Buffer.from(JSON.stringify({ data: 'x'.repeat(8 * 1024) }))],
        ['a gzip JSON body that fails its check', { 'Content-Encoding': 'gzip' }, checkFailedGzip],
    ] as const)(
        'answers %s over the limit, sent in chunks, with one 413, and keeps serving',
        async (_case, headers, makeBody) => {
            const body = makeBody()
            const oversized = await postChunkedOverRawSocket(port, '/echo', headers, body)
            const next = await supertest(app).post('/echo').send({ data: 'x' })

            expect({ oversized: oversized.statusCodes, next: next.status }).toEqual({ oversized: [413], next: 200 })
        }
    )

    it('refuses a write to a read-only prefix before parsing its body', async () => {
        const res = await supertest(app)
            .post('/read-only/anything')
            .send({ data: 'x'.repeat(2048) })

        expect(res.status).toEqual(405)
    })

    it('accepts a JSON body under the limit', async () => {
        const res = await supertest(app).post('/echo').send({ data: 'x' })

        expect(res.status).toEqual(200)
        expect(res.body).toEqual({ ok: true })
    })

    const atLimit = JSON.stringify({ data: 'x'.repeat(1024 - JSON.stringify({ data: '' }).length) })
    const encoders = [
        ['gzip', gzipSync],
        ['deflate', deflateSync],
        ['br', brotliCompressSync],
    ] as const

    it.each(
        encoders.flatMap(([encoding, compress]) => [
            [
                `a ${encoding} JSON body at the limit`,
                encoding,
                compress(atLimit),
                200,
                { parsed: parseJSON(atLimit), raw: atLimit },
            ],
            [
                `a ${encoding} JSON body one byte over the limit`,
                encoding,
                compress(atLimit.replace('"data":"', '"data":"x')),
                413,
                { status: 'error', error: 'Request entity too large' },
            ],
            [
                `a malformed ${encoding} body`,
                encoding,
                Buffer.from('this is not compressed data'),
                400,
                { status: 'error', error: 'Malformed compressed body' },
            ],
        ])
    )('answers %s, then keeps serving', async (_case, encoding, body, status, responseBody) => {
        const req = supertest(app)
            .post('/body')
            .set({ 'Content-Type': 'application/json', 'Content-Encoding': encoding })
        req.write(body)
        const res = await req
        const next = await supertest(app).post('/echo').send({ data: 'x' })

        expect({ response: [res.status, res.body], next: next.status }).toEqual({
            response: [status, responseBody],
            next: 200,
        })
    })

    it.each(['gzip', 'deflate', 'br'] as const)(
        'answers a %s JSON body that decodes past the limit with 413 before it reaches an invalid end',
        async (encoding) => {
            const decodesPastLimit = await compressWithoutEnding(encoding, Buffer.alloc(64 * 1024, ' '), 64)
            const upload = supertest(app)
                .post('/echo')
                .set({ 'Content-Type': 'application/json', 'Content-Encoding': encoding })
            upload.write(Buffer.concat([decodesPastLimit, Buffer.alloc(16, 0xff)]))
            const oversized = await upload
            const next = await supertest(app).post('/echo').send({ data: 'x' })

            expect({ oversized: [oversized.status, oversized.body], next: next.status }).toEqual({
                oversized: [413, { status: 'error', error: 'Request entity too large' }],
                next: 200,
            })
        }
    )

    describe('with a limit larger than one decoded block', () => {
        let largerLimitApp: Application
        let largerLimitServer: ReturnType<Application['listen']>

        beforeAll(() => {
            largerLimitApp = setupExpressApp({ jsonBodyLimit: '64kb' })
            largerLimitApp.post('/echo', (req: Request, res: Response) => {
                res.status(200).json({ ok: true })
            })
            largerLimitServer = largerLimitApp.listen(0, () => {})
        })

        afterAll(() => {
            largerLimitServer.close()
        })

        it.each(['gzip', 'deflate'] as const)(
            'answers a %s JSON body whose later read decodes past the bytes left under the limit with 413',
            async (encoding) => {
                const twoReads = await compressTwoPartsApart(encoding, 48 * 1024, (4 * 1024 + 32) * 1024)
                const upload = supertest(largerLimitApp)
                    .post('/echo')
                    .set({ 'Content-Type': 'application/json', 'Content-Encoding': encoding })
                upload.write(Buffer.concat([twoReads, Buffer.alloc(16, 0xff)]))
                const oversized = await upload

                expect([oversized.status, oversized.body]).toEqual([
                    413,
                    { status: 'error', error: 'Request entity too large' },
                ])
            }
        )
    })

    describe('on the command route', () => {
        let redisPool: RedisPool
        let pubSub: PubSub
        let commandsApp: Application
        let commandsServer: ReturnType<Application['listen']>

        beforeAll(async () => {
            redisPool = createRedisPoolFromConfig({
                connection: { url: defaultConfig.REDIS_URL },
                poolMinSize: 1,
                poolMaxSize: 3,
            })
            pubSub = new PubSub(redisPool)
            await pubSub.start()
            commandsApp = setupExpressApp({})
            commandsApp.use(new ServerCommands(pubSub).router())
            commandsServer = commandsApp.listen(0, () => {})
        })

        afterAll(async () => {
            commandsServer.close()
            await pubSub.stop()
            await redisPool.drain()
            await redisPool.clear()
        })

        it.each([
            ['gzip', gzipSync],
            ['deflate', deflateSync],
        ] as const)(
            'publishes nothing for a %s command that fails its check after earlier chunks decoded',
            async (encoding, compress) => {
                const channel = `compressed-command-${encoding}-${randomUUID()}`
                const subscriber = await redisPool.acquire()
                const published: string[] = []
                subscriber.on('message', (_channel: string, message: string) => published.push(message))
                const pad = randomBytes(512 * 1024).toString('base64')
                const trailingWhitespace = Buffer.from(
                    randomBytes(2 * 1024 * 1024).map((byte) => ' \t\n\r'.charCodeAt(byte & 3))
                )
                const commandBody = (attempt: string): Buffer =>
                    compress(
                        Buffer.concat([
                            Buffer.from(JSON.stringify({ command: channel, message: { attempt, pad } })),
                            trailingWhitespace,
                        ])
                    )
                const checkFailed = commandBody('check failed')
                checkFailed[checkFailed.length - 1] ^= 0xff
                const post = (body: Buffer) => {
                    const req = supertest(commandsApp)
                        .post('/api/commands')
                        .set({ 'Content-Type': 'application/json', 'Content-Encoding': encoding })
                    req.write(body)
                    return req
                }

                try {
                    await subscriber.subscribe(channel)
                    const failed = await post(checkFailed)
                    const passed = await post(commandBody('valid'))
                    await waitForExpect(() => expect(published.length).toBeGreaterThan(0))

                    expect({
                        failed: [failed.status, failed.body],
                        passed: [passed.status, passed.body],
                        published: published.map((message) => parseJSON(message).attempt),
                    }).toEqual({
                        failed: [400, { status: 'error', error: 'Malformed compressed body' }],
                        passed: [200, { success: true }],
                        published: ['valid'],
                    })
                } finally {
                    subscriber.removeAllListeners('message')
                    await subscriber.unsubscribe(channel).finally(() => redisPool.release(subscriber))
                }
            }
        )
    })
})

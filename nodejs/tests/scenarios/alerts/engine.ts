import { ChildProcess, spawn } from 'child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'fs'
import { AddressInfo, createServer } from 'net'
import os from 'os'
import path from 'path'
import { setTimeout as sleep } from 'timers/promises'
import { parse, stringify } from 'yaml'
import { z } from 'zod'

import { internalFetch } from '~/common/utils/request'

const READY_WITHIN_MS = 90_000
const STOP_GRACE_MS = 5_000
const READY_EVERY_MS = 250
const REQUEST_TIMEOUT_MS = 5000
const MAX_STDERR_BYTES = 4096

type ManagedProcess = {
    child: ChildProcess
    exited: Promise<void>
    failure(): Error | undefined
    markStopping(): void
}

const LabelMap = z
    .object({
        labels: z.record(z.string(), z.string()).default({}),
        roles: z.record(z.string(), z.record(z.string(), z.string())).default({}),
    })
    .strict()

const Scraped = z.object({
    data: z.object({ result: z.array(z.object({ value: z.tuple([z.number(), z.string()]) })) }),
})

export type ScrapeTarget = { role: string; replica: number; metricsUrl: string }

export type Engine = {
    metrics(route: string, params: Record<string, string>): Promise<unknown>
    alerting(route: string, params: Record<string, string>): Promise<unknown>
    stop(): Promise<void>
}

async function freePort(): Promise<number> {
    const server = createServer()
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
    const { port } = server.address() as AddressInfo
    await new Promise((resolve) => server.close(resolve))
    return port
}

function scrapeConfigOf(targets: ScrapeTarget[], labelsFile: string, intervalMs: number): string {
    const map = LabelMap.parse(parse(readFileSync(labelsFile, 'utf8')))
    const fill = (labels: Record<string, string>, replica: number): Record<string, string> =>
        Object.fromEntries(
            Object.entries(labels).map(([name, value]) => [name, value.replaceAll('{replica}', `${replica}`)])
        )
    return stringify({
        global: { scrape_interval: `${intervalMs}ms` },
        scrape_configs: [
            {
                job_name: 'scenario',
                static_configs: targets.map(({ role, replica, metricsUrl }) => {
                    const url = new URL(metricsUrl)
                    return {
                        targets: [url.host],
                        labels: {
                            ...map.labels,
                            ...fill(map.roles[role] ?? {}, replica),
                            role,
                            replica: `${replica}`,
                            __metrics_path__: url.pathname,
                            ...Object.fromEntries(
                                [...url.searchParams].map(([name, value]) => [`__param_${name}`, value])
                            ),
                        },
                    }
                }),
            },
        ],
    })
}

async function getJson(url: string): Promise<unknown> {
    const response = await internalFetch(url, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (response.status !== 200) {
        throw new Error(`${url} answered ${response.status}: ${await response.text()}`)
    }
    return response.json()
}

function spawnProcess(command: string, args: string[]): ManagedProcess {
    let stopping = false
    let error: Error | undefined
    let stderr = ''
    let exitInfo: { code: number | null; signal: NodeJS.Signals | null } | undefined
    const child = spawn(command, args, { stdio: ['ignore', 'ignore', 'pipe'] })
    child.stderr?.on('data', (chunk: Buffer | string) => {
        stderr += chunk.toString()
        if (stderr.length > MAX_STDERR_BYTES) {
            stderr = stderr.slice(-MAX_STDERR_BYTES)
        }
    })
    const exited = new Promise<void>((resolve) => {
        let done = false
        const finish = (): void => {
            if (!done) {
                done = true
                child.stderr?.destroy()
                resolve()
            }
        }
        child.once('error', (err) => {
            if (!error) {
                error = new Error(`${command} failed to start: ${err.message}`)
            }
            finish()
        })
        child.once('exit', (code, signal) => {
            exitInfo = { code, signal }
        })
        child.once('close', (code, signal) => {
            if (!stopping && !error) {
                const detail = stderr.trim()
                const finalCode = exitInfo?.code ?? code
                const finalSignal = exitInfo?.signal ?? signal
                const why = finalCode !== null ? `code ${finalCode}` : `signal ${finalSignal}`
                error = new Error(`${command} exited early (${why})${detail ? `: ${detail}` : ''}`)
            }
            finish()
        })
    })
    return {
        child,
        exited,
        failure: () => error,
        markStopping: () => {
            stopping = true
        },
    }
}

async function stopProcess(proc: ManagedProcess): Promise<void> {
    proc.markStopping()
    if (proc.child.exitCode !== null || proc.child.signalCode !== null || proc.failure()) {
        await proc.exited
        return
    }
    try {
        proc.child.kill('SIGTERM')
    } catch {
        // Process already exited.
    }
    let timer: ReturnType<typeof setTimeout> | undefined
    const timedOut = await Promise.race([
        proc.exited.then(() => false),
        new Promise<boolean>((resolve) => {
            timer = setTimeout(() => resolve(true), STOP_GRACE_MS)
            timer.unref()
        }),
    ])
    if (timer !== undefined) {
        clearTimeout(timer)
    }
    if (timedOut && proc.child.exitCode === null && proc.child.signalCode === null) {
        try {
            proc.child.kill('SIGKILL')
        } catch {
            // Process already exited.
        }
        await proc.exited
    }
}

async function until<T>(
    read: () => Promise<T | undefined>,
    what: string,
    checkAlive: () => Error | undefined
): Promise<T> {
    const deadline = Date.now() + READY_WITHIN_MS
    for (;;) {
        const early = checkAlive()
        if (early) {
            throw early
        }
        const value = await read().catch(() => undefined)
        if (value !== undefined) {
            return value
        }
        const after = checkAlive()
        if (after) {
            throw after
        }
        if (Date.now() > deadline) {
            throw new Error(`${what} within ${READY_WITHIN_MS} ms`)
        }
        await sleep(READY_EVERY_MS)
    }
}

export async function startEngine(
    rules: string,
    labelsFile: string,
    targets: ScrapeTarget[],
    scrapeIntervalMs: number
): Promise<Engine> {
    const scrapeConfig = scrapeConfigOf(targets, labelsFile, scrapeIntervalMs)
    const dir = mkdtempSync(path.join(os.tmpdir(), 'scenario-alerts-'))
    writeFileSync(path.join(dir, 'rules.yaml'), rules)
    writeFileSync(path.join(dir, 'scrape.yaml'), scrapeConfig)
    const [metricsPort, alertPort] = [await freePort(), await freePort()]
    const metricsUrl = `http://127.0.0.1:${metricsPort}`
    const alertUrl = `http://127.0.0.1:${alertPort}`
    const procs: ManagedProcess[] = []
    const checkAlive = (): Error | undefined => procs.map((proc) => proc.failure()).find((err) => err !== undefined)
    const stop = async (): Promise<void> => {
        await Promise.all(procs.map((proc) => stopProcess(proc)))
        rmSync(dir, { recursive: true, force: true })
    }
    try {
        procs.push(
            spawnProcess('victoria-metrics', [
                `-httpListenAddr=127.0.0.1:${metricsPort}`,
                `-storageDataPath=${path.join(dir, 'vmdata')}`,
                `-promscrape.config=${path.join(dir, 'scrape.yaml')}`,
                '-search.latencyOffset=0s',
                '-inmemoryDataFlushInterval=1s',
            ])
        )
        await until(
            async () => {
                const { data } = Scraped.parse(
                    await getJson(`${metricsUrl}/api/v1/query?query=${encodeURIComponent('count(up)')}`)
                )
                return Number(data.result[0]?.value[1]) === targets.length ? true : undefined
            },
            'the metrics store did not scrape every role',
            checkAlive
        )
        procs.push(
            spawnProcess('vmalert', [
                `-httpListenAddr=127.0.0.1:${alertPort}`,
                `-rule=${path.join(dir, 'rules.yaml')}`,
                `-datasource.url=${metricsUrl}`,
                `-remoteWrite.url=${metricsUrl}`,
                '-notifier.blackhole',
                '-rule.evalDelay=0s',
            ])
        )
        await until(() => getJson(`${alertUrl}/api/v1/rules?type=alert`), 'vmalert did not answer', checkAlive)
    } catch (error) {
        await stop()
        throw error
    }
    return {
        metrics: (route, params) => getJson(`${metricsUrl}${route}?${new URLSearchParams(params).toString()}`),
        alerting: (route, params) => getJson(`${alertUrl}${route}?${new URLSearchParams(params).toString()}`),
        stop,
    }
}

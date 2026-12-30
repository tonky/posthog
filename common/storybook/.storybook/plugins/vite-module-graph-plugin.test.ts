import { execFileSync } from 'child_process'
import fs from 'fs'
import os from 'os'
import path from 'path'

import { moduleGraphPlugin } from './vite-module-graph-plugin'

describe('moduleGraphPlugin', () => {
    it('lists an importer as dynamic only when it never imports the module statically', () => {
        const preview = 'common/storybook/.storybook/preview.tsx'
        const app = 'frontend/src/scenes/App.tsx'
        const experiment = 'frontend/src/scenes/experiments/Experiment.tsx'
        const dashboard = 'frontend/src/scenes/dashboard/Dashboard.tsx'
        const ignored = 'frontend/src/scenes/ignored.ts'
        const repoRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'vite-module-graph-plugin-'))
        try {
            fs.writeFileSync(path.join(repoRoot, '.gitignore'), `${ignored}\n`)
            for (const rel of [preview, app, experiment, dashboard, ignored]) {
                const full = path.join(repoRoot, rel)
                fs.mkdirSync(path.dirname(full), { recursive: true })
                fs.writeFileSync(full, '')
            }
            execFileSync('git', ['init', '-q'], { cwd: repoRoot })

            const importsByModule: Record<string, { importers: string[]; dynamicImporters: string[] }> = {
                [preview]: { importers: [], dynamicImporters: [] },
                [app]: { importers: [preview], dynamicImporters: [] },
                [experiment]: { importers: [app], dynamicImporters: [app] },
                [dashboard]: { importers: [ignored], dynamicImporters: [app] },
                [ignored]: { importers: [app], dynamicImporters: [] },
            }
            const toId = (name: string): string => path.join(repoRoot, name)

            let emitted = ''
            const bundleContext = {
                getModuleIds: () => Object.keys(importsByModule).map(toId).values(),
                getModuleInfo: (id: string) => {
                    const { importers, dynamicImporters } = importsByModule[path.relative(repoRoot, id)]
                    return { importers: importers.map(toId), dynamicImporters: dynamicImporters.map(toId) }
                },
                emitFile: ({ source }: { source: string }) => {
                    emitted = source
                },
            }
            jest.spyOn(console, 'log').mockImplementation(() => {})

            const generateBundle = moduleGraphPlugin(repoRoot).generateBundle as unknown as (
                this: typeof bundleContext
            ) => void
            generateBundle.call(bundleContext)

            expect(JSON.parse(emitted).modules).toEqual([
                { name: preview, reasons: [], dynamicReasons: [] },
                { name: app, reasons: [preview], dynamicReasons: [] },
                { name: experiment, reasons: [app], dynamicReasons: [] },
                { name: dashboard, reasons: [app], dynamicReasons: [app] },
            ])
        } finally {
            fs.rmSync(repoRoot, { recursive: true, force: true })
        }
    })
})

import path from 'node:path'
import { fileURLToPath } from 'node:url'

import base from '../../services/mcp/vitest.config.mts'

// Runs the MCP unit project with `globalSetup: []` after
// `.enact/vitest/run_mcp_unit_tests.sh` verifies pinned upstream digests
// (`services/mcp/tests/global-setup.ts`, `services/mcp/vitest.config.mts`) and
// materializes `services/mcp/shared/*` outside `enact trace run`.
// Upstream files remain untouched; drift fails closed via digest pins.
const mcpRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../services/mcp')
const baseTest = (base as { test?: Record<string, unknown> }).test ?? {}

export default {
    ...base,
    root: mcpRoot,
    test: {
        ...baseTest,
        globalSetup: [],
    },
}

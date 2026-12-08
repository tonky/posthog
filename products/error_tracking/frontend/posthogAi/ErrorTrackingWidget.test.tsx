import '@testing-library/jest-dom'

import { cleanup, render, waitFor, within } from '@testing-library/react'
import { Suspense } from 'react'

import { initKeaTests } from '~/test/init'

import { lookupToolRenderer } from 'products/posthog_ai/frontend/api/tools'

describe('ErrorTrackingWidget', () => {
    afterEach(() => {
        cleanup()
    })

    it('loads the declared renderer and falls back for the MCP issues-list response', async () => {
        cleanup()
        initKeaTests()
        const { Renderer } = lookupToolRenderer('query-error-tracking-issues-list', true)
        const { container } = render(
            <Suspense fallback={<div>Loading widget</div>}>
                <Renderer
                    isLastInGroup
                    message={{
                        id: 'synthetic-error-search',
                        resolvedKey: 'query-error-tracking-issues-list',
                        innerToolName: 'query-error-tracking-issues-list',
                        rawServerName: 'posthog',
                        rawToolName: 'exec',
                        rawInput: { command: 'call query-error-tracking-issues-list {}' },
                        rawOutput: {
                            results: [
                                {
                                    id: 'example-issue',
                                    name: 'Synthetic checkout error',
                                    status: 'active',
                                    library: 'web',
                                    aggregations: { occurrences: 12, users: 3 },
                                },
                            ],
                            hasMore: false,
                        },
                        content: [],
                        status: 'completed',
                    }}
                />
            </Suspense>
        )
        const view = within(container)
        expect(view.getByText('Loading widget')).toBeInTheDocument()
        await waitFor(
            () => {
                expect(view.getByText('Call query-error-tracking-issues-list')).toBeInTheDocument()
                expect(view.queryByText('Loading widget')).not.toBeInTheDocument()
                expect(view.queryByText('No issues found')).not.toBeInTheDocument()
            },
            { timeout: 10000 }
        )
    }, 15000)
})

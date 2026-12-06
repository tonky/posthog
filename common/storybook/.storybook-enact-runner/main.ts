// Slim Storybook main config for `run_storybook_tests.sh --use-built` when running with the
// standalone `.enact/storybook-runner` node_modules (no Vite / @tailwindcss/vite / @posthog/frontend).
// `@storybook/test-runner --no-index-json` only reads `stories` and `framework` from `main.ts`;
// parity with upstream `common/storybook/.storybook/main.ts` (including `DEFAULT_STORY_ROOTS` and
// `STORYBOOK_STORIES` directory/file overrides) is enforced by
// `showcase/scripts/tests/test_storybook_runner_parity.py`.
const STORY_FILE = /\.stories\.(js|jsx|ts|tsx)$/

const createStoriesPathFor = (storyPath: string): string =>
    STORY_FILE.test(storyPath) ? `../../../${storyPath}` : `../../../${storyPath}/**/*.stories.@(js|jsx|ts|tsx)`

const DEFAULT_STORY_ROOTS = [
    'frontend/src',
    'products/**/frontend',
    'products/**/mcp/apps',
    'services/mcp/src/ui-apps',
    'packages/quill/packages/charts/src',
]

// Comma-separated directories or story files, relative to the repo root.
const storyRootsOverride = (process.env.STORYBOOK_STORIES ?? '')
    .split(',')
    .map((storyRoot) => storyRoot.trim().replace(/\/+$/, ''))
    .filter(Boolean)

export default {
    stories: (storyRootsOverride.length > 0 ? storyRootsOverride : DEFAULT_STORY_ROOTS).map(createStoriesPathFor),
    framework: {
        name: '@storybook/react-vite',
        options: {},
    },
}

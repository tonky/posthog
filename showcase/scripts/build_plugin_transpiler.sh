#!/usr/bin/env bash
# The site apps' transpiler (common/plugin_transpiler/dist), which products/cdp's transpile()
# runs as `node common/plugin_transpiler/dist/index.js` (core's test_plugin, the site
# functions): base's tests' task reads it, so base's job builds it in a task before (a
# derived output missing or rewritten while the tests run records them incomplete),
# as ci-e2e-playwright.yml's "Install plugin_transpiler" does. Once per source state of
# what it reads (build_once.sh), its install under the checkout's node-modules lock. Runs from
# anywhere.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
export CI=true
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
if [ -f common/plugin_transpiler/dist/.enact-build-key ] && [ ! -e common/plugin_transpiler/dist/index.js ]; then
    rm -f common/plugin_transpiler/dist/.enact-build-key
fi
exec showcase/scripts/build_once.sh plugin-transpiler common/plugin_transpiler/dist/.enact-build-key \
    common/plugin_transpiler common/esbuilder showcase/scripts/build_plugin_transpiler.sh showcase/scripts/build_once.sh \
    package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches -- \
    showcase/scripts/exclusive.sh node-modules bash -c \
    'CI=true COREPACK_ENABLE_DOWNLOAD_PROMPT=0 pnpm --filter=@posthog/plugin-transpiler... install --frozen-lockfile --config.confirmModulesPurge=false && pnpm --filter=@posthog/plugin-transpiler build'

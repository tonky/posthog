#!/usr/bin/env bash
# Provisions the standalone `.enact/storybook-runner` dependencies (~678 packages vs 4,135 in the
# full PostHog workspace) so `storybook:test` and `storybook:webkit` shards never download the
# 1.357 GB root `node_l1_cache` or run unfiltered `pnpm install` across 104 workspaces.
#
# Modes:
#   setup_storybook_runner.sh --seed-store   Populate `.enact/state/storybook-runner-pnpm-store`
#                                            for `warm-cache-storybook-runner-deps` on `enact-warm.yml`.
#   setup_storybook_runner.sh                Ensure `.enact/storybook-runner/node_modules` is
#                                            installed (preferring the warmed offline store) and
#                                            symlink `common/storybook/node_modules` and root
#                                            `node_modules` when absent so Jest & ESM resolution
#                                            find `@storybook/test-runner`, `jest-image-snapshot`,
#                                            `jest-junit`, and `@jest/*` without modifying upstream files.
set -euo pipefail

seed_only=0
if [ "${1:-}" = "--seed-store" ]; then
    seed_only=1
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
runner_dir="$root/.enact/storybook-runner"
store_dir="$root/.enact/state/storybook-runner-pnpm-store"
mkdir -p "$store_dir"

if [ "$seed_only" -eq 1 ]; then
    pnpm --dir "$runner_dir" fetch --frozen-lockfile --store-dir "$store_dir"
    # Strip pnpm v11+ ephemeral external GC symlinks before R2 cache-pack snapshots the store (209-sol).
    rm -rf "$store_dir"/v*/projects
    exit 0
fi

if [ ! -x "$runner_dir/node_modules/.bin/test-storybook" ]; then
    if [ -d "$store_dir/v11" ] || [ -d "$store_dir/v10" ] || [ -d "$store_dir/v3" ]; then
        pnpm --dir "$runner_dir" install --frozen-lockfile --offline --store-dir "$store_dir" \
            || pnpm --dir "$runner_dir" install --frozen-lockfile --prefer-offline --store-dir "$store_dir"
    else
        pnpm --dir "$runner_dir" install --frozen-lockfile --prefer-offline --store-dir "$store_dir"
    fi
    # Strip pnpm v11+ ephemeral external GC symlinks before host-cache snapshots the store (209-sol).
    rm -rf "$store_dir"/v*/projects
fi

# Node's native ESM resolver (test-runner-jest-environment.mjs) walks up from `common/storybook/`,
# and Jest's `rootDir` resolves reporters (`jest-image-snapshot/src/outdated-snapshot-reporter.js`)
# from repo root `node_modules/`. Link both when the full workspace install was intentionally skipped.
if [ ! -e "$root/common/storybook/node_modules" ]; then
    ln -sfn "$runner_dir/node_modules" "$root/common/storybook/node_modules"
fi
if [ ! -e "$root/node_modules" ]; then
    ln -sfn "$runner_dir/node_modules" "$root/node_modules"
fi

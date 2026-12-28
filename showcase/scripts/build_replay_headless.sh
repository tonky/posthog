#!/usr/bin/env bash
# @posthog/replay-headless's dist (common/replay-headless/dist/{player.html,protocol.js}),
# built once per source state (build_once.sh) bypassing Turborepo's task cache.
#
# PostHog's root turbo.json `build` task declares `"inputs": ["src", "vite.config.ts",
# "Cargo.toml", "!**/*.pyc"]`, omitting `common/replay-headless/build.mjs` (and
# `tsconfig.json`). Whenever `.turbo/cache` persists across runs (local checkouts or
# Turbo 2.9+'s shared main-repo cache across linked worktrees), editing `build.mjs`
# keeps Turbo's task hash fixed and replays a stale `dist/player.html`.
# Running `pnpm --filter=@posthog/replay-headless build` under `build_once.sh` keys on
# all of `common/replay-headless` and `common/replay-shared`, avoids stale Turbo hits,
# and skips cleanly in <100ms on warm hits.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
if [ -f common/replay-headless/dist/.enact-build-key ] && {
    [ ! -e common/replay-headless/dist/player.html ] ||
    [ ! -e common/replay-headless/dist/protocol.js ]
}; then
    rm -f common/replay-headless/dist/.enact-build-key
fi
exec showcase/scripts/build_once.sh replay-headless-dist common/replay-headless/dist/.enact-build-key \
    common/replay-headless common/replay-shared \
    showcase/scripts/build_replay_headless.sh showcase/scripts/build_once.sh \
    package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches -- \
    pnpm --filter=@posthog/replay-headless build

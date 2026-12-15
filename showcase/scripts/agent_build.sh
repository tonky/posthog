#!/usr/bin/env bash
# Standalone nested pnpm workspace installer/builder for packages/agent.
# Invoked from `agent:build` (--full) and `agent:test` (--deps) so those jobs stay
# `technology: "shell"` (skipping the 1.357 GB root node_l1_cache and root pnpm install)
# without triggering `COMMAND_TECHNOLOGY_MISMATCH`.
set -euo pipefail

mode="${1:-}"
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"

if [ -z "${ENACT_HOST_CACHE:-}" ]; then
    s="$repo_root/.enact/state/agent-pnpm-store"
    export pnpm_config_store_dir="$s" PNPM_CONFIG_STORE_DIR="$s" PNPM_STORE_DIR="$s" npm_config_store_dir="$s"
fi

case "$mode" in
    --full)
        cd "$repo_root/packages/agent"
        pnpm install --frozen-lockfile --prefer-offline
        exec pnpm run build
        ;;
    --deps)
        cd "$repo_root"
        showcase/scripts/build_once.sh agent-node-modules \
            packages/agent/node_modules/.enact-build-key \
            packages/agent/package.json \
            packages/agent/pnpm-lock.yaml \
            packages/agent/pnpm-workspace.yaml \
            'packages/agent/packages/*/package.json' \
            -- pnpm --dir packages/agent install --frozen-lockfile --prefer-offline
        cd "$repo_root/packages/agent"
        exec pnpm exec turbo run build --filter='!@posthog/agent'
        ;;
    *)
        echo "usage: $0 [--full|--deps]" >&2
        exit 64
        ;;
esac

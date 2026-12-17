#!/usr/bin/env bash
# Provisions the scoped E2E Node.js dependencies (`@posthog/nodejs...` + `@posthog/playwright`
# production deps + 5 tiny pure-JS runtime shims for `frontend/src/scenes/urls.ts`) from the
# dedicated `.enact/state/e2e-pnpm-store` pack (~1.0 GB / ~54K files vs 3.14 GB / 158K files for
# the full 137-workspace `node-cache/v4` pack), skipping `@posthog/frontend`'s 308 UI packages and
# all workspace devDependencies.
#
# Modes:
#   setup_e2e_runner.sh --seed-store   Populate `.enact/state/e2e-pnpm-store` (including compiled
#                                      side-effects cache for `node-rdkafka`/`re2`/`lz4`) for
#                                      `warm-cache-e2e-pnpm-store` on `enact-warm.yml`.
#   setup_e2e_runner.sh                Ensure `nodejs` + `playwright` production `node_modules`
#                                      and `.enact/e2e-frontend-shims/node_modules` are installed
#                                      (preferring the warmed offline store) and link
#                                      `frontend/node_modules` when absent.
set -euo pipefail

seed_only=0
if [ "${1:-}" = "--seed-store" ]; then
    seed_only=1
fi

export CI=true
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
shim_dir="$root/.enact/e2e-frontend-shims"
store_dir="$root/.enact/state/e2e-pnpm-store"
mkdir -p "$store_dir"

e2e_filters=(
    --prod
    --filter=@posthog/nodejs...
    --filter=@posthog/playwright
)

if [ "$seed_only" -eq 1 ]; then
    rm -f "$store_dir/.enact-pnpm-store-verified"
    pnpm --dir "$root" install --frozen-lockfile "${e2e_filters[@]}" \
        --store-dir "$store_dir" \
        --config.confirmModulesPurge=false \
        --config.package-import-method=clone-or-copy
    pnpm --dir "$shim_dir" fetch --frozen-lockfile --store-dir "$store_dir"
    # Strip pnpm v11+ ephemeral external GC symlinks before R2 cache-pack snapshots the store.
    # Do NOT run `pnpm store prune` here: `--config.package-import-method=clone-or-copy` leaves
    # store files at nlink=1 and `v*/projects` is intentionally removed, so `store prune` would
    # delete the entire freshly populated store.
    rm -rf "$store_dir"/v*/projects
    store_files="$(find "$store_dir"/v* -type f 2>/dev/null | wc -l | tr -d ' ')"
    if [ "${store_files:-0}" -lt 10000 ]; then
        echo "::error::e2e-pnpm-store seed sanity check failed: expected >= 10000 files under $store_dir/v*, found ${store_files:-0}" >&2
        exit 1
    fi
    echo "setup_e2e_runner.sh: seeded $store_files files in $store_dir" >&2
    exit 0
fi

has_store=0
if [ -d "$store_dir/v11" ] || [ -d "$store_dir/v10" ] || [ -d "$store_dir/v3" ]; then
    has_store=1
fi

# Cold misses must compile native addons (`node-rdkafka`, `lz4`) inside `.enact/env/js/enve.cue`
# (the same hermetic Nix gcc/pkg-config/openssl toolchain used by `warm-cache-e2e-pnpm-store`),
# never with Ubuntu's host `/usr/bin/gcc` + `/usr/lib/x86_64-linux-gnu/liblz4.so.1`, which Nix's
# `node` cannot dlopen (`ERR_DLOPEN_FAILED: liblz4.so.1`). Warm `--offline` hits restore prebuilt
# `.node` binaries from `side-effects-cache` without ever touching `.enact/env/js/enve.cue`.
run_cold_pnpm() {
    if command -v enve >/dev/null 2>&1 && [ -f "$root/.enact/env/js/enve.cue" ]; then
        enve run --locked -f "$root/.enact/env/js/enve.cue" -- pnpm "$@"
    else
        pnpm "$@"
    fi
}

if [ ! -x "$root/playwright/node_modules/.bin/playwright" ] || [ ! -d "$root/nodejs/node_modules/node-rdkafka" ]; then
    if [ "$has_store" -eq 1 ]; then
        pnpm --dir "$root" install --frozen-lockfile --offline "${e2e_filters[@]}" \
            --store-dir "$store_dir" \
            --config.confirmModulesPurge=false \
            || run_cold_pnpm --dir "$root" install --frozen-lockfile --prefer-offline "${e2e_filters[@]}" \
                --store-dir "$store_dir" \
                --config.confirmModulesPurge=false
    else
        run_cold_pnpm --dir "$root" install --frozen-lockfile --prefer-offline "${e2e_filters[@]}" \
            --store-dir "$store_dir" \
            --config.confirmModulesPurge=false
    fi
fi

if [ ! -d "$shim_dir/node_modules/kea-router" ]; then
    if [ "$has_store" -eq 1 ]; then
        pnpm --dir "$shim_dir" install --frozen-lockfile --offline \
            --store-dir "$store_dir" \
            || pnpm --dir "$shim_dir" install --frozen-lockfile --prefer-offline \
                --store-dir "$store_dir"
    else
        pnpm --dir "$shim_dir" install --frozen-lockfile --prefer-offline \
            --store-dir "$store_dir"
    fi
fi

# Strip pnpm v11+ ephemeral external GC symlinks so host-cache snapshots stay clean.
rm -rf "$store_dir"/v*/projects

# Playwright specs import `frontend/src/scenes/urls.ts` (`kea-router`, `dayjs`, `clsx`, `react`,
# `@posthog/icons`). Link the minimal shim node_modules into `frontend/node_modules` when the full
# `@posthog/frontend` workspace install was intentionally skipped.
if [ ! -e "$root/frontend/node_modules" ]; then
    ln -sfn "$shim_dir/node_modules" "$root/frontend/node_modules"
fi

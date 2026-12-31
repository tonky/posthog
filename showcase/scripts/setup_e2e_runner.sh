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

# Cold misses must compile native addons (`node-rdkafka`, `lz4`, `cpu-features`, `ssh2`) inside
# `.enact/env/nodejs-rust/enve.cue` (the hermetic Nix gcc/pkg-config/rdkafka toolchain), never
# with Ubuntu's host `/usr/bin/gcc` + `/usr/lib/x86_64-linux-gnu/liblz4.so.1`, which Nix's
# `node` cannot dlopen (`ERR_DLOPEN_FAILED`).
# Warm hits either restore prebuilt compiled `.node` binaries from `e2e_build:build`
# (`.enact/state/live-bin/e2e/npm-native-addons` with `--ignore-scripts` + real Node `require`
# check) or reuse a local warm pnpm store without touching `.enact/env/nodejs-rust/enve.cue`.
run_cold_pnpm() {
    if command -v enve >/dev/null 2>&1 && [ -f "$root/.enact/env/nodejs-rust/enve.cue" ]; then
        enve run --locked -f "$root/.enact/env/nodejs-rust/enve.cue" -- pnpm "$@"
    else
        pnpm "$@"
    fi
}

native_bundle="$root/.enact/state/live-bin/e2e/npm-native-addons"
e2e_lock="$root/.enact/env/e2e/enve.lock"
native_helper="$root/showcase/scripts/e2e_npm_native_cache.py"

# Enable --trust-lockfile on the root install ONLY when the restored receipt from e2e_build:build
# exists, parses cleanly, and matches the live checkout's exact lockfile/policy/pnpm-version key.
# Never applied to `.enact/e2e-frontend-shims` (14 entries, ~0.4 s, always verified per shard).
root_trust_flags=()
policy_receipt="$root/.enact/state/live-bin/e2e/root-lockfile-policy.json"
policy_helper="$root/showcase/scripts/pnpm_policy_receipt.py"
if [ -f "$policy_helper" ]; then
    if policy_msg="$(python3 "$policy_helper" check --repo "$root" --receipt "$policy_receipt" 2>&1)"; then
        root_trust_flags=(--trust-lockfile)
        echo "setup_e2e_runner.sh: $policy_msg — enabling --trust-lockfile for root install" >&2
    else
        echo "setup_e2e_runner.sh: $policy_msg — verifying root lockfile in shard" >&2
    fi
fi

managed_marker="$root/node_modules/.enact-e2e-managed"
has_unmanaged_local_nm() {
    [ "${GITHUB_ACTIONS:-}" != "true" ] && [ -d "$root/node_modules" ] && [ ! -f "$managed_marker" ]
}
needs_root_install=0
force_native_rebuild=0
if [ ! -x "$root/playwright/node_modules/.bin/playwright" ] || [ ! -d "$root/nodejs/node_modules/node-rdkafka" ]; then
    needs_root_install=1
elif [ -f "$native_helper" ]; then
    if ! verify_err="$(python3 "$native_helper" verify-load --repo "$root" 2>&1)"; then
        echo "setup_e2e_runner.sh: existing node_modules failed native verify-load: $verify_err" >&2
        if has_unmanaged_local_nm; then
            echo "setup_e2e_runner.sh: refusing to --force overwrite unmanaged local node_modules; rebuild native addons manually (e.g. 'pnpm install --force') and retry." >&2
            exit 1
        fi
        echo "setup_e2e_runner.sh: forcing hermetic rebuild of managed/CI node_modules" >&2
        needs_root_install=1
        force_native_rebuild=1
    fi
fi

if [ "$needs_root_install" -eq 1 ]; then
    if has_unmanaged_local_nm; then
        echo "setup_e2e_runner.sh: refusing to run filtered E2E pnpm install over unmanaged local node_modules; run 'pnpm install' manually so Playwright and @posthog/nodejs dependencies are present, then retry." >&2
        exit 1
    fi
    # Stamp managed marker BEFORE the first install so an interrupted install leaves a
    # recoverable managed tree rather than looking like an unmanaged developer install.
    mkdir -p "$root/node_modules" && touch "$managed_marker"
    installed_with_prebuilt=0
    if [ "$force_native_rebuild" -eq 0 ] && [ -f "$native_helper" ] && [ -f "$native_bundle/manifest.json" ] && [ -f "$e2e_lock" ]; then
        if python3 "$native_helper" check --repo "$root" --lock-file "$e2e_lock" --bundle "$native_bundle"; then
            if pnpm --dir "$root" install --frozen-lockfile --prefer-offline --ignore-scripts \
                ${root_trust_flags[@]+"${root_trust_flags[@]}"} "${e2e_filters[@]}" \
                --store-dir "$store_dir" \
                --config.confirmModulesPurge=false; then
                mkdir -p "$root/node_modules" && touch "$managed_marker"
                if python3 "$native_helper" restore --repo "$root" --lock-file "$e2e_lock" --bundle "$native_bundle"; then
                    installed_with_prebuilt=1
                else
                    echo "setup_e2e_runner.sh: prebuilt native restore/load failed after --ignore-scripts — forcing hermetic native rebuild" >&2
                    force_native_rebuild=1
                fi
            fi
        else
            echo "setup_e2e_runner.sh: prebuilt native bundle rejected — falling back to normal pnpm install" >&2
        fi
    fi

    if [ "$installed_with_prebuilt" -eq 0 ]; then
        fallback_force_flags=()
        if [ "$force_native_rebuild" -eq 1 ]; then
            fallback_force_flags=(--force)
        fi
        if [ "$has_store" -eq 1 ] && [ "$force_native_rebuild" -eq 0 ]; then
            pnpm --dir "$root" install --frozen-lockfile --offline \
                ${root_trust_flags[@]+"${root_trust_flags[@]}"} "${e2e_filters[@]}" \
                --store-dir "$store_dir" \
                --config.confirmModulesPurge=false \
                || run_cold_pnpm --dir "$root" install --frozen-lockfile --prefer-offline --force \
                    ${root_trust_flags[@]+"${root_trust_flags[@]}"} "${e2e_filters[@]}" \
                    --store-dir "$store_dir" \
                    --config.confirmModulesPurge=false
        else
            run_cold_pnpm --dir "$root" install --frozen-lockfile --prefer-offline \
                ${fallback_force_flags[@]+"${fallback_force_flags[@]}"} \
                ${root_trust_flags[@]+"${root_trust_flags[@]}"} "${e2e_filters[@]}" \
                --store-dir "$store_dir" \
                --config.confirmModulesPurge=false
        fi
        mkdir -p "$root/node_modules" && touch "$managed_marker"
        if [ -f "$native_helper" ]; then
            if ! python3 "$native_helper" verify-load --repo "$root"; then
                echo "setup_e2e_runner.sh: native verify-load failed after fallback install — retrying hermetic --force rebuild" >&2
                run_cold_pnpm --dir "$root" install --frozen-lockfile --prefer-offline --force \
                    ${root_trust_flags[@]+"${root_trust_flags[@]}"} "${e2e_filters[@]}" \
                    --store-dir "$store_dir" \
                    --config.confirmModulesPurge=false
                mkdir -p "$root/node_modules" && touch "$managed_marker"
                python3 "$native_helper" verify-load --repo "$root"
            fi
        fi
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

# Pre-warm pin-verified tiktoken encodings (o200k_base, cl100k_base) before entering
# run_e2e_tests.sh's egress-blocked runtime (matches upstream Dockerfile:212-214, Board 358).
python3 "$root/.enact/e2e/live_posthog.py" ensure-tiktoken --repo "$root"

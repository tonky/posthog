#!/usr/bin/env bash
# e2e:build and e2e:test builds: plugin_transpiler, hogvm, and @posthog/nodejs (including
# replay-headless and replay-anonymizer-node), each gated by build_once.sh stamps so e2e:test
# shards skip rebuilding in < 50ms when restored from e2e:build + plugin_transpiler:build outputs.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
export CI=true
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0

showcase/scripts/build_plugin_transpiler.sh

if [ ! -f common/hogvm/typescript/dist/.enact-build-key ] && [ -f .enact/state/live-bin/e2e/hogvm-ts-dist/.enact-build-key ]; then
    mkdir -p common/hogvm/typescript/dist
    cp -a .enact/state/live-bin/e2e/hogvm-ts-dist/. common/hogvm/typescript/dist/
fi
showcase/scripts/build_hogvm.sh
if [ "${ENACT_REPLAY_HEADLESS_MANAGED:-0}" != "1" ]; then
    showcase/scripts/build_replay_headless.sh
fi

# Fail closed if the restored stamp is present without its required built outputs.
if [ -f nodejs/dist/.enact-build-key ]; then
    _e2e_required_outs=(
        nodejs/dist/index.js
        rust/replay-anonymizer-node/dist/index.js
        rust/replay-anonymizer-node/index.node
        rust/common/hogvm/node/index.node
    )
    if [ "${ENACT_REPLAY_HEADLESS_MANAGED:-0}" != "1" ]; then
        _e2e_required_outs+=(
            common/replay-headless/dist/player.html
            common/replay-headless/dist/protocol.js
        )
    fi
    for out in "${_e2e_required_outs[@]}"; do
        if [ ! -e "$out" ]; then
            rm -f nodejs/dist/.enact-build-key
            break
        fi
    done
    unset _e2e_required_outs
fi

# Inputs match `_liveIngestionNode` + `_buildOnceKey` in `.enact/components.cue` so
# `e2e:test` shards reuse `e2e:build` outputs without rebuilding on `nodejs/tests/**` edits.
# When `native_addon_cache.py` is present, restore verified ABI-keyed prebuilt `.node` +
# companion JS/types first and run Turbo with `--only` on the JS/TS packages so Cargo is
# skipped completely on an exact verified hit.
if [ -f showcase/scripts/native_addon_cache.py ]; then
    e2e_nodejs_cmd=(bash -c 'python3 showcase/scripts/native_addon_cache.py ensure && pnpm --filter=@posthog/nodejs build')
elif [ "${ENACT_REPLAY_HEADLESS_MANAGED:-0}" = "1" ]; then
    e2e_nodejs_cmd=(bash -c 'bin/turbo --filter=@posthog/nodejs... --filter=!@posthog/replay-headless --only build --force')
else
    e2e_nodejs_cmd=(bash -c 'bin/turbo --filter=@posthog/nodejs build --force && rm -f common/replay-headless/dist/.enact-build-key && showcase/scripts/build_replay_headless.sh')
fi
showcase/scripts/build_once.sh e2e-nodejs-build nodejs/dist/.enact-build-key \
    nodejs/src nodejs/assets nodejs/package.json nodejs/tsconfig.json \
    common/hogvm/typescript/src common/hogvm/typescript/package.json \
    common/hogvm/typescript/tsconfig.json common/hogvm/typescript/tsconfig.build.json \
    common/hogvm/typescript/.parcelrc \
    common/replay-headless/src common/replay-headless/package.json \
    common/replay-headless/tsconfig.json common/replay-headless/build.mjs \
    common/replay-shared/src common/replay-shared/package.json \
    rust/common/hogvm rust/replay-anonymizer rust/replay-anonymizer-node \
    showcase/scripts/build_e2e.sh showcase/scripts/build_once.sh \
    package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.json patches -- \
    showcase/scripts/exclusive.sh nodejs-build "${e2e_nodejs_cmd[@]}"

if [ "${ENACT_JOB:-}" = "build" ]; then
    rm -rf .enact/state/live-bin/e2e/hogvm-ts-dist
    mkdir -p .enact/state/live-bin/e2e/hogvm-ts-dist
    cp -a common/hogvm/typescript/dist/. .enact/state/live-bin/e2e/hogvm-ts-dist/
    if [ -f showcase/scripts/e2e_npm_native_cache.py ]; then
        if [ ! -d nodejs/node_modules/node-rdkafka ]; then
            showcase/scripts/exclusive.sh node-modules \
                pnpm install --frozen-lockfile --prefer-offline --prod \
                --filter=@posthog/nodejs... --config.confirmModulesPurge=false
        fi
        python3 showcase/scripts/e2e_npm_native_cache.py pack \
            --repo . \
            --lock-file .enact/env/nodejs-rust/enve.lock \
            --out .enact/state/live-bin/e2e/npm-native-addons
    fi
    # Always verify root pnpm-lock.yaml supply-chain policy outside build_once so warm build
    # outputs can never bypass minimumReleaseAge / trustPolicy checks after a policy edit.
    if [ -f showcase/scripts/pnpm_policy_receipt.py ]; then
        python3 showcase/scripts/pnpm_policy_receipt.py verify-and-write \
            --repo . \
            --out .enact/state/live-bin/e2e/root-lockfile-policy.json
    fi
fi

#!/usr/bin/env bash
# ci-storybook.yml's "Build Storybook" and "Visual regression tests - chromium (<shard>)":
# the static Storybook built (`build --test`), served over HTTP, and @storybook/test-runner
# rendering every story of the shard in Playwright's chromium (the env's browsers,
# PLAYWRIGHT_BROWSERS_PATH), capturing its screenshots. As upstream, the run is capture-only
# (`test:visual:ci:update`): it fails on a story that errors, throws in its play function or
# never settles; comparing the screenshots is Visual Review's (a live service and a token),
# or on a fork PR the VR CLI's exact pixel-hash check, which a different renderer (fonts)
# fails, so neither runs here.
#
#   run_storybook_tests.sh [--browser chromium|webkit] <shard> <total> [story files...]
#   run_storybook_tests.sh --build
#
# The story files (from the checkout's root) narrow the run, as upstream's selective mode;
# none runs every story. One build serves every shard of a source state: storybook:build
# (`--build`) builds it once and records the state's key in dist, which CI restores in each
# shard; a shard finding the key current builds nothing, else it builds under a lock.
# Each shard writes its screenshots and report to a directory of its own under
# .enact/state/storybook (.enact/vitest/node_env_preload.cjs), never the committed baselines.
set -euo pipefail
browser=chromium
use_built=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --browser)
            browser="${2:?usage: run_storybook_tests.sh [--use-built] [--browser chromium|webkit] <shard> <total> [story files...] | --build}"
            shift 2
            ;;
        --use-built)
            use_built=1
            shift
            ;;
        *)
            break
            ;;
    esac
done
# enact gives the story files relative to the task's directory; jest matches them as
# patterns against absolute paths, so they go as upstream's selective mode passes them,
# from the checkout's root.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
stories=()
if [ "$#" -eq 3 ] && [[ "$3" == @* ]]; then
    story_file="${3#@}"
    if [ -n "$story_file" ]; then
        while IFS= read -r story || [ -n "$story" ]; do
            if [[ "$story" =~ [^[:space:]] ]]; then
                story="$(cd "$(dirname "$story")" && pwd)/$(basename "$story")"
                stories+=("${story#"$root"/}")
            fi
        done < "$story_file"
    fi
else
    for story in "${@:3}"; do
        story="$(cd "$(dirname "$story")" && pwd)/$(basename "$story")"
        stories+=("${story#"$root"/}")
    done
fi
cd "$root"

if [ "$use_built" -eq 1 ]; then
    [ "${1:-}" != --build ] || { echo "✗ run_storybook_tests.sh: --use-built cannot be combined with --build" >&2; exit 2; }
    # Consumer path after storybook:build's engine-verified output restore: never re-enter
    # build_once.sh (whose physical-tree hash diverges on sparse consumer cones).
    for req in \
        common/storybook/dist/index.html \
        common/storybook/dist/index.json \
        common/storybook/dist/enact-chunks.json \
        common/hogvm/typescript/dist \
        frontend/.cache/products.hash; do
        [ -e "$req" ] || { echo "✗ run_storybook_tests.sh --use-built: missing restored storybook:build output: $req" >&2; exit 1; }
    done
else
    # "Build Storybook", once per source state of what it reads (.storybook/main.ts's stories and
    # static dirs, the workspace's manifests).
    # quill and hogvm are already restored/built by build_quill.sh + build_hogvm.sh above
    # (048-sol: skip redundant `turbo prepare`, which misses cold `.turbo/cache` and rebuilds all 6 Quill packages).
    showcase/scripts/build_quill.sh
    showcase/scripts/build_hogvm.sh
    # build:products too: storybook's build runs it, a no-op after this one (build_products.sh).
    showcase/scripts/build_products.sh
    # Include the canonical STORYBOOK_STORIES scope in build_once.sh's command argv so full
    # vs subset A vs subset B produce strictly disjoint build-once keys and A -> B -> A on a
    # shared checkout never reuses a stale common/storybook/dist/index.json (263-sol).
    storybook_scope="full"
    if [ -n "${STORYBOOK_STORIES:-}" ]; then
        storybook_scope="subset:${STORYBOOK_STORIES}"
    fi
    showcase/scripts/build_once.sh storybook-build common/storybook/dist/.enact-build-key \
        frontend products common packages ee/frontend services/mcp/src/ui-apps \
        posthog/templates/replay_player_frame package.json pnpm-lock.yaml pnpm-workspace.yaml \
        turbo.json tsconfig.json patches -- \
        bash -c 'rm -rf common/storybook/dist &&
            NODE_OPTIONS="--max-old-space-size=${STORYBOOK_BUILD_HEAP_MB:-8192}" pnpm --filter=@posthog/storybook build --test -c .storybook-enact' \
        _ "STORYBOOK_STORIES=${storybook_scope}"
    [ "${1:-}" != --build ] || exit 0
fi

shard="${1:?usage: run_storybook_tests.sh [--browser chromium|webkit] <shard> <total> [story files...] | --build}"
total="${2:?usage: run_storybook_tests.sh [--browser chromium|webkit] <shard> <total> [story files...] | --build}"

out="$(pwd)/.enact/state/storybook/${browser}-${shard}-of-${total}"
rm -rf "$out" && mkdir -p "$out"
port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"

# "Serve Storybook in the background": http-server and wait-on, either from the full
# workspace's `common/storybook/node_modules` (local dev) or the standalone slim runner
# provisioned from `.enact/storybook-runner` (CI `--use-built` shards, skipping the
# 1.357 GB root `node_l1_cache` and unfiltered 104-workspace `pnpm install`).
if [ "$use_built" -eq 1 ] && [ ! -d "$root/common/storybook/node_modules/@storybook/test-runner" ]; then
    bash "$root/showcase/scripts/setup_storybook_runner.sh"
    runner_bin="$root/.enact/storybook-runner/node_modules/.bin"
    config_dir=".storybook-enact-runner"
else
    runner_bin="$root/common/storybook/node_modules/.bin"
    config_dir=".storybook-enact"
fi

(cd common/storybook && exec "$runner_bin/http-server" dist --port "$port" -a 127.0.0.1 --silent) &
server=$!
trap 'kill "$server" 2>/dev/null || true; wait 2>/dev/null || true' EXIT
"$runner_bin/wait-on" "http://127.0.0.1:$port" --timeout 30000

# Recording footprints for enact (ENACT_FOOTPRINT_DIR set): the test-runner logs the URLs each
# story file's browser requested (.storybook/enact-loads.ts), and storybook_footprint.mjs maps
# them to the repository files the build made them from (dist/enact-chunks.json). Both come in
# through enact's config dir (`-c .storybook-enact` / `-c .storybook-enact-runner`: upstream's
# main.ts and test-runner.ts, wrapped, never patched), which the build and the test-runner load.
loads=""
if [ -n "${ENACT_FOOTPRINT_DIR:-}" ]; then
    loads="$out/loads"
    mkdir -p "$loads"
fi

# "Run @storybook/test-runner": story files go after `--`, as upstream's selective mode
# passes them. Given files are this shard's share already; with none, jest shards the run.
args=(--shard "$shard/$total")
[ "${#stories[@]}" -eq 0 ] || args=(-- "${stories[@]}")
status=0
OPT_OUT_CAPTURE=1 NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--max-old-space-size=4096 --require $root/.enact/vitest/node_env_preload.cjs" \
    STORYBOOK_SKIP_TAGS="test-skip,test-skip-${browser}" \
    STORYBOOK_SNAPSHOTS_DIR="$out/snapshots" JEST_JUNIT_OUTPUT_DIR="$out" JEST_JUNIT_SUITE_NAME="{filepath}" ENACT_STORYBOOK_LOADS="$loads" \
    bash -c 'cd "$1/common/storybook" && shift && exec "$@"' _ "$root" \
    "$runner_bin/test-storybook" -u --junit --no-index-json --maxWorkers=2 --browsers "$browser" \
    --url "http://127.0.0.1:$port" -c "$config_dir" "${args[@]}" || status=$?
if [ -n "$loads" ]; then
    node .enact/recorders/storybook/storybook_footprint.mjs common/storybook/dist "$loads" "http://127.0.0.1:$port" \
        --status "$status" --junit "$out/junit.xml" --skip-tags "test-skip,test-skip-${browser}" || status=$((status ? status : 1))
fi
exit "$status"

#!/usr/bin/env bash
# Stage pre-built Rust binaries for live PostHog suites (e2e, mcp_integration) without
# sourcing live_posthog.sh's service-runtime helpers in `services: false` build jobs.

# <command...> in rust/ with rust_ci_env.sh's build settings: the Rust jobs sharing its target
# dir build with them.
live_in_rust() { (source showcase/scripts/rust_ci_env.sh && cd rust && "$@"); }

live_stage_rust() { # <stage_dir> <package...>
    local stage_dir="$1" args=() built_args=() package root profile src_bin tmp_dir
    shift
    for package in "$@"; do args+=(-p "$package"); done
    profile="$(live_in_rust rust_no_assertions)"
    local build=(env -u REDIS_URL cargo build "${args[@]}" --config "$profile")
    live_in_rust "${build[@]}"
    src_bin="$(cd rust && cargo metadata --no-deps --format-version 1 | jq -r .target_directory)/debug"
    tmp_dir="$(mktemp -d)"
    trap 'rm -rf "$tmp_dir"' RETURN
    live_in_rust "${build[@]}" --message-format json >"$tmp_dir/artifacts.jsonl"
    (cd rust && cargo metadata --format-version 1 >"$tmp_dir/metadata.json")
    for package in "$@"; do
        root="$(jq -r --arg p "$package" '.workspace_members as $members | .packages[]
            | select(.name == $p and (.id | IN($members[]))) | .targets[]
            | select(.name == $p and (.kind | index("bin"))) | .src_path' "$tmp_dir/metadata.json")"
        [ -n "$root" ] || { echo "live_stage_rust: $package builds no binary named $package" >&2; return 1; }
        built_args+=(--built-from "$root")
    done
    printf '{"shared":{"files":[],"recorders":[]},"targets":{}}\n' >"$tmp_dir/seed.json"
    mkdir -p "$tmp_dir/out"
    python3 showcase/scripts/rust_footprint.py --repo "$PWD" --artifacts "$tmp_dir/artifacts.jsonl" \
        --metadata "$tmp_dir/metadata.json" --recorder "rust_footprint.py/3" --out "$tmp_dir/out" \
        "${built_args[@]}" "$tmp_dir/seed.json"
    mkdir -p "$stage_dir"
    for package in "$@"; do
        cp -f "$src_bin/$package" "$stage_dir/$package"
        chmod +x "$stage_dir/$package"
    done
    cp -f "$tmp_dir/out/seed.json" "$stage_dir/built-from.json"
}

#!/usr/bin/env bash
# Single-producer build script for the `rust_services:test_build` job.
#
# By default (no explicit package arguments), compiles one workspace-wide nextest
# archive (`.enact/state/rust-test-archives/workspace.tar.zst`, excluding the small
# set of crates that need isolated feature resolution) plus individual archives for
# those isolated crates (`cohort-seeder`, `personhog-router`, `personhog-common`,
# `capture`) so shared dependencies compile once instead of ~85 times.
#
# Downstream `rust_services:test` shards and `rust_services:test_ignored` restore
# `.enact/state/rust-test-archives` and run `cargo-nextest nextest run --archive-file`
# with zero Cargo compilation.
#
# Optional arguments: explicit package names to archive individually.
# Consumer-scoped subset mode: when invoked with no arguments and `RUST_TEST_TARGETS`
# is set (injected by enact Gate 148 `#BuildOutputs.consumer_scope`), resolves the
# comma-separated repo-relative test target paths to their owning workspace packages
# and archives + doctests ONLY those packages (still isolating `isolated_packages`).
# Any unmapped target or empty resolution fails closed to the full workspace build.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh

tmp_fp=""
_cleanup() {
    [ -n "$tmp_fp" ] && rm -rf "$tmp_fp" || true
    declare -F rust_sccache_stats >/dev/null && rust_sccache_stats || true
}
trap _cleanup EXIT

cd rust

# Packages archived individually with their own feature resolution:
# - cohort-seeder: requires `--features pg-test-support,ch-test-support` (upstream ci-rust.yml).
# - personhog-router, personhog-common, capture: workspace feature unification changes
#   rustls CryptoProvider / serde_json float_roundtrip / flate2 zlib-rs (LEARNINGS.md).
isolated_packages=(
    cohort-seeder
    personhog-router
    personhog-common
    capture
)

own_build() {
    own=(-p "$1")
    if [ "$1" = cohort-seeder ]; then own+=(--features "pg-test-support,ch-test-support"); fi
}

out_dir="$root/.enact/state/rust-test-archives"
rm -rf "$out_dir"
mkdir -p "$out_dir"

arch_tag="$(uname -s)-$(uname -m)"
printf '%s\n' "$arch_tag" > "$out_dir/arch.txt"
# Pre-materialize workspace member metadata once on the producer so downstream archive-backed
# shards never invoke `cargo metadata` (which would otherwise update the crates.io index and
# download ~1,200 crates on cold GitHub-hosted runners just to map target files to binary IDs).
cargo metadata --no-deps --format-version 1 > "$out_dir/workspace-metadata.json"

is_isolated_package() {
    local pkg="$1" iso
    for iso in "${isolated_packages[@]}"; do
        if [ "$iso" = "$pkg" ]; then return 0; fi
    done
    return 1
}

# Precompute static Cargo build-graph footprints once on the producer (while `rust/target`
# and `.d` dep-info files are warm on disk) so downstream recording shards can run
# `cargo-nextest --archive-file` under `enact trace run` with zero Cargo invocations.
# Uses the exact same package/feature arguments as each `cargo nextest archive` invocation
# (including `own_build` overrides for isolated packages).
emit_static_footprints() {
    local mode="$1"
    local iso_pkgs=()
    local pkg_filter=""
    local package target_file
    local own=()
    local passed_flags=()

    tmp_fp="$(mktemp -d)"
    cargo metadata --format-version 1 > "$tmp_fp/metadata.json"
    : > "$tmp_fp/artifacts.jsonl"

    if [ "$mode" = "scoped" ]; then
        echo "rust_services:test_build [consumer_scope] emitting static cargo-footprint build graph" >&2
        if [ "${#scoped_ws_packages[@]}" -gt 0 ]; then
            env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --no-run --message-format json \
                "${ws_pkg_args[@]}" >> "$tmp_fp/artifacts.jsonl"
        fi
        iso_pkgs=(${scoped_iso_packages[@]+"${scoped_iso_packages[@]}"})
        pkg_filter="$(printf '%s\n' \
            ${scoped_ws_packages[@]+"${scoped_ws_packages[@]}"} \
            ${scoped_iso_packages[@]+"${scoped_iso_packages[@]}"})"
    else
        echo "rust_services:test_build emitting static cargo-footprint build graph" >&2
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --no-run --message-format json \
            --workspace "${exclude_args[@]}" >> "$tmp_fp/artifacts.jsonl"
        iso_pkgs=(${isolated_packages[@]+"${isolated_packages[@]}"})
    fi

    for package in ${iso_pkgs[@]+"${iso_pkgs[@]}"}; do
        own_build "$package"
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --no-run --message-format json \
            "${own[@]}" >> "$tmp_fp/artifacts.jsonl"
    done

    while IFS= read -r target_file; do
        [ -n "$target_file" ] && passed_flags+=(--passed "$target_file")
    done < <(jq -r --arg pkgs "$pkg_filter" '
        (.workspace_root + "/") as $ws
        | (.workspace_members | map({(.): true}) | add) as $wm
        | (if $pkgs == "" then null else ($pkgs | split("\n") | map(select(length > 0)) | map({(.): true}) | add) end) as $allow
        | .packages[]
        | select($wm[.id] and ($allow == null or $allow[.name]))
        | .targets[]
        | select(.test and ((."required-features" // []) | length == 0))
        | "rust/" + (.src_path | ltrimstr($ws))' "$tmp_fp/metadata.json" | sort -u)

    python3 "$root/.enact/recorders/rust_footprint.py" \
        --repo "$root" \
        --artifacts "$tmp_fp/artifacts.jsonl" \
        --metadata "$tmp_fp/metadata.json" \
        --recorder "rust_footprint.py/3" \
        --out "$out_dir/static-footprints" \
        ${passed_flags[@]+"${passed_flags[@]}"}
}

archive_count=0
use_consumer_scope=0
scoped_ws_packages=()
scoped_iso_packages=()
scoped_ws_doc_packages=()
scoped_iso_doc_packages=()

if [ "$#" -eq 0 ] && [ -n "${RUST_TEST_TARGETS:-}" ]; then
    if resolved_rows="$(jq -er --arg targets "$RUST_TEST_TARGETS" '
        (.workspace_root + "/") as $ws
        | (.workspace_members | map({(.): true}) | add) as $wm
        | [
            .packages[] | select($wm[.id])
            | (.manifest_path | ltrimstr($ws) | sub("/Cargo\\.toml$"; "")) as $rel
            | {
                name: .name,
                dir: (if $rel == "Cargo.toml" or $rel == "" then "rust/" else "rust/" + $rel + "/" end),
                has_lib: ([.targets[] | select((.kind | index("lib")) != null)] | length > 0)
              }
          ] as $pkgs
        | ($targets | split(",") | map(ltrimstr("./")) | map(select(length > 0))) as $ts
        | if ($ts | length) == 0 then
            error("empty RUST_TEST_TARGETS")
          else
            $ts | map(
              . as $t
              | ([$pkgs[] | . as $p | select($t | startswith($p.dir))] | sort_by(.dir | length) | last) as $m
              | if $m == null then error("unmapped target: " + $t) else $m end
            )
            | unique_by(.name)
            | sort_by(.name)
            | .[]
            | "\(.name)\t\(if .has_lib then "lib" else "-" end)"
          end
    ' "$out_dir/workspace-metadata.json")"; then
        while IFS=$'\t' read -r pkg doc_flag; do
            [ -n "$pkg" ] || continue
            if is_isolated_package "$pkg"; then
                scoped_iso_packages+=("$pkg")
                [ "$doc_flag" = "lib" ] && scoped_iso_doc_packages+=("$pkg")
            else
                scoped_ws_packages+=("$pkg")
                [ "$doc_flag" = "lib" ] && scoped_ws_doc_packages+=("$pkg")
            fi
        done <<< "$resolved_rows"
        if [ "${#scoped_ws_packages[@]}" -gt 0 ] || [ "${#scoped_iso_packages[@]}" -gt 0 ]; then
            use_consumer_scope=1
        fi
    else
        echo "rust_services:test_build [consumer_scope] failed to map RUST_TEST_TARGETS; falling back to full workspace archive" >&2
    fi
fi

if [ "$#" -gt 0 ]; then
    for package in "$@"; do
        own_build "$package"
        archive_file="$out_dir/$package.tar.zst"
        echo "rust_services:test_build archiving $package -> $archive_file ($arch_tag)" >&2
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
            "${own[@]}" \
            --archive-file "$archive_file"
        archive_count=$((archive_count + 1))
    done
elif [ "$use_consumer_scope" -eq 1 ]; then
    ws_pkg_args=()
    if [ "${#scoped_ws_packages[@]}" -gt 0 ]; then
        for package in "${scoped_ws_packages[@]}"; do
            ws_pkg_args+=(-p "$package")
        done
        workspace_archive="$out_dir/workspace.tar.zst"
        echo "rust_services:test_build [consumer_scope] archiving ${#scoped_ws_packages[@]} workspace package(s) (${scoped_ws_packages[*]}) -> $workspace_archive ($arch_tag)" >&2
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
            "${ws_pkg_args[@]}" \
            --archive-file "$workspace_archive"
        archive_count=$((archive_count + 1))
    fi

    if [ "${#scoped_iso_packages[@]}" -gt 0 ]; then
        for package in "${scoped_iso_packages[@]}"; do
            own_build "$package"
            archive_file="$out_dir/$package.tar.zst"
            echo "rust_services:test_build [consumer_scope] archiving isolated package $package -> $archive_file ($arch_tag)" >&2
            env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
                "${own[@]}" \
                --archive-file "$archive_file"
            archive_count=$((archive_count + 1))
        done
    fi

    emit_static_footprints scoped

    # Verify doctests for the scoped lib packages once on the warm producer so
    # downstream test shards skip `cargo test --doc` with zero Cargo invocations.
    if [ "${#scoped_ws_doc_packages[@]}" -gt 0 ]; then
        ws_doc_args=()
        for package in "${scoped_ws_doc_packages[@]}"; do
            ws_doc_args+=(-p "$package")
        done
        echo "rust_services:test_build [consumer_scope] running doctests for ${scoped_ws_doc_packages[*]}" >&2
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --doc "${ws_doc_args[@]}"
    fi
    if [ "${#scoped_iso_doc_packages[@]}" -gt 0 ]; then
        for package in "${scoped_iso_doc_packages[@]}"; do
            own_build "$package"
            echo "rust_services:test_build [consumer_scope] running doctests for isolated package $package" >&2
            env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --doc "${own[@]}"
        done
    fi
    printf 'ok\n' > "$out_dir/doctests-passed.txt"
else
    exclude_args=()
    for package in "${isolated_packages[@]}"; do
        exclude_args+=(--exclude "$package")
    done
    workspace_archive="$out_dir/workspace.tar.zst"
    echo "rust_services:test_build archiving workspace (excluding ${isolated_packages[*]}) -> $workspace_archive ($arch_tag)" >&2
    env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
        --workspace "${exclude_args[@]}" \
        --archive-file "$workspace_archive"
    archive_count=$((archive_count + 1))

    for package in "${isolated_packages[@]}"; do
        own_build "$package"
        archive_file="$out_dir/$package.tar.zst"
        echo "rust_services:test_build archiving $package -> $archive_file ($arch_tag)" >&2
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
            "${own[@]}" \
            --archive-file "$archive_file"
        archive_count=$((archive_count + 1))
    done

    emit_static_footprints full

    # Verify doctests once on the producer (warm `rust/target`, services=false) so
    # downstream test shards don't re-invoke `cargo test --doc -p` across every lib crate.
    echo "rust_services:test_build running workspace doctests" >&2
    env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --doc --workspace "${exclude_args[@]}"
    for package in "${isolated_packages[@]}"; do
        own_build "$package"
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo test --doc "${own[@]}"
    done
    printf 'ok\n' > "$out_dir/doctests-passed.txt"
fi

echo "rust_services:test_build published $archive_count archives ($arch_tag) -> $out_dir" >&2

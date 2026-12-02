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
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh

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

archive_count=0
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
fi

echo "rust_services:test_build published $archive_count archives ($arch_tag) -> $out_dir" >&2

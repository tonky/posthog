#!/usr/bin/env bash
# Single-producer build script for the `rust_services:test_build` job.
#
# Compiles each Rust workspace member's test binaries once per package using the
# exact same per-package feature resolution as `run_rust_tests.sh` (`own_build`,
# matching upstream `ci-rust.yml` so workspace feature unification never changes
# test behavior) and packs them into `.enact/state/rust-test-archives/<pkg>.tar.zst`.
#
# Downstream `rust_services:test` shards and `rust_services:test_ignored` restore
# `.enact/state/rust-test-archives` and run `cargo-nextest nextest run --archive-file`
# with zero Cargo compilation.
#
# Optional arguments: explicit package names to archive (defaults to every workspace
# member that declares at least one runnable test binary).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$root"

# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh

cd rust

not_run=(
    k8s-awareness::k3s_integration
    kafka-assigner::k3s_integration
    personhog-coordination::k3s_integration
)

own_build() {
    own=(-p "$1")
    if [ "$1" = cohort-seeder ]; then own+=(--features "pg-test-support,ch-test-support"); fi
}

out_dir="$root/.enact/state/rust-test-archives"
rm -rf "$out_dir"
mkdir -p "$out_dir"

packages_to_build=()
if [ "$#" -gt 0 ]; then
    packages_to_build=("$@")
else
    metadata="$(cargo metadata --no-deps --format-version 1)"
    while IFS=$'\t' read -r package binary; do
        skip=0
        for nr in "${not_run[@]}"; do [ "$binary" = "$nr" ] && skip=1; done
        [ "$skip" -eq 1 ] && continue
        seen=0
        for existing in ${packages_to_build[@]+"${packages_to_build[@]}"}; do
            [ "$existing" = "$package" ] && seen=1 && break
        done
        [ "$seen" -eq 1 ] || packages_to_build+=("$package")
    done < <(jq -r '.packages[] | .name as $p | .targets[]
        | select(.test and ((."required-features" // []) | length == 0))
        | [$p, (if .kind[0] == "bin" then "\($p)::bin/\(.name)" elif .kind[0] == "test" then "\($p)::\(.name)" else $p end)]
        | @tsv' <<<"$metadata" | sort)
fi

arch_tag="$(uname -s)-$(uname -m)"
printf '%s\n' "$arch_tag" > "$out_dir/arch.txt"

for package in ${packages_to_build[@]+"${packages_to_build[@]}"}; do
    own_build "$package"
    archive_file="$out_dir/$package.tar.zst"
    echo "rust_services:test_build archiving $package -> $archive_file ($arch_tag)" >&2
    env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo nextest archive \
        "${own[@]}" \
        --archive-file "$archive_file"
done

echo "rust_services:test_build published ${#packages_to_build[@]} archives ($arch_tag) -> $out_dir" >&2

#!/usr/bin/env bash
# Incremental warm producer for the typed `#BuildCachePack` (`rust-test-target`).
#
# 1. Restores the prior published `rust-test-target` (v1) pack from R2 when available
#    and restores recorded source mtimes (`restore-rust-mtimes`) so already-warmed test
#    binaries & deps stay fresh across progressive domain expansions.
# 2. Runs `cargo nextest run --no-run` (matching `build_rust_test_archives.sh`'s exact
#    `rust_ci_env.sh` profile & flags) for the configured package set in `rust/target`.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# Incremental prior-pack restore (best-effort; cold builds start clean when absent).
if command -v enact >/dev/null 2>&1 && [ ! -d rust/target ]; then
    echo "warm_rust_test_target.sh: attempting incremental prior-pack restore (rust-test-target v1)" >&2
    ENACT_CACHE_PUBLIC_URL="${ENACT_CACHE_PUBLIC_URL:-https://posthog-cache.tonky.dev}" \
        enact ci cache-pack restore \
            --repo "${GITHUB_REPOSITORY:-tonky/posthog}" \
            --scope rust-test-target \
            --short-os-arch \
            --version 1 \
            --require-inheritance-eligible \
            --expected-git-ref "refs/heads/${GITHUB_REF_NAME:-enact}" \
            --expected-workflow "posthog-platform - Warm Hosted Caches" \
            --symlinks relative-within-root \
            --materialize-at rust/target || true
    if [ -f rust/target/.enact-source-mtimes.json ]; then
        enact cache restore-rust-mtimes --target-dir rust/target || true
    fi
fi

# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh

# Domain-aligned warm: build each domain's exact `-p` package set into `rust/target`
# so Cargo computes identical dependency unit hashes to `rust_test_*` jobs running
# `run_rust_tests.sh` with `ENACT_RUST_DOMAIN_PKGS` (zero third-party dep rebuilds),
# then surgically prune linked test executables so deps (.rlib/.rmeta/.so/build-script-*)
# stay warm without bloating the pack with large linked test binaries.
cd "$repo_root/rust"

domain_pkg_sets=(
    "feature-flags flags-consumer property-defs-rs property-vals-rs cymbal cymbal-proto"
    "capture-apm-metrics capture-load-gen capture-logs prometheus-rw-proto"
    "posthog-replay-anonymizer replay-anonymizer-node replay-core-v4 replay-core-v4-node replay-parquet-sink-v4 replay-recorder-v4"
    "cohort-core cohort-event-shuffler cohort-stream-processor hypercache-server"
    "affected-services batch-import-worker deltalite-core deltalite-python embedding-worker hogql_parser_rs pgapi pgcollector"
)
for pkg_set in "${domain_pkg_sets[@]}"; do
    pkg_args=()
    for pkg in $pkg_set; do
        pkg_args+=(-p "$pkg")
    done
    echo "warm_rust_test_target.sh: warming domain set: $pkg_set" >&2
    env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
        cargo nextest run --no-run "${pkg_args[@]}"
done

# Surgically prune ONLY linked test executables (keeping 100% of .rlib, .rmeta, .so
# proc-macros, and build-script-build-* artifacts untouched so downstream `test_build`
# only re-links the affected test binaries in seconds without recompiling deps).
echo "warm_rust_test_target.sh: target size BEFORE pruning test binaries: $(du -sh target | awk '{print $1}')" >&2
mapfile -t test_bins < <(
    (
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
            cargo nextest list --list-type binaries-only --message-format json --workspace \
        || env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
            cargo nextest list --message-format json --workspace
    ) \
        | jq -r '(.["rust-binaries"] // .["rust-suites"] // {}) | to_entries[] | .value["binary-path"]' \
        | sort -u
)
prune_bins=()
for bin in "${test_bins[@]}"; do
    [ -f "$bin" ] || continue
    case "$bin" in
        *.rlib|*.rmeta|*.so|*.a|*/build-script-*) continue ;;
    esac
    prune_bins+=("$bin")
done
if [ "${#prune_bins[@]}" -gt 0 ]; then
    pruned_size="$(du -ch "${prune_bins[@]}" | tail -n 1 | awk '{print $1}')"
    echo "warm_rust_test_target.sh: pruning ${#prune_bins[@]} linked test executable(s) ($pruned_size)" >&2
    rm -f "${prune_bins[@]}"
else
    echo "warm_rust_test_target.sh: 0 linked test executables found to prune" >&2
fi
echo "warm_rust_test_target.sh: target size AFTER pruning test binaries: $(du -sh target | awk '{print $1}')" >&2

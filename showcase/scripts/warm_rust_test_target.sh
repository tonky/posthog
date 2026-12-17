#!/usr/bin/env bash
# Incremental warm producer for the typed `#BuildCachePack` (`rust-test-target`).
#
# 1. Restores the prior published `rust-test-target` (v1) pack from R2 when available
#    and restores recorded source mtimes (`restore-rust-mtimes`) so already-warmed test
#    binaries & deps stay fresh across progressive domain expansions.
# 2. Runs `cargo nextest run --no-run` (matching `build_rust_test_archives.sh`'s exact
#    `rust_ci_env.sh` profile & flags) for the configured package set in `rust/target`.
# Seed all 8 per-domain rust-test-target-* packs on ax102 (enact-bin-dc95eb39374a4231).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# Incremental prior-pack restore (best-effort; cold builds start clean when absent).
scope="${ENACT_RUST_TEST_TARGET_SCOPE:-rust-test-target-flags}"
if command -v enact >/dev/null 2>&1 && [ ! -d rust/target ]; then
    echo "warm_rust_test_target.sh: attempting incremental prior-pack restore ($scope v1)" >&2
    ENACT_CACHE_PUBLIC_URL="${ENACT_CACHE_PUBLIC_URL:-https://posthog-cache.tonky.dev}" \
        enact ci cache-pack restore \
            --repo "${GITHUB_REPOSITORY:-tonky/posthog}" \
            --scope "$scope" \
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

# Per-domain warm (Option B): build ONLY this domain's exact `-p` package set into `rust/target`
# (1x dep compilation, ~400-600 MiB pack instead of 2.6+ GiB workspace pack) so Cargo computes
# identical dependency unit hashes to `rust_test_<domain>` running `run_rust_tests.sh`.
cd "$repo_root/rust"

if [ "$#" -gt 0 ]; then
    packages=("$@")
else
    packages=(feature-flags flags-consumer property-defs-rs property-vals-rs cymbal cymbal-proto)
fi
pkg_args=()
for pkg in "${packages[@]}"; do
    pkg_args+=(-p "$pkg")
done
echo "warm_rust_test_target.sh: warming $scope (${packages[*]})" >&2
env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
    cargo nextest run --no-run "${pkg_args[@]}"

# Surgically prune ONLY linked test executables (keeping 100% of .rlib, .rmeta, .so
# proc-macros, and build-script-build-* artifacts untouched so downstream `rust_test_*`
# only re-links the affected test binaries in seconds without recompiling deps).
echo "warm_rust_test_target.sh: target size BEFORE pruning test binaries: $(du -sh target | awk '{print $1}')" >&2
mapfile -t test_bins < <(
    (
        env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
            cargo nextest list --list-type binaries-only --message-format json "${pkg_args[@]}" \
        || env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
            cargo nextest list --message-format json "${pkg_args[@]}"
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

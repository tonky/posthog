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

# Wave 1: Domain 1 (flags — 6 crates).
packages=(
    feature-flags flags-consumer property-defs-rs property-vals-rs cymbal cymbal-proto
)

pkg_args=()
for pkg in "${packages[@]}"; do
    pkg_args+=(-p "$pkg")
done

cd "$repo_root/rust"
exec env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
    cargo nextest run --no-run "${pkg_args[@]}"

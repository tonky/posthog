#!/usr/bin/env bash
# Incremental warm producer for the typed `#BuildCachePack` (`rust-clippy-target`).
#
# 1. Restores the prior published `rust-clippy-target` (v1) pack from R2 when available
#    and restores recorded source mtimes (`restore-rust-mtimes`) so already-warmed crates
#    stay fresh across progressive domain expansions and lockfile-compatible pushes.
# 2. Runs `cargo clippy --all-targets --all-features -- -D warnings` for the configured
#    domain package set in the shared `rust/target` directory.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# Incremental prior-pack restore (best-effort; cold builds start clean when absent).
if command -v enact >/dev/null 2>&1 && [ ! -d rust/target ]; then
    echo "warm_rust_clippy_target.sh: attempting incremental prior-pack restore (rust-clippy-target v1)" >&2
    ENACT_CACHE_PUBLIC_URL="${ENACT_CACHE_PUBLIC_URL:-https://posthog-cache.tonky.dev}" \
        enact ci cache-pack restore \
            --repo "${GITHUB_REPOSITORY:-tonky/posthog}" \
            --scope rust-clippy-target \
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

# Domains 1-4: flags (6) + cohorts (5) + capture (5) + replay (6) = 22 crates.
packages=(
    # Domain 1: rust_lint_flags
    feature-flags flags-consumer property-defs-rs property-vals-rs cymbal cymbal-proto
    # Domain 2: rust_lint_cohorts
    cohort-core cohort-event-shuffler cohort-seeder cohort-stream-processor hypercache-server
    # Domain 3: rust_lint_capture
    capture capture-apm-metrics capture-load-gen capture-logs prometheus-rw-proto
    # Domain 4: rust_lint_replay
    posthog-replay-anonymizer replay-anonymizer-node replay-core-v4 replay-core-v4-node
    replay-parquet-sink-v4 replay-recorder-v4
)

pkg_args=()
for pkg in "${packages[@]}"; do
    pkg_args+=(-p "$pkg")
done

cd "$repo_root/rust"
exec env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
    cargo clippy --all-targets --all-features "${pkg_args[@]}" -- -D warnings

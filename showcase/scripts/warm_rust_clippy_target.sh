#!/usr/bin/env bash
# Incremental warm producer for the typed `#BuildCachePack` (`rust-clippy-target`).
#
# 1. Restores the prior published `rust-clippy-target` (v1) pack from R2 when available
#    and restores recorded source mtimes (`restore-rust-mtimes`) so already-warmed crates
#    stay fresh across progressive domain expansions and lockfile-compatible pushes.
# 2. Runs `cargo clippy --all-targets --all-features -- -D warnings` for the configured
#    domain package set in the shared `rust/target` directory.
# Canary probe: Stage 1 deterministic bucketed dir_pack save (--object-ttl-days 30) — Save 2.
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

# All 8 domains (85/85 workspace crates): flags, cohorts, capture, replay, common, personhog, ingestion, misc.
cd "$repo_root/rust"
exec env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
    cargo clippy --workspace --all-targets --all-features -- -D warnings

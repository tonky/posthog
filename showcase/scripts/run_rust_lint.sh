#!/usr/bin/env bash
# Domain-scoped Rust clippy runner for `rust_lint_*:lint` jobs.
#
# Usage (from `rust/`):
#   ../showcase/scripts/run_rust_lint.sh --packages pkg1,pkg2,... [target...]
#
# When `select_in_job` supplies crate names from `rust_affected_crates.sh`, intersects them
# with `--packages` so narrow PRs lint only the affected crates within this domain.
# When `target` is empty or contains `Cargo.toml` paths (full-domain / clippy.toml / Cargo.lock),
# lints all `--packages` in this domain.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
domain_csv=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --packages)
            domain_csv="$2"
            shift 2
            ;;
        --packages=*)
            domain_csv="${1#*=}"
            shift
            ;;
        --)
            shift
            break
            ;;
        *)
            break
            ;;
    esac
done

if [ -z "$domain_csv" ]; then
    echo "run_rust_lint.sh: --packages <csv> is required" >&2
    exit 2
fi

IFS=',' read -r -a domain_pkgs <<< "$domain_csv"
declare -A domain_set=()
for pkg in "${domain_pkgs[@]}"; do
    [ -n "$pkg" ] && domain_set["$pkg"]=1
done

selected_pkgs=()
if [ "$#" -eq 0 ]; then
    selected_pkgs=("${domain_pkgs[@]}")
else
    full_domain=0
    for t in "$@"; do
        case "$t" in
            *Cargo.toml)
                full_domain=1
                break
                ;;
        esac
    done
    if [ "$full_domain" -eq 1 ]; then
        selected_pkgs=("${domain_pkgs[@]}")
    else
        for t in "$@"; do
            if [ -n "${domain_set[$t]+x}" ]; then
                selected_pkgs+=("$t")
            fi
        done
    fi
fi

if [ "${#selected_pkgs[@]}" -eq 0 ]; then
    echo "run_rust_lint.sh: 0 affected packages in domain ($domain_csv); skipping" >&2
    exit 0
fi

cd "$repo_root"
# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh
trap 'rust_sccache_stats' EXIT

pkg_args=()
for pkg in "${selected_pkgs[@]}"; do
    pkg_args+=(-p "$pkg")
done

echo "run_rust_lint.sh: cargo clippy --all-targets --all-features ${pkg_args[*]} -- -D warnings" >&2
cd "$repo_root/rust"
exec env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 \
    cargo clippy --all-targets --all-features "${pkg_args[@]}" -- -D warnings

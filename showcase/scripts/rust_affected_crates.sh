#!/usr/bin/env bash
# The Rust crates a change affects, by upstream's own determinator (rust/affected-services,
# as .github/actions/rust-compute-affected runs it): rust_services:build's target_scope
# command, run in the job after its prepare (select_in_job: it builds affected-services).
#
#   rust_affected_crates.sh [--build-only] [--base-ref=<rev>] <changed file>...
#
# Changed files are repository-relative (enact's {changed_files}); prints one crate per
# line. When `--base-ref` resolves to a readable commit, passes `--stdin --base-ref <rev>`
# so upstream's determinator diffs the old cargo graph against the new (narrowing Cargo.lock
# bumps to only affected crates) while keeping enact's selected file list (`065-codex`). If
# `--base-ref` is empty/unreadable or the old graph cannot be built, falls back cleanly to
# `--stdin` (which marks every crate on Cargo.lock). A change marking none (rust/bin/, a
# fixture outside every crate) builds every crate, as ci-rust.yml's shard step does with an
# empty affected set ("Full build"): the determinator's every-crate set.
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$repo_root/rust"

build_only=0
base_ref=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --build-only)
            build_only=1
            shift
            ;;
        --base-ref)
            base_ref="${2:-}"
            shift 2
            ;;
        --base-ref=*)
            base_ref="${1#--base-ref=}"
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
if [ "$build_only" -eq 0 ] && [ "$#" -eq 0 ]; then
    exit 0
fi

arch_tag="$(uname -s)-$(uname -m)"
cache_dir="$repo_root/.enact/state/affected-services"
bin="$cache_dir/affected-services-$arch_tag"
stamp_file="$bin.sha256"

_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$@"
    else
        shasum -a 256 "$@"
    fi
}

compute_stamp() {
    (
        cd "$repo_root"
        {
            [ -f rust/Cargo.lock ] && printf '%s\n' rust/Cargo.lock
            [ -f .enact/env/rust/enve.lock ] && printf '%s\n' .enact/env/rust/enve.lock
            if [ -d rust/affected-services ]; then
                if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
                    git ls-files rust/affected-services | LC_ALL=C sort
                else
                    find rust/affected-services -type f | LC_ALL=C sort
                fi
            fi
        } | while IFS= read -r f; do
            [ -f "$f" ] && _sha256 "$f"
        done | _sha256 | awk '{print $1}'
    )
}

expected_stamp="$(compute_stamp)"
if [ ! -x "$bin" ] || [ ! -f "$stamp_file" ] || [ "$(cat "$stamp_file")" != "$expected_stamp" ]; then
    # Cache miss: source rust_ci_env.sh (R2 sccache, mold/rpath, CARGO_INCREMENTAL=0)
    # and build the release binary with an explicit absolute --target-dir into the cached path;
    # keep stdout clean for crate names.
    if [ -n "${CARGO_TARGET_DIR:-}" ]; then
        case "$CARGO_TARGET_DIR" in
            /*) build_target_dir="$CARGO_TARGET_DIR" ;;
            *)  build_target_dir="$repo_root/rust/$CARGO_TARGET_DIR" ;;
        esac
    else
        build_target_dir="$repo_root/rust/target"
    fi
    if command -v cargo >/dev/null 2>&1; then
        (
            cd "$repo_root"
            # shellcheck source=rust_ci_env.sh
            source showcase/scripts/rust_ci_env.sh
            cd "$repo_root/rust"
            env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo build -q --release --locked \
                --target-dir "$build_target_dir" -p affected-services --bin affected-services
        ) >&2
    else
        (
            cd "$repo_root"
            enve run -f "${ENACT_ENVIRONMENT_FILE:-$repo_root/.enact/env/rust/enve.cue}" --locked -q -- \
                bash -euo pipefail -c 'source showcase/scripts/rust_ci_env.sh && cd rust && env "${unset_args[@]}" OPENSSL_NO_VENDOR=1 cargo build -q --release --locked --target-dir "$1" -p affected-services --bin affected-services' _ "$build_target_dir"
        ) >&2
    fi
    built_bin="$build_target_dir/release/affected-services"
    mkdir -p "$cache_dir"
    cp "$built_bin" "$bin.tmp.$$"
    chmod +x "$bin.tmp.$$"
    mv -f "$bin.tmp.$$" "$bin"
    printf '%s\n' "$expected_stamp" > "$stamp_file.tmp.$$"
    mv -f "$stamp_file.tmp.$$" "$stamp_file"
fi

[ "$build_only" -eq 0 ] || exit 0

# `--output crates` prints a JSON array of crate names (no quotes or commas in a name).
# `affected-services` invokes `cargo metadata` at runtime, so when host `cargo` is absent
# run the cached binary inside the Rust `enve` environment.
affected() {
    if command -v cargo >/dev/null 2>&1; then
        "$bin" "$@" --output crates
    else
        enve run -f "${ENACT_ENVIRONMENT_FILE:-$repo_root/.enact/env/rust/enve.cue}" --locked -q -- \
            "$bin" "$@" --output crates
    fi | tr -d '[]" \n' | tr ',' '\n' | sed '/^$/d'
}
crates=""
if [ -n "$base_ref" ] && git -C "$repo_root" cat-file -e "${base_ref}^{commit}" 2>/dev/null; then
    crates=$(printf '%s\n' "$@" | affected --stdin --base-ref "$base_ref") || crates=""
fi
if [ -z "$crates" ]; then
    crates=$(printf '%s\n' "$@" | affected --stdin)
fi
[ -n "$crates" ] || crates=$(affected --files rust/Cargo.lock)
printf '%s\n' "$crates"

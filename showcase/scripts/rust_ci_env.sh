#!/usr/bin/env bash
# What the ci-rust*.yml jobs' runners (run_rust_tests.sh, run_personhog_gate.sh,
# run_flags_integration.sh) share. Source it from the checkout's root.
#
# `unset_args`: `env` arguments removing the profile's application settings, which the
# backend's jobs read and upstream's Rust jobs never set: with them, the crates' defaults
# tests saw this machine's values (feature-flags' test_default_config: REDIS_URL). The
# toolchain's and the clock's stay. Run the job's commands as `env "${unset_args[@]}" ...`.
keep=" TZ PGTZ npm_config_manage_package_manager_versions COREPACK_ENABLE_DOWNLOAD_PROMPT "
unset_args=()
_rust_env_file="${ENACT_ENVIRONMENT_FILE:-.enact/env/rust/enve.cue}"
if [ -f "$_rust_env_file" ]; then
    while IFS= read -r name; do
        [[ "$keep" == *" $name "* ]] || unset_args+=(-u "$name")
    done < <(enve cue export -q -e profiles.dev.environment "$_rust_env_file" | jq -r 'keys[]')
fi

# A CI build edits nothing to recompile incrementally, and the workspace's incremental state
# is half its target dir (28G of 65G on the Mac). The jobs share one target dir.
export CARGO_INCREMENTAL=0
# No debuginfo and strip debuginfo sections from linked test/dev binaries (upstream's dev
# default is full): the workspace's ~330 test executables otherwise hold a copy of DWARF
# debuginfo each (including from libstd and C/C++ static libs like rocksdb/rdkafka/aws-lc-sys,
# bloating the nextest archive to ~3.7 GB). A panic still names its file and line (its Location
# is compiled in); `strip = "debuginfo"` keeps `.symtab` so backtrace frames still name
# functions. Every job building in the workspace's target dir sets the same, or each builds its
# own copies.
export CARGO_PROFILE_DEV_DEBUG=0
export CARGO_PROFILE_DEV_STRIP=debuginfo
export CARGO_PROFILE_TEST_DEBUG=0
export CARGO_PROFILE_TEST_STRIP=debuginfo
export RUST_BACKTRACE=1
# x86_64 Linux links through the environment's compiler wrapper (mold when available, else GNU
# ld), as aarch64 does. Keeping gcc as the linker driver preserves enve's RUNPATH for OpenSSL
# (since Rust 1.90 rustc's bundled lld records no RUNPATH, causing libssl.so.3 load failures on
# tonky-ci's x86_64 runners). Unlike GNU ld, host mold ignores LD_RUN_PATH, so when mold is
# selected and LD_RUN_PATH is non-empty we forward it explicitly via -Wl,-rpath. A target's
# rustflags replace rust/.cargo/config.toml's [build] / [target.*] ones, so tokio_unstable and
# macOS's lld are repeated alongside --remap-path-prefix.
_linux_ld=bfd
_linux_rpath=""
if command -v mold >/dev/null 2>&1; then
    _linux_ld=mold
    if [ -n "${LD_RUN_PATH:-}" ]; then
        # Filter LD_RUN_PATH to the shared compiler/OpenSSL runtime libs (identical across
        # rust, rust-test, and rust-test-pg-redis envs) so extra service libs (postgres/redis)
        # do not change RUSTFLAGS and invalidate 100% of Cargo's rust-test-target fingerprints.
        _filtered_rpath="$(
            printf '%s\n' "${LD_RUN_PATH//:/$'\n'}" \
                | grep -E '(openssl|gcc-unwrapped)' \
                | sort -u \
                | paste -sd: -
        )"
        if [ -n "$_filtered_rpath" ]; then
            _linux_rpath=" -C link-arg=-Wl,-rpath,${_filtered_rpath}"
        fi
        unset _filtered_rpath
    fi
fi
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=gcc
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=gcc
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS="--cfg tokio_unstable -C linker-features=-lld -C link-arg=-fuse-ld=$_linux_ld$_linux_rpath"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="--cfg tokio_unstable --cfg aes_armv8 --cfg polyval_armv8 -C link-arg=-fuse-ld=$_linux_ld$_linux_rpath"
export CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTFLAGS="--cfg tokio_unstable -C link-arg=-fuse-ld=lld"
unset _linux_ld _linux_rpath

# On macOS, openssl-sys probes /opt/homebrew/opt/openssl@4 before pkg-config, which breaks
# rdkafka-sys (OpenSSL 4 removed ENGINE_*). Point openssl-sys at enve's OpenSSL 3.5.x via pkg-config.
if [ "$(uname -s)" = "Darwin" ] && [ -z "${OPENSSL_LIB_DIR:-}" ] && command -v pkg-config >/dev/null 2>&1; then
    _ossl_lib="$(pkg-config --variable=libdir openssl 2>/dev/null || true)"
    _ossl_inc="$(pkg-config --variable=includedir openssl 2>/dev/null || true)"
    [ -n "$_ossl_lib" ] && export OPENSSL_LIB_DIR="$_ossl_lib"
    [ -n "$_ossl_inc" ] && export OPENSSL_INCLUDE_DIR="$_ossl_inc"
    unset _ossl_lib _ossl_inc
fi

# Compare the mounted snapshot with the inputs this checkout passes to Cargo.
_rust_report_warm_base() {
    local manifest="$1" env_lock="${2%.cue}.lock"
    env_lock="${env_lock#"$PWD/"}"
    env_lock="${env_lock#./}"
    local -a inputs=(rust/Cargo.lock "$env_lock" showcase/scripts/rust_ci_env.sh)
    local metadata branch commit cargo_lock env_digest ci_script
    if ! metadata="$(jq -er --arg env "$env_lock" '
        [.branch, .commit_sha, .digests["rust/Cargo.lock"], .digests[$env],
         .digests["showcase/scripts/rust_ci_env.sh"]]
        | map(if type == "string" and length > 0 then . else "-" end)
        | @tsv
    ' "$manifest" 2>/dev/null)"; then
        echo "rust_ci_env.sh: warm-base input comparison unavailable (manifest unreadable)" >&2
        return 0
    fi
    IFS=$'\t' read -r branch commit cargo_lock env_digest ci_script <<< "$metadata"

    local -a expected=("$cargo_lock" "$env_digest" "$ci_script") mismatched=() unknown=()
    local i digest
    for i in "${!inputs[@]}"; do
        if [[ ! ${expected[i]} =~ ^[0-9a-f]{64}$ ]] ||
            ! digest="$(sha256sum -- "${inputs[i]}" 2>/dev/null)"; then
            unknown+=("${inputs[i]}")
        elif [ "${digest%% *}" != "${expected[i]}" ]; then
            mismatched+=("${inputs[i]}")
        fi
    done
    printf 'rust_ci_env.sh: warm-base %s@%s mismatched inputs=[%s] unknown inputs=[%s]\n' \
        "$branch" "${commit:0:12}" "${mismatched[*]:-none}" "${unknown[*]:-none}" >&2
}

# On ax102 Btrfs CoW warm-base runners, gha-dispatch mounts a per-job writable CoW snapshot
# of the host-owned RO warm base at $ENACT_WARM_BASE (/cache/warm-base). Point Cargo at its
# pre-warmed target dir when present (0 R2 target pack bytes, 0 3p compiles).
if [ -n "${ENACT_WARM_BASE:-}" ] && [ -d "$ENACT_WARM_BASE/repo/rust/target" ] && [ -z "${CARGO_TARGET_DIR:-}" ]; then
    export CARGO_TARGET_DIR="$ENACT_WARM_BASE/repo/rust/target"
    echo "rust_ci_env.sh: using Btrfs warm-base CARGO_TARGET_DIR=$CARGO_TARGET_DIR" >&2
    _rust_report_warm_base "$ENACT_WARM_BASE/base-manifest.json" "$_rust_env_file"
fi
if [ -n "${ENACT_WARM_BASE:-}" ] && [ -d "$ENACT_WARM_BASE/cargo/registry" ]; then
    export CARGO_HOME="$ENACT_WARM_BASE/cargo"
    echo "rust_ci_env.sh: using Btrfs warm-base CARGO_HOME=$CARGO_HOME" >&2
fi

# Rust compilation caching uses ax102's host-owned RO Btrfs warm base (with
# `rust-workspace-cargo-registry` as HA fallback); sccache is retired.
unset RUSTC_WRAPPER SCCACHE_SERVER_UDS SCCACHE_BUCKET SCCACHE_ENDPOINT SCCACHE_S3_RW_MODE SCCACHE_DIR

# Diagnostic logging for Cargo registry/git layout on GitHub-hosted runners.
if [ "${GITHUB_ACTIONS:-}" = "true" ] && [ -z "${_ENACT_RUST_CARGO_LOGGED:-}" ]; then
    export _ENACT_RUST_CARGO_LOGGED=1
    _cargo_home="${CARGO_HOME:-$HOME/.cargo}"
    echo "rust_ci_env.sh: CARGO_HOME=$_cargo_home entries=($(ls -A "$_cargo_home" 2>/dev/null | tr '\n' ' '))" >&2
    for _sub in registry git; do
        if [ -e "$_cargo_home/$_sub" ]; then
            echo "rust_ci_env.sh: realpath $_cargo_home/$_sub -> $(realpath "$_cargo_home/$_sub" 2>/dev/null || echo "$_cargo_home/$_sub")" >&2
        fi
    done
    unset _cargo_home _sub
fi

# Compatibility no-op kept for callers with `trap 'rust_sccache_stats' EXIT`.
rust_sccache_stats() { :; }

# Reclaim unused preinstalled SDKs on GitHub-hosted runners when workspace free space is < 35 GiB
# so large Rust workspace builds/archives never run out of disk.
rust_ensure_hosted_disk_space() {
    [ "${GITHUB_ACTIONS:-}" = "true" ] && [ -z "${ENACT_HOST_CACHE:-}" ] || return 0
    [ -z "${ENACT_RUST_DISK_CHECKED:-}" ] || return 0
    export ENACT_RUST_DISK_CHECKED=1
    echo "=== hosted runner disk space ===" >&2
    df -h . /tmp >&2 || true
    local avail_gb
    avail_gb="$(df -Pk . 2>/dev/null | awk 'NR==2 {print int($4 / 1048576)}')" || avail_gb=""
    if [[ "$avail_gb" =~ ^[0-9]+$ ]] && [ "$avail_gb" -lt 35 ]; then
        echo "rust_ci_env.sh: workspace free space is ${avail_gb} GiB (< 35 GiB); reclaiming unused hosted SDKs" >&2
        sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /opt/hostedtoolcache/CodeQL 2>/dev/null || true
        df -h . >&2 || true
    fi
}
rust_ensure_hosted_disk_space
# bindgen (librocksdb-sys) loads libclang via clang-sys, which scans system LLVM dirs
# before LD_LIBRARY_PATH; on Fedora runners that picks up host libclang without its libLLVM.
if [ -z "${LIBCLANG_PATH:-}" ] && [ -n "${LD_LIBRARY_PATH:-}" ]; then
    IFS=: read -ra _ld_dirs <<< "$LD_LIBRARY_PATH"
    for _d in "${_ld_dirs[@]}"; do
        if compgen -G "$_d/libclang.so*" >/dev/null; then
            export LIBCLANG_PATH="$_d"
            break
        fi
    done
    unset _ld_dirs _d
fi

# `cargo build --config "$(cd rust && rust_no_assertions)"`: the workspace's own crates
# without debug assertions or overflow checks, as upstream's images, for the runners of a
# live service (run_flags_integration.sh, live_posthog.sh). A RUSTFLAGS override would do it
# by replacing .cargo/config.toml's rustflags (--cfg tokio_unstable, macOS's lld) and
# compiling every dependency a second time; the profile keeps the dependencies the other
# Rust jobs build in the shared target dir. It prints a config file in the target dir (a
# --config value can't be a table).
rust_no_assertions() {
    local meta file
    meta="$(cargo metadata --no-deps --format-version 1)" &&
        file="$(jq -r .target_directory <<<"$meta")/no-assertions.toml" &&
        mkdir -p "${file%/*}" &&
        jq -r '.packages[].name | "[profile.dev.package.\"\(.)\"]",
            "debug-assertions = false", "overflow-checks = false"' <<<"$meta" >"$file.$$" &&
        mv "$file.$$" "$file" && echo "$file"
}

# re-warm rust-clippy-target + rust-test-target-* with pattern-order inputs digest

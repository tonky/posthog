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
while IFS= read -r name; do
    [[ "$keep" == *" $name "* ]] || unset_args+=(-u "$name")
done < <(enve cue export -q -e profiles.dev.environment enve.cue | jq -r 'keys[]')
[ "${#unset_args[@]}" -gt 0 ] || { echo "Read no environment from enve.cue" >&2; exit 1; }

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
        _linux_rpath=" -C link-arg=-Wl,-rpath,${LD_RUN_PATH}"
    fi
fi
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=gcc
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=gcc
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS="--cfg tokio_unstable --remap-path-prefix=$PWD=. -C linker-features=-lld -C link-arg=-fuse-ld=$_linux_ld$_linux_rpath"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="--cfg tokio_unstable --cfg aes_armv8 --cfg polyval_armv8 --remap-path-prefix=$PWD=. -C link-arg=-fuse-ld=$_linux_ld$_linux_rpath"
export CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTFLAGS="--cfg tokio_unstable --remap-path-prefix=$PWD=. -C link-arg=-fuse-ld=lld"
unset _linux_ld _linux_rpath

# GitHub Actions sets `SCCACHE_SERVER_UDS=""` when `Start sccache Daemon` is skipped on a job.
# An empty `SCCACHE_SERVER_UDS` makes `sccache` call `connect("")` -> `Invalid argument (os error 22)`.
if [ -z "${SCCACHE_SERVER_UDS:-}" ]; then
    unset SCCACHE_SERVER_UDS
fi

# Compilation cache across worktrees/runs when sccache is provided by the environment.
# When the workflow's typed `#BuildCacheCas` (`Start sccache Daemon`) step already started a
# job-private UDS daemon (`SCCACHE_SERVER_UDS` non-empty), attach directly to it (re-exporting
# `RUSTC_WRAPPER=sccache` in case the runner sanitized caller build state) without touching its
# backend/creds or stopping it (the workflow's `always()` teardown step prints `--show-stats`
# and stops the daemon cleanly).
# Otherwise (local dev or non-typed callers), fall back to legacy R2/local-disk sccache setup
# unless `ENACT_SCCACHE_DISABLE=1` (e.g. `cargo shear`).
if [ "${ENACT_SCCACHE_DISABLE:-}" = "1" ]; then
    unset RUSTC_WRAPPER
elif command -v sccache >/dev/null 2>&1; then
    if [ -n "${SCCACHE_SERVER_UDS:-}" ]; then
        export RUSTC_WRAPPER=sccache
        echo "rust_ci_env.sh: using pre-started sccache daemon ($SCCACHE_SERVER_UDS)" >&2
    else
        _sccache_remote=0
        _sccache_endpoint="${ENACT_CACHE_S3_ENDPOINT:-${AWS_ENDPOINT_URL_S3:-${R2_ENDPOINT:-}}}"
        _sccache_bucket=""
        _sccache_ak=""
        _sccache_sk=""
        _sccache_rw_mode=""
        if [ -n "${ENACT_PR_R2_BUCKET:-}" ] \
            && [ -n "${ENACT_PR_R2_ACCESS_KEY_ID:-}" ] \
            && [ -n "${ENACT_PR_R2_SECRET_ACCESS_KEY:-}" ]; then
            _sccache_bucket="$ENACT_PR_R2_BUCKET"
            _sccache_ak="$ENACT_PR_R2_ACCESS_KEY_ID"
            _sccache_sk="$ENACT_PR_R2_SECRET_ACCESS_KEY"
            _sccache_rw_mode="READ_WRITE"
        elif [ -n "${ENACT_R2_BUCKET:-}" ] \
            && [ -n "${AWS_ACCESS_KEY_ID:-}" ] \
            && [ -n "${AWS_SECRET_ACCESS_KEY:-}" ]; then
            _sccache_bucket="$ENACT_R2_BUCKET"
            _sccache_ak="$AWS_ACCESS_KEY_ID"
            _sccache_sk="$AWS_SECRET_ACCESS_KEY"
            _sccache_rw_mode="READ_ONLY"
        fi
        # Only use R2 sccache from GitHub-hosted runners (or self-hosted runners that explicitly
        # opt in via ENACT_SCCACHE_REMOTE=1, e.g. high-uplink AX102). Home self-hosted runners
        # (ENACT_HOST_CACHE set) use local disk $ENACT_HOST_CACHE/repo/sccache to avoid
        # saturating the 40 Mbit uplink with cold-miss uploads.
        if [ "${GITHUB_ACTIONS:-}" = "true" ] \
            && { [ -z "${ENACT_HOST_CACHE:-}" ] || [ "${ENACT_SCCACHE_REMOTE:-}" = "1" ]; } \
            && [ -n "$_sccache_bucket" ] \
            && [ -n "$_sccache_endpoint" ]; then
            export SCCACHE_BUCKET="$_sccache_bucket"
            export SCCACHE_ENDPOINT="$_sccache_endpoint"
            export SCCACHE_REGION="auto"
            export SCCACHE_S3_KEY_PREFIX="sccache/posthog/"
            export SCCACHE_S3_USE_SSL="true"
            export SCCACHE_S3_RW_MODE="$_sccache_rw_mode"
            export SCCACHE_CACHE_READ_TIMEOUT_SECS="15"
            export SCCACHE_BASEDIRS="$PWD"
            unset SCCACHE_DIR SCCACHE_CACHE_SIZE
            if AWS_ACCESS_KEY_ID="$_sccache_ak" AWS_SECRET_ACCESS_KEY="$_sccache_sk" sccache --start-server >/dev/null 2>&1 \
                && sccache rustc -vV >/dev/null 2>&1; then
                export RUSTC_WRAPPER=sccache
                _sccache_remote=1
            else
                echo "rust_ci_env.sh: R2 sccache backend unavailable (403/denied); falling back to local SCCACHE_DIR" >&2
                sccache --stop-server >/dev/null 2>&1 || true
                unset SCCACHE_BUCKET SCCACHE_ENDPOINT SCCACHE_REGION SCCACHE_S3_KEY_PREFIX SCCACHE_S3_USE_SSL SCCACHE_S3_RW_MODE SCCACHE_CACHE_READ_TIMEOUT_SECS
            fi
        fi
        if [ "$_sccache_remote" -eq 0 ]; then
            unset SCCACHE_S3_RW_MODE
            _sccache_dir="$PWD/.enact/state/sccache"
            if [ -n "${ENACT_HOST_CACHE:-}" ] && mkdir -p "$ENACT_HOST_CACHE/repo/sccache" 2>/dev/null; then
                _sccache_dir="$ENACT_HOST_CACHE/repo/sccache"
            else
                mkdir -p "$_sccache_dir" 2>/dev/null || true
            fi
            if [ -w "$_sccache_dir" ]; then
                export RUSTC_WRAPPER=sccache
                export SCCACHE_DIR="$_sccache_dir"
                export SCCACHE_CACHE_SIZE="10G"
                export SCCACHE_BASEDIRS="$PWD"
            fi
            unset _sccache_dir
        fi
        unset _sccache_remote _sccache_endpoint _sccache_bucket _sccache_ak _sccache_sk _sccache_rw_mode
    fi
fi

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

# Non-fatal sccache summary for Rust build/lint jobs; safe to call from an EXIT trap.
rust_sccache_stats() {
    if [ "${RUSTC_WRAPPER:-}" = "sccache" ] && command -v sccache >/dev/null 2>&1; then
        echo "=== sccache stats ===" >&2
        sccache --show-stats >&2 || true
    fi
}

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

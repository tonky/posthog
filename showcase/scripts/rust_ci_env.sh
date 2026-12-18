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

# On ax102 Btrfs CoW warm-base runners, gha-dispatch mounts a per-job writable CoW snapshot
# of the host-owned RO warm base at $ENACT_WARM_BASE (/cache/warm-base).
# 1. Use the job-private CoW CARGO_HOME when present (0 Cargo package-cache lock waits).
# 2. Point Cargo at its pre-warmed target dir when present (0 R2 target bytes, 0 3p compiles).
# 3. Restore st_mtime_ns from $ENACT_WARM_BASE/repo/{rust,proto} for byte-identical regular
#    files so untouched workspace crates hit 0 recompiles while modified/new files rebuild.
if [ -n "${ENACT_WARM_BASE:-}" ]; then
    if [ -d "$ENACT_WARM_BASE/cargo" ]; then
        export CARGO_HOME="$ENACT_WARM_BASE/cargo"
        echo "rust_ci_env.sh: using Btrfs warm-base CARGO_HOME=$CARGO_HOME" >&2
    fi
    if [ -d "$ENACT_WARM_BASE/repo/rust/target" ] && [ -z "${CARGO_TARGET_DIR:-}" ]; then
        export CARGO_TARGET_DIR="$ENACT_WARM_BASE/repo/rust/target"
        echo "rust_ci_env.sh: using Btrfs warm-base CARGO_TARGET_DIR=$CARGO_TARGET_DIR" >&2
    fi
    if [ -d "$ENACT_WARM_BASE/repo/rust" ] && [ -d "$PWD/rust" ] && [ -z "${_ENACT_RUST_MTIMES_RESTORED:-}" ]; then
        export _ENACT_RUST_MTIMES_RESTORED=1
        python3 - "$ENACT_WARM_BASE/repo" "$PWD" <<'PY' >&2 || true
import os, stat, sys, time

warm_repo, dst_repo = sys.argv[1], sys.argv[2]
t0 = time.monotonic()
restored = 0
checked = 0
dirs_restored = 0
skip_dirs = {"target", ".git", "node_modules", "__pycache__"}

for sub in ("rust", "proto"):
    dst_root = os.path.join(dst_repo, sub)
    src_root = os.path.join(warm_repo, sub)
    if not os.path.isdir(dst_root) or not os.path.isdir(src_root):
        continue
    # Track directories bottom-up so unchanged dirs (e.g. proto/ watched by tonic_build's
    # `cargo:rerun-if-changed=../../proto`) also get their warm-base st_mtime_ns restored,
    # while any directory with a modified, added, or deleted descendant stays untouched.
    dirty_dirs = set()
    walked = []
    for dirpath, dirnames, filenames in os.walk(dst_root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        walked.append((dirpath, list(dirnames), list(filenames)))
    for dirpath, dirnames, filenames in reversed(walked):
        rel_dir = os.path.relpath(dirpath, dst_repo)
        src_dir = os.path.join(warm_repo, rel_dir)
        if not os.path.isdir(src_dir):
            dirty_dirs.add(dirpath)
            continue
        dir_dirty = any(os.path.join(dirpath, d) in dirty_dirs for d in dirnames)
        try:
            src_entries = {e for e in os.listdir(src_dir) if e not in skip_dirs}
            dst_entries = set(dirnames) | set(filenames)
            if src_entries != dst_entries:
                dir_dirty = True
        except OSError:
            dir_dirty = True
        for fn in filenames:
            dst_p = os.path.join(dirpath, fn)
            src_p = os.path.join(src_dir, fn)
            try:
                st_dst = os.lstat(dst_p)
                if not stat.S_ISREG(st_dst.st_mode):
                    dir_dirty = True
                    continue
                st_src = os.lstat(src_p)
                if not stat.S_ISREG(st_src.st_mode):
                    dir_dirty = True
                    continue
            except OSError:
                dir_dirty = True
                continue
            checked += 1
            if st_dst.st_mtime_ns == st_src.st_mtime_ns:
                continue
            if st_dst.st_size != st_src.st_size:
                dir_dirty = True
                continue
            try:
                with open(dst_p, "rb") as fd_dst, open(src_p, "rb") as fd_src:
                    if fd_dst.read() != fd_src.read():
                        dir_dirty = True
                        continue
                os.utime(dst_p, ns=(st_src.st_atime_ns, st_src.st_mtime_ns))
                restored += 1
            except OSError:
                dir_dirty = True
                continue
        if dir_dirty:
            dirty_dirs.add(dirpath)
        else:
            try:
                st_src_d = os.lstat(src_dir)
                st_dst_d = os.lstat(dirpath)
                if stat.S_ISDIR(st_src_d.st_mode) and stat.S_ISDIR(st_dst_d.st_mode):
                    if st_dst_d.st_mtime_ns != st_src_d.st_mtime_ns:
                        os.utime(dirpath, ns=(st_src_d.st_atime_ns, st_src_d.st_mtime_ns))
                        dirs_restored += 1
            except OSError:
                dirty_dirs.add(dirpath)

elapsed = time.monotonic() - t0
print(
    f"rust_ci_env.sh: restored mtimes for {restored}/{checked} unchanged files "
    f"and {dirs_restored} dirs from {warm_repo} in {elapsed:.2f}s"
)
PY
    fi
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

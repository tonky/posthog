#!/usr/bin/env bash
# The rust workspace's tests, as ci-rust.yml's test job runs them: the databases first (the
# Django schema the services read, the persons and behavioral-cohorts sqlx migrations), then
# each package's tests on its own (`cargo nextest run --profile ci -p <package>`: one retry,
# in the package's own feature resolution) and its doctests. Arguments: the test binaries to
# run, each by its root file, relative to the caller's directory (from the checkout:
# rust/<package>/src/lib.rs for the library's unit tests, src/main.rs, src/bin/<x>.rs,
# tests/<x>.rs); none: every package's.
# --ignored: instead, the `--run-ignored only` steps ci-rust.yml runs after a package's tests
# (cymbal's and usage-ingestion's: ignored_tests below), each test by the file declaring it
# (rust_services:test_ignored's targets); none: all of them.
#
# In a recording run on Linux ($ENACT_FOOTPRINT_DIR), each target $ENACT_FOOTPRINT_TARGETS
# names (all it runs without it) runs alone under `enact trace run`, and rust_footprint.py adds
# what its test binary was built from to its footprint.
set -euo pipefail
ignored=0
if [ "${1:-}" = "--ignored" ]; then ignored=1; shift; fi
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
# enact gives the targets relative to the task's directory (rust/, as `../rust/<x>`): from
# here on they are repository-relative.
if [ "$#" -gt 0 ]; then
    given=()
    for target in "$@"; do
        dir="$(cd "$(dirname "$target")" 2>/dev/null && pwd -P)" || dir="$(dirname "$target")"
        given+=("${dir#"$root"/}/$(basename "$target")")
    done
    set -- "${given[@]}"
fi

# ci-rust.yml's `--run-ignored only` steps: each package's filter, the step's own, and the
# tests they run, by the file declaring them (test_ignored's target_scope.tests), with their
# nextest binary. tests/overlay.rs holds these to ci-rust.yml's steps and the suite.
ignored_filter() {
    case "$1" in
        # The rate limiter's Redis tests: cymbal's other ignored ones (the notifications'
        # token bucket) don't match it, and ci-rust.yml runs none of them.
        cymbal) echo 'test(rate_limiting)' ;;
        usage-ingestion) echo '' ;;
        cohort-stream-processor) echo 'kind(test)' ;;
        feature-flags) echo 'binary(stall_recovery)' ;;
        *) return 1 ;;
    esac
}
ignored_tests=(
    "rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs cymbal"
    "rust/usage-ingestion/tests/e2e.rs usage-ingestion::e2e"
    "rust/usage-ingestion/tests/load.rs usage-ingestion::load"
    "rust/usage-ingestion/tests/counters.rs usage-ingestion::counters"
    "rust/cohort-stream-processor/tests/cascade_consumer.rs cohort-stream-processor::cascade_consumer"
    "rust/cohort-stream-processor/tests/events_consumer.rs cohort-stream-processor::events_consumer"
    "rust/cohort-stream-processor/tests/merge_consumer.rs cohort-stream-processor::merge_consumer"
    "rust/cohort-stream-processor/tests/merge_durability.rs cohort-stream-processor::merge_durability"
    "rust/cohort-stream-processor/tests/ownership_fence.rs cohort-stream-processor::ownership_fence"
    "rust/cohort-stream-processor/tests/seed_consumer.rs cohort-stream-processor::seed_consumer"
    "rust/feature-flags/tests/stall_recovery.rs feature-flags::stall_recovery"
)
if [ "$ignored" -eq 1 ] && [ "$#" -eq 0 ]; then
    for row in "${ignored_tests[@]}"; do
        _t="${row%% *}"
        case "${ENACT_COMPONENT:-}" in
            rust_test_flags)              [[ "$_t" == rust/cymbal/* || "$_t" == rust/feature-flags/* ]] || continue ;;
            rust_feature_flags)           [[ "$_t" == rust/feature-flags/* ]] || continue ;;
            rust_cymbal)                  [[ "$_t" == rust/cymbal/* ]] || continue ;;
            rust_test_ingestion)          [[ "$_t" == rust/usage-ingestion/* ]] || continue ;;
            rust_test_cohorts|rust_cohort_stream_processor) [[ "$_t" == rust/cohort-stream-processor/* ]] || continue ;;
        esac
        set -- "$@" "$_t"
    done
    unset _t
fi
cd "$root"
# Self-hosted rust_services:test_build compiles under /home/runner/_work/posthog/posthog,
# while GitHub-hosted ubuntu-26.04 checks out under /home/runner/work/posthog/posthog.
# Bridge compile-time env!("CARGO_MANIFEST_DIR") lookups (common-geoip, capture parity)
# so prebuilt x86_64 nextest archives run identically on hosted runners.
if [ "$root" = "/home/runner/work/posthog/posthog" ] && [ ! -e /home/runner/_work ] && [ -d /home/runner/work ]; then
    ln -s /home/runner/work /home/runner/_work 2>/dev/null || true
fi
# Prebuilt proc-macro test binaries (e.g. common-sqlx-macros) dynamically link libstd-*.so
# via the build host's rustc sysroot RUNPATH (/cache/repo/enve-store/...); add the local
# rustc sysroot lib dir so x86_64 nextest archives built on ibp8 run on ubuntu-26.04.
if command -v rustc >/dev/null 2>&1; then
    for _rustc_lib in "$(rustc --print target-libdir)" "$(rustc --print sysroot)/lib"; do
        [ -d "$_rustc_lib" ] || continue
        case ":${LD_LIBRARY_PATH:-}:" in
            *":$_rustc_lib:"*) ;;
            *) export LD_LIBRARY_PATH="$_rustc_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ;;
        esac
    done
    unset _rustc_lib
fi
if [ -f showcase/scripts/snapshot_root.sh ]; then
    # shellcheck source=snapshot_root.sh
    source showcase/scripts/snapshot_root.sh
fi
# shellcheck source=test_databases.sh
source showcase/scripts/test_databases.sh
if [ -f showcase/scripts/template_lock.sh ]; then
    # shellcheck source=template_lock.sh
    source showcase/scripts/template_lock.sh
fi

pg_url=""
persons=""
if [ "${ENACT_RUST_NO_POSTGRES:-0}" != "1" ] && [ -n "${PGHOST:-}" ] && [ -n "${PGPORT:-}" ]; then
    pg_url="postgres://${PGUSER}:${PGPASSWORD:-posthog}@${PGHOST}:${PGPORT}"
    persons="$pg_url/posthog_persons"
    if [ "${ENACT_RUST_NO_TEST_DB:-0}" != "1" ] && { [ "$ignored" -eq 0 ] || [[ " $* " == *" rust/feature-flags/"* ]]; }; then
    # ci-rust.yml's setup_test_environment migrates test_posthog (Django + behavioral_cohorts)
    # and posthog_persons (sqlx persons). Clone both pre-migrated templates directly (0 SQLx
    # migrations on warm hit; with_templates still runs sync_sqlx_migrations incrementally if a
    # PR adds a new migration).
        with_templates fresh_rust_clones test_posthog_rust posthog_persons
        export TEST_DATABASE_URL="$pg_url/test_posthog_rust"
        # As ci-rust.yml: the persons database feature-flags reads and writes.
        export PERSONS_READ_DATABASE_URL="$persons" PERSONS_WRITE_DATABASE_URL="$persons"
        # As ci-rust.yml: the GeoIP database the feature-flags handler tests resolve (share/ is ignored).
        showcase/scripts/exclusive.sh geoip bin/download-mmdb
    fi
fi
if [ "$ignored" -ne 0 ]; then
    if [[ " $* " == *" rust/usage-ingestion/"* ]]; then
        # (cymbal's ignored tests need their Redis alone.) usage-ingestion's e2e and load tests read ClickHouse's billing usage records, which its
        # Kafka engine table consumes from the topic the service produces to. ci-rust.yml's
        # setup_test_environment creates them in posthog_test, beside the suffixed topics. The jobs
        # of a run share its ClickHouse and Kafka (the nodejs suite resets posthog_test), so this
        # job's are a backend shard's: Django suffixes the database and every topic with
        # PYTEST_XDIST_WORKER (posthog_test_<worker>, <topic>_test_<worker>).
        worker="$(test_worker_name "${ENACT_COMPONENT:-rust_services}" "${ENACT_JOB:-test_ignored}" 1)"
        PYTEST_XDIST_WORKER="$worker" TEST=1 uv run --no-sync python manage.py setup_test_environment --only-clickhouse
        uv run --no-sync python showcase/scripts/create_test_kafka_topics.py --worker "$worker"
    fi
fi
# ci-rust.yml's environment: none of the profile's settings (rust_ci_env.sh).
# shellcheck source=rust_ci_env.sh
source showcase/scripts/rust_ci_env.sh

# Where the tests reach the services: this run's instance ports (enve E7), which the tests read
# from these variables (patches/0002) instead of the ports upstream's compose stack publishes.
# Passed after the unsets: DATABASE_URL and KAFKA_HOSTS are profile names too. DATABASE_URL is
# what sqlx::test connects to, else rust/.env's. Object storage by address: an S3 client
# addresses a bucket on a host name as `<bucket>.<host>` (common-s3's), which glibc doesn't
# resolve for localhost; on an IP it uses the path.
# Normalize PKG_CONFIG_PATH so rust-test / rust-test-pg-redis match rust/enve.cue byte-for-byte
# (drop redis's jemalloc pkgconfig dir and keep python3 before linux-pam), preventing openssl-sys
# and libz-sys build scripts from invalidating the warm rust-test-target-* pack.
if [ -n "${PKG_CONFIG_PATH:-}" ]; then
    _pkg_front=() _pkg_py=() _pkg_pam=() _pkg_rest=()
    IFS=: read -ra _pkg_dirs <<< "$PKG_CONFIG_PATH"
    for _d in "${_pkg_dirs[@]}"; do
        case "$_d" in
            ""|*jemalloc*) continue ;;
            *openssl*|*libxcrypt*) _pkg_front+=("$_d") ;;
            *python3*) _pkg_py+=("$_d") ;;
            *linux-pam*) _pkg_pam+=("$_d") ;;
            *) _pkg_rest+=("$_d") ;;
        esac
    done
    _pkg_merged=(
        ${_pkg_front[@]+"${_pkg_front[@]}"}
        ${_pkg_py[@]+"${_pkg_py[@]}"}
        ${_pkg_pam[@]+"${_pkg_pam[@]}"}
        ${_pkg_rest[@]+"${_pkg_rest[@]}"}
    )
    PKG_CONFIG_PATH="$(IFS=:; echo "${_pkg_merged[*]}")"
    export PKG_CONFIG_PATH
    unset _pkg_front _pkg_py _pkg_pam _pkg_rest _pkg_dirs _pkg_merged _d
fi

endpoints=(
    OPENSSL_NO_VENDOR=1
    CHECKPOINT_S3_REGION=us-east-1
    CHECKPOINT_S3_BUCKET=posthog
    CHECKPOINT_S3_ACCESS_KEY_ID=object_storage_root_user
    CHECKPOINT_S3_SECRET_ACCESS_KEY=object_storage_root_password
    # No container runtime: the testcontainers tests (the k3s_integration binaries and
    # common-redis's) boot theirs in Docker, which the services here never run in. A host
    # with Docker (OrbStack's socket on the Mac) would otherwise start them. cymbal's read
    # TEST_REDIS_URL instead (patches/0003).
    DOCKER_HOST="unix:///nonexistent/docker.sock"
)
[ -n "$pg_url" ] && endpoints+=(
    DATABASE_URL="$pg_url/posthog"
    TEST_PERSONS_DATABASE_URL="$persons"
)
[ -n "${ENVE_SERVICE_REDIS_PORT:-}" ] && endpoints+=(TEST_REDIS_URL="redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT:-}/")
[ -n "${ENVE_SERVICE_KAFKA_PORT:-}" ] && endpoints+=(KAFKA_HOSTS="127.0.0.1:${ENVE_SERVICE_KAFKA_PORT:-}")
[ -n "${ENVE_SERVICE_SEAWEEDFS_PORT:-}" ] && endpoints+=(
    OBJECT_STORAGE_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT:-}"
    CHECKPOINT_S3_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT:-}"
)
[ -n "${ENVE_SERVICE_SEAWEEDFS_OPEN_PORT:-}" ] && endpoints+=(SEAWEEDFS_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_OPEN_PORT:-}")
[ -n "${ENVE_SERVICE_ETCD_PORT:-}" ] && endpoints+=(ETCD_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_ETCD_PORT:-}")

# The tests the job's target_scope.not_run leaves out (components.cue says why): the
# k3s_integration binaries, each test booting Kubernetes in Docker. Left out by binary, as
# `<package>::<binary>`; tests/overlay.rs holds this list to the not_run files.
not_run=(
    k8s-awareness::k3s_integration
    kafka-assigner::k3s_integration
    personhog-coordination::k3s_integration
)

cd rust
# The overlay's scheduling over upstream's nextest config (rust_nextest.toml says why).
tool_config="posthog-overlay:$(cd ../showcase/scripts && pwd)/rust_nextest.toml"
repo="$(cd .. && pwd)"

# Recording: the binaries to trace, on Linux only (enact's tracer is eBPF).
record=0
if [ -n "${ENACT_FOOTPRINT_DIR:-}" ] && [ "$(uname -s)" = Linux ]; then
    record=1
fi

traces=""
extracted_archives=""
_cleanup_rust_tests() {
    [ -n "$traces" ] && rm -rf "$traces" || true
    [ -n "$extracted_archives" ] && rm -rf "$extracted_archives" || true
}
trap _cleanup_rust_tests EXIT

# Optional prebuilt nextest archives materialized by `rust_services:test_build`
# (`.enact/state/rust-test-archives/{workspace,<package>}.tar.zst`). Verified against
# `$(uname -s)-$(uname -m)` so an archive built on one architecture can never be
# executed on another. In recording mode (`$record -eq 1`), archives are used whenever
# precomputed `static-footprints/rust_passed.json` is also present, avoiding redundant
# per-crate Cargo compilation on downstream shards.
archive_dir="$repo/.enact/state/rust-test-archives"
host_arch_tag="$(uname -s)-$(uname -m)"
use_archives=0
if [ -d "$archive_dir" ]; then
    if [ ! -f "$archive_dir/arch.txt" ]; then
        echo "✗ run_rust_tests.sh: $archive_dir missing arch.txt; refusing untrusted archive" >&2
        exit 1
    fi
    archive_arch_tag="$(cat "$archive_dir/arch.txt")"
    if [ "$archive_arch_tag" != "$host_arch_tag" ]; then
        echo "✗ run_rust_tests.sh: archive arch '$archive_arch_tag' does not match host '$host_arch_tag'" >&2
        exit 1
    fi
    if [ "$record" -eq 0 ] || [ -f "$archive_dir/static-footprints/rust_passed.json" ]; then
        use_archives=1
        extracted_archives="$(mktemp -d)"
    fi
fi

# Extract each `.tar.zst` archive at most once per shard via `cargo-nextest nextest list`
# so running or tracing dozens of test targets reuses the unpacked binaries directly without
# re-extracting a multi-hundred-MiB archive on every target.
ensure_extracted_archive() {
    local name="$1" archive_file="$2"
    local dest="$extracted_archives/$name"
    if [ ! -f "$dest/target/nextest/binaries-metadata.json" ]; then
        mkdir -p "$dest"
        cargo-nextest nextest list \
            --archive-file "$archive_file" \
            --extract-to "$dest" \
            --extract-overwrite \
            --list-type binaries-only >/dev/null
    fi
}

# Every workspace member's test binaries (`cargo metadata`'s targets cargo tests), by root
# file, with its package and nextest binary id. When prebuilt archives are present, read the
# producer's precomputed `workspace-metadata.json` (or the extracted archive's embedded
# `cargo-metadata.json`) so archive-backed shards never invoke `cargo metadata` (which would
# update the crates.io index and download ~1,200 crates on cold runners). Plain arrays, and
# empty ones expanded as ${a[@]+...}: the overlay's tests run this with macOS's bash 3.
if [ "$use_archives" -eq 1 ] && [ -f "$archive_dir/workspace-metadata.json" ]; then
    metadata="$(cat "$archive_dir/workspace-metadata.json")"
elif [ "$use_archives" -eq 1 ] && [ -f "$archive_dir/workspace.tar.zst" ]; then
    ensure_extracted_archive "workspace" "$archive_dir/workspace.tar.zst"
    metadata="$(cat "$extracted_archives/workspace/target/nextest/cargo-metadata.json")"
else
    metadata="$(cargo metadata --no-deps --format-version 1)"
fi
members=() files=() packages=() binary_ids=() doctests=()
while IFS= read -r package; do members+=("$package"); done < <(jq -r '(.workspace_members | map({(.): true}) | add) as $wm | .packages[] | select($wm[.id]) | .name' <<<"$metadata" | sort)
while IFS=$'\t' read -r file package binary doc; do
    files+=("$file") packages+=("$package") binary_ids+=("$binary") doctests+=("$doc")
done < <(jq -r '(.workspace_root + "/") as $ws
    | (.workspace_members | map({(.): true}) | add) as $wm
    | .packages[] | select($wm[.id]) | .name as $p | .targets[]
    | select(.test and ((."required-features" // []) | length == 0))
    | ["rust/" + (.src_path | ltrimstr($ws)), $p,
       (if .kind[0] == "bin" then "\($p)::bin/\(.name)" elif .kind[0] == "test" then "\($p)::\(.name)" else $p end),
       (if (.kind | index("lib")) then "doc" else "-" end)]
    | @tsv' <<<"$metadata" | sort)

# What runs: each target (run_targets) and its binary (run_ix, an index into those). The
# given binaries, else every one but the not_run ones; with --ignored, the given ignored
# tests' files, each with the binary ignored_tests names.
run_ix=() run_targets=()
if [ "$ignored" -eq 0 ] && [ "$#" -eq 0 ]; then
    for i in "${!files[@]}"; do
        skip=0
        if [ -n "${ENACT_RUST_DOMAIN_PKGS:-}" ]; then
            case ",${ENACT_RUST_DOMAIN_PKGS}," in
                *",${packages[$i]},"*) ;;
                *) skip=1 ;;
            esac
        fi
        for binary in "${not_run[@]}"; do [ "${binary_ids[$i]}" = "$binary" ] && skip=1; done
        [ "$skip" -eq 1 ] || { run_ix+=("$i") && run_targets+=("${files[$i]}"); }
    done
fi
for file in "$@"; do
    found="" binary=""
    if [ "$ignored" -eq 1 ]; then
        for row in "${ignored_tests[@]}"; do [ "${row%% *}" = "$file" ] && binary="${row#* }"; done
        [ -n "$binary" ] || { echo "✗ run_rust_tests.sh: $file declares no ignored test ci-rust.yml runs" >&2; exit 64; }
    fi
    for i in "${!files[@]}"; do
        if [ -n "$binary" ]; then [ "${binary_ids[$i]}" = "$binary" ]; else [ "${files[$i]}" = "$file" ]; fi \
            && found="$i" && break
    done
    [ -n "$found" ] || { echo "✗ run_rust_tests.sh: $file is no test binary's root file" >&2; exit 64; }
    run_ix+=("$found") run_targets+=("$file")
done

# A package's build: `-p <package>` alone, as ci-rust.yml's. Each package resolves its own
# features: built together, the workspace's resolution would differ from a package's own
# (rustls with both crypto providers, serde_json's float_roundtrip, flate2's zlib-rs backend)
# and fail tests upstream passes. cohort-seeder's tests need ci-rust.yml's features.
own_build() {
    local _warm_pkgs=""
    if [ -n "${ENACT_RUST_WARM_PKGS:-}" ] && [ -f "${CARGO_TARGET_DIR:-$root/rust/target}/.enact-source-mtimes.json" ]; then
        _warm_pkgs="${ENACT_RUST_WARM_PKGS}"
    fi
    if [ -n "$_warm_pkgs" ] && [ "$1" != "cohort-seeder" ] && [ "$1" != "capture" ] && [ "$1" != "personhog-router" ] && [ "$1" != "personhog-common" ]; then
        own=()
        local _dp
        for _dp in ${_warm_pkgs//,/ }; do
            case "$_dp" in
                cohort-seeder|capture|personhog-router|personhog-common) continue ;;
            esac
            own+=(-p "$_dp")
        done
    else
        own=(-p "$1")
        if [ "$1" = cohort-seeder ]; then own+=(--features "pg-test-support,ch-test-support"); fi
    fi
}

# Recording target list: those $ENACT_FOOTPRINT_TARGETS names, else every one that runs.
wanted_list=""
if [ "$record" -eq 1 ]; then
    if [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ]; then
        wanted_list="$(cat "$ENACT_FOOTPRINT_TARGETS")"
    else
        for target in ${run_targets[@]+"${run_targets[@]}"}; do wanted_list+="$target"$'\n'; done
    fi
    traces="$(mktemp -d)"
    mkdir "$traces/build"
    if [ "$use_archives" -eq 0 ]; then
        _host_triple="$(rustc -vV 2>/dev/null | sed -n 's/^host: //p')"
        if [ -n "$_host_triple" ]; then
            cargo metadata --format-version 1 --filter-platform "$_host_triple" >"$traces/build/metadata.json"
        else
            cargo metadata --format-version 1 >"$traces/build/metadata.json"
        fi
        unset _host_triple
    fi
fi
wanted() { case $'\n'"$wanted_list"$'\n' in *$'\n'"$1"$'\n'*) return 0 ;; esac; return 1; }

status=0 passed=()
# <package> <filter> [command prefix...]: the package's run, as ci-rust.yml's. With $prebuilt
# (`nextest list`'s binaries of the package), it runs those without cargo: a traced run then
# holds what its tests read, not what cargo reads checking the build is fresh (every
# member's manifest and target directories). With a prebuilt `.tar.zst` archive from
# `rust_services:test_build`, it extracts once per shard and runs directly from the unpacked
# binaries with zero Cargo compilation (both in plain runs and under `enact trace run` when
# static footprints are precomputed).
prebuilt=""
# A filter of binaries, within the package's ignored step's own filter ($tests).
with_tests() { if [ -n "$tests" ]; then echo "($1) & $tests"; else echo "$1"; fi; }
nextest() {
    local package="$1" filter="$2"
    shift 2
    local own
    own_build "$package"
    local effective_filter="$filter"
    # When ENACT_RUST_WARM_PKGS is set with a warm mtimes pack, own_build passes the pack's
    # exact warm `-p` set for non-isolated packages, while we scope nextest execution to this
    # package via `-E package(=$package)`. Otherwise own_build uses plain `-p <pkg>`.
    local _warm_pkgs=""
    if [ -n "${ENACT_RUST_WARM_PKGS:-}" ] && [ -f "${CARGO_TARGET_DIR:-$root/rust/target}/.enact-source-mtimes.json" ]; then
        _warm_pkgs="${ENACT_RUST_WARM_PKGS}"
    fi
    if [ -n "$_warm_pkgs" ] && [ "$package" != "cohort-seeder" ] && [ "$package" != "capture" ] && [ "$package" != "personhog-router" ] && [ "$package" != "personhog-common" ]; then
        if [ -n "$effective_filter" ]; then
            effective_filter="package(=$package) & ($effective_filter)"
        else
            effective_filter="package(=$package)"
        fi
    fi
    local nextest=(cargo nextest run "${own[@]}")
    if [ -n "$prebuilt" ]; then
        nextest=(cargo-nextest nextest run --binaries-metadata "$prebuilt"
            --cargo-metadata "$traces/build/metadata.json" --workspace-remap "$PWD")
    elif [ "$use_archives" -eq 1 ] && [ -f "$archive_dir/$package.tar.zst" ]; then
        ensure_extracted_archive "$package" "$archive_dir/$package.tar.zst"
        local dest="$extracted_archives/$package"
        nextest=(cargo-nextest nextest run
            --binaries-metadata "$dest/target/nextest/binaries-metadata.json"
            --cargo-metadata "$dest/target/nextest/cargo-metadata.json"
            --target-dir-remap "$dest/target"
            --workspace-remap "$PWD")
    elif [ "$use_archives" -eq 1 ] && [ -f "$archive_dir/workspace.tar.zst" ]; then
        ensure_extracted_archive "workspace" "$archive_dir/workspace.tar.zst"
        local dest="$extracted_archives/workspace"
        nextest=(cargo-nextest nextest run
            --binaries-metadata "$dest/target/nextest/binaries-metadata.json"
            --cargo-metadata "$dest/target/nextest/cargo-metadata.json"
            --target-dir-remap "$dest/target"
            --workspace-remap "$PWD")
        effective_filter="package(=$package) & ($filter)"
    fi
    local args=(--profile ci --tool-config-file "$tool_config" --no-tests=pass -E "$effective_filter")
    # As ci-rust.yml's ignored steps: one at a time (the load test's throughput stays clean).
    [ "$ignored" -eq 0 ] || args+=(--run-ignored only --test-threads=1)
    local run=(env "${unset_args[@]}" "${endpoints[@]}")
    case "$ignored:$package" in
        # Its sqlx pool's limit.
        0:property-defs-rs) args+=(--test-threads=4) ;;
        0:batch-import-worker | 0:cohort-core | 0:common-cohort-team-access)
            run+=(DATABASE_URL="${TEST_DATABASE_URL:-}")
            ;;
        # The Postgres and ClickHouse tests, against the Django schema's database and this
        # run's ClickHouse (the seeder's CLICKHOUSE_URL; upstream's is its default
        # localhost:8123).
        0:cohort-seeder)
            _ch_port="${ENVE_SERVICE_CLICKHOUSE_PORT:-}"
            [ -n "$_ch_port" ] || { echo "clickhouse is not running" >&2; exit 1; }
            run+=(DATABASE_URL="$TEST_DATABASE_URL"
                CLICKHOUSE_URL="http://127.0.0.1:${_ch_port}")
            ;;
        # The rate limiter's tests each empty their Redis first (patches/0003): a database of
        # their own (enve.cue's redis).
        1:cymbal) run+=(TEST_REDIS_URL="redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT:-}/2") ;;
        # The e2e, load and counters tests, on this job's database and topic, and the
        # cluster-enabled Valkey (the counters' default 127.0.0.1:6390, compose's).
        1:usage-ingestion)
            _ch_port="${ENVE_SERVICE_CLICKHOUSE_PORT:-}"
            _vk_port="${ENVE_SERVICE_VALKEY_CLUSTER_PORT:-}"
            [ -n "$_ch_port" ] || { echo "clickhouse is not running" >&2; exit 1; }
            [ -n "$_vk_port" ] || { echo "valkey-cluster is not running" >&2; exit 1; }
            run+=(USAGE_INGESTION_E2E_CLICKHOUSE_DATABASE="posthog_test_${worker}"
                USAGE_INGESTION_E2E_TOPIC="clickhouse_billing_usage_records_test_${worker}"
                USAGE_INGESTION_E2E_LOAD_REQUESTS=2000
                USAGE_INGESTION_E2E_KAFKA_HOSTS="127.0.0.1:${ENVE_SERVICE_KAFKA_PORT:-}"
                USAGE_INGESTION_E2E_CLICKHOUSE_URL="http://127.0.0.1:${_ch_port}"
                USAGE_INGESTION_REDIS_URL="redis://127.0.0.1:${_vk_port}")
            ;;
    esac
    "$@" "${run[@]}" "${nextest[@]}" "${args[@]}"
}

# Runs a batch of non-ignored workspace-archive binaries in a single `cargo-nextest` invocation
# so `workspace.tar.zst` metadata is parsed once and all assigned binaries schedule in parallel
# across the runner's CPUs. Preserves `PASS [...] <binary_id> <test_name>` lines for Gate 93
# receipt binding (`outcomes/rust_test.rs`).
nextest_workspace_batch() {
    local filter="$1"
    shift
    ensure_extracted_archive "workspace" "$archive_dir/workspace.tar.zst"
    local dest="$extracted_archives/workspace"
    local nextest=(cargo-nextest nextest run
        --binaries-metadata "$dest/target/nextest/binaries-metadata.json"
        --cargo-metadata "$dest/target/nextest/cargo-metadata.json"
        --target-dir-remap "$dest/target"
        --workspace-remap "$PWD")
    local args=(--profile ci --tool-config-file "$tool_config" --no-tests=pass -E "$filter")
    local run=(env "${unset_args[@]}" "${endpoints[@]}" "$@")
    "${run[@]}" "${nextest[@]}" "${args[@]}"
}

# As ci-rust.yml's test job: every package runs (a failure doesn't skip the packages after it);
# a recorded binary runs alone, traced. When running non-ignored tests from prebuilt archives
# (`use_archives=1`, `ignored=0`), group all non-recording `workspace.tar.zst` binaries with
# identical env/threading into a single `cargo-nextest` invocation to eliminate ~1.3s/package
# startup overhead and allow cross-crate parallel scheduling.
batch_ws_plain=0
if [ "$use_archives" -eq 1 ] && [ "$ignored" -eq 0 ] && [ -f "$archive_dir/workspace.tar.zst" ]; then
    batch_ws_plain=1
fi
ws_default_filter=""
ws_testdb_filter=""

for package in "${members[@]}"; do
    plain=() traced=()
    for k in ${run_ix[@]+"${!run_ix[@]}"}; do
        [ "${packages[${run_ix[$k]}]}" = "$package" ] || continue
        if [ "$record" -eq 1 ] && wanted "${run_targets[$k]}"; then traced+=("$k"); else plain+=("$k"); fi
    done
    [ "${#plain[@]}" -gt 0 ] || [ "${#traced[@]}" -gt 0 ] || continue
    # A package's ignored step keeps ci-rust.yml's filter.
    tests=""
    if [ "$ignored" -eq 1 ]; then tests="$(ignored_filter "$package")"; fi
    if [ "${#plain[@]}" -gt 0 ]; then
        if [ "$batch_ws_plain" -eq 1 ] && [ ! -f "$archive_dir/$package.tar.zst" ] && [ "$package" != "property-defs-rs" ]; then
            for k in ${plain[@]+"${plain[@]}"}; do
                case "$package" in
                    batch-import-worker | cohort-core | common-cohort-team-access)
                        ws_testdb_filter+="${ws_testdb_filter:+ | }binary_id(=${binary_ids[${run_ix[$k]}]})"
                        ;;
                    *)
                        ws_default_filter+="${ws_default_filter:+ | }binary_id(=${binary_ids[${run_ix[$k]}]})"
                        ;;
                esac
            done
        else
            filter=""
            for k in ${plain[@]+"${plain[@]}"}; do filter+="${filter:+ | }binary_id(=${binary_ids[${run_ix[$k]}]})"; done
            nextest "$package" "$(with_tests "$filter")" || status=1
        fi
    fi
    [ "${#traced[@]}" -gt 0 ] || continue
    # The traced binaries: when prebuilt archives + static footprints are available, run
    # directly from the extracted archive under `enact trace run` (zero Cargo compilation).
    # Otherwise, build (and list) untraced via Cargo, then run each binary alone under the tracer.
    if [ "$use_archives" -eq 0 ]; then
        # feature-flags/src/config.rs bakes env!("CARGO_MANIFEST_DIR") into get_maxmind_db_path()
        # in libfeature_flags.rlib; when a warm pack was built in a different runner slot, force
        # only this leaf lib to recompile (~3s, 0 3p rebuilds) so it resolves the current slot.
        if [ "$package" = "feature-flags" ] && [ -f "$root/rust/target/.enact-source-mtimes.json" ]; then
            touch "$root/rust/feature-flags/src/config.rs"
        fi
        own_build "$package"
        prebuilt="$traces/build/$package.json"
        if ! env "${unset_args[@]}" "${endpoints[@]}" cargo nextest list "${own[@]}" --list-type binaries-only \
            --message-format json >"$prebuilt"; then
            status=1 prebuilt=""
            continue
        fi
    fi
    for k in ${traced[@]+"${traced[@]}"}; do
        target="${run_targets[$k]}" filter="binary_id(=${binary_ids[${run_ix[$k]}]})"
        if nextest "$package" "$(with_tests "$filter")" \
            "$ENACT_EXE" trace run --target "$target" --outcomes --no-fingerprint \
            --reach-file "$traces/$(printf '%s' "$target" | tr '/' '_').json" --; then
            # One that read nothing in the repository leaves no footprint: rust_footprint.py
            # gives it what it was built from.
            passed+=(--passed "$target")
        else
            status=1
        fi
    done
    prebuilt=""
done

if [ -n "$ws_default_filter" ]; then
    nextest_workspace_batch "$ws_default_filter" || status=1
fi
if [ -n "$ws_testdb_filter" ]; then
    nextest_workspace_batch "$ws_testdb_filter" DATABASE_URL="${TEST_DATABASE_URL:-}" || status=1
fi

if [ "$record" -eq 1 ] && { compgen -G "$traces/rust_*.json" >/dev/null || [ "${#passed[@]}" -gt 0 ]; }; then
    # A target named by the file declaring its tests (--ignored) takes its binary's.
    binaries=()
    for k in ${run_ix[@]+"${!run_ix[@]}"}; do
        [ "${run_targets[$k]}" = "${files[${run_ix[$k]}]}" ] \
            || binaries+=(--binary "${run_targets[$k]}=${files[${run_ix[$k]}]}")
    done
    maps=()
    for map in "$traces"/rust_*.json; do [ -e "$map" ] && maps+=("$map"); done
    if [ "$use_archives" -eq 1 ] && [ -f "$archive_dir/static-footprints/rust_passed.json" ]; then
        python3 ../showcase/scripts/merge_rust_footprints.py \
            --static "$archive_dir/static-footprints/rust_passed.json" \
            --recorder "rust_footprint.py/3" \
            --out "$ENACT_FOOTPRINT_DIR" \
            ${binaries[@]+"${binaries[@]}"} ${passed[@]+"${passed[@]}"} \
            ${maps[@]+"${maps[@]}"} || status=1
    else
        # What each traced binary was built from (rust_footprint.py): its package's build
        # artifacts, as nextest built them (a no-op rebuild), and the workspace's dependency graph.
        : >"$traces/artifacts.jsonl"
        built=1
        for package in "${members[@]}"; do
            for k in ${run_ix[@]+"${!run_ix[@]}"}; do
                [ "${packages[${run_ix[$k]}]}" = "$package" ] && wanted "${run_targets[$k]}" || continue
                own_build "$package"
                env "${unset_args[@]}" "${endpoints[@]}" cargo test --no-run --message-format json "${own[@]}" \
                    >>"$traces/artifacts.jsonl" || built=0
                break
            done
        done
        if [ "$built" -eq 1 ]; then
            python3 ../.enact/recorders/rust_footprint.py --repo "$repo" --artifacts "$traces/artifacts.jsonl" \
                --metadata "$traces/build/metadata.json" --recorder "rust_footprint.py/3" \
                --out "$ENACT_FOOTPRINT_DIR" ${binaries[@]+"${binaries[@]}"} ${passed[@]+"${passed[@]}"} \
                ${maps[@]+"${maps[@]}"} || status=1
        else
            status=1
        fi
    fi
fi

# As ci-rust.yml's, the doctests of each package whose library's unit tests ran: a `lib`
# target's (`cargo test --doc` fails on a package without one, a cdylib's too).
# The ignored steps run none.
if [ "$use_archives" -eq 0 ] || [ ! -f "$archive_dir/doctests-passed.txt" ]; then
    for i in ${run_ix[@]+"${run_ix[@]}"}; do
        if [ "$ignored" -eq 0 ] && [ "${doctests[$i]}" = doc ]; then
            own_build "${packages[$i]}"
            env "${unset_args[@]}" "${endpoints[@]}" cargo test --doc "${own[@]}" || status=1
        fi
    done
fi
exit "$status"

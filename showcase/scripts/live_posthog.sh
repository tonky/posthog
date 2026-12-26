#!/usr/bin/env bash
# A live PostHog on the run's services, for the jobs that drive one over HTTP
# (run_mcp_integration.sh, run_e2e_tests.sh): upstream's workflows boot it on fixed ports
# with docker compose's services; here every database is the job's own and every listener
# takes a free port, so the job runs beside the run's other jobs.
#
# Source from the checkout root, after test_databases.sh. Then:
#   live_setup <component> <job> <redis db> <log dir>
#       the job's databases (a clone of the migrated Django template, upstream's schema-cache
#       prime; the persons template's clone; an empty ClickHouse database; its Redis
#       database flushed), and `live_run`, the env command every process runs under. Add
#       the job's own variables with `live_run+=(NAME=value ...)`.
#   live_topics, live_migrate        the Kafka topics under the job's prefix; the migrations
#   live_build_rust <package...>     debug builds as upstream's images (`live_bin`); recording
#                                    (after live_record), what their binaries were built from
#   live_start <name> <port> <url|-> <command...>   a process in the background, waited on
#   live_start_personhog, live_start_celery, live_start_web <workers>
#   live_record                      when enact records footprints: from here on, the Python
#                                    processes record what they run for every spec (setup)
#   live_each_spec <start> <run> <spec...>
#       <start> (a function starting the app's processes) then <run> <spec...> (the tests);
#       recording, once per spec: the app started afresh for it, its caches cleared, and the
#       map written (live_footprint.py), every spec holding the inputs of each Rust binary the
#       stack ran (rust_footprint.py --built-from)
# Every process started stops when the job's shell exits; on failure their logs' tails print.

_LIVE_POSTHOG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_LIVE_POSTHOG_PY="$_LIVE_POSTHOG_DIR/../../.enact/e2e/live_posthog.py"

# Align live-v1 and ch-v1 with test_databases.sh's v3 root when sourced after it
# or standalone (explicit ENACT_TEMPLATE_SNAPSHOT_DIR -> writable ENACT_HOST_CACHE/repo -> ~/.cache).
if [ -z "${SNAPSHOT_ROOT:-}" ]; then
    if [ -z "${ENACT_TEMPLATE_SNAPSHOT_DIR:-}" ] && [ -f "$_LIVE_POSTHOG_DIR/snapshot_root.sh" ]; then
        # shellcheck source=snapshot_root.sh
        source "$_LIVE_POSTHOG_DIR/snapshot_root.sh"
    fi
    SNAPSHOT_ROOT="${ENACT_TEMPLATE_SNAPSHOT_DIR:-${HOME}/.cache/enact/snapshots}"
fi

live_free_port() { python3 "$_LIVE_POSTHOG_PY" free-port --owner-pid "$$"; }

live_pids=()
live_pid_names=()

live_track_pid() { # <name> <pid>
    live_pids+=("$2")
    live_pid_names+=("$1")
}

live_untrack_pid() { # <pid>
    local target="$1" idx new_pids=() new_names=()
    for (( idx = 0; idx < ${#live_pids[@]}; idx++ )); do
        if [ "${live_pids[$idx]}" != "$target" ]; then
            new_pids+=("${live_pids[$idx]}")
            new_names+=("${live_pid_names[$idx]}")
        fi
    done
    live_pids=(${new_pids[@]+"${new_pids[@]}"})
    live_pid_names=(${new_names[@]+"${new_names[@]}"})
}

# Print all descendant PIDs of <root_pid> (depth-first, children before parent) portably on
# Linux and macOS so killing a bash wrapper also reaps its child/grandchild subprocesses.
_live_descendants() { # <root_pid>
    local root_pid="$1"
    ps -eo pid=,ppid= 2>/dev/null | awk -v root="$root_pid" '
        { kids[$2] = kids[$2] " " $1 }
        function walk(p,    n, a, i) {
            n = split(kids[p], a, " ")
            for (i = 1; i <= n; i++) {
                if (a[i] != "") {
                    walk(a[i])
                    print a[i]
                }
            }
        }
        END { walk(root) }
    '
}

_live_caller_pgid() {
    ps -o pgid= -p "$$" 2>/dev/null | tr -d ' ' || true
}

_live_isolated_pgid() { # <pid> <caller_pgid>
    local pid="$1" caller_pgid="$2" pgid
    pgid="$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ' || true)"
    if [[ "$pgid" =~ ^[0-9]+$ ]] && [ "$pgid" = "$pid" ] && [ -n "$caller_pgid" ] && [ "$pgid" != "$caller_pgid" ]; then
        printf '%s\n' "$pgid"
    fi
}

# Cancel one tracked background task (its isolated process group if any, plus all captured
# descendants so reparented children cannot survive) and untrack it without touching the
# caller's process group.
live_cancel_pid() { # <pid> [grace_ticks]
    local pid="$1" max_ticks="${2:-12}" caller_pgid pgid d tick any_alive
    local targets=("$pid")
    [ -n "$pid" ] || return 0
    caller_pgid="$(_live_caller_pgid)"
    pgid="$(_live_isolated_pgid "$pid" "$caller_pgid")"
    while IFS= read -r d; do
        [ -n "$d" ] && targets+=("$d")
    done < <(_live_descendants "$pid")

    [ -z "$pgid" ] || kill -TERM -- "-$pgid" 2>/dev/null || true
    for d in "${targets[@]}"; do kill -TERM "$d" 2>/dev/null || true; done
    for (( tick = 0; tick < max_ticks; tick++ )); do
        any_alive=0
        if [ -n "$pgid" ] && kill -0 -- "-$pgid" 2>/dev/null; then
            any_alive=1
        else
            for d in "${targets[@]}"; do
                if kill -0 "$d" 2>/dev/null; then
                    any_alive=1
                    break
                fi
            done
        fi
        [ "$any_alive" -eq 0 ] && break
        sleep 0.25
    done
    [ -z "$pgid" ] || kill -KILL -- "-$pgid" 2>/dev/null || true
    for d in "${targets[@]}"; do
        kill -0 "$d" 2>/dev/null && kill -KILL "$d" 2>/dev/null || true
    done
    wait "$pid" 2>/dev/null || true
    live_untrack_pid "$pid"
}

live_stop() {
    local status=$? pid d pgid caller_pgid log max_ticks tick any_alive
    local all_targets=() isolated_pgids=()
    if [ "${#live_pids[@]}" -gt 0 ]; then
        caller_pgid="$(_live_caller_pgid)"
        # Snapshot isolated process groups AND all descendants BEFORE signaling TERM so
        # children/grandchildren reparented when a wrapper exits are still tracked and reaped.
        for pid in "${live_pids[@]}"; do
            all_targets+=("$pid")
            pgid="$(_live_isolated_pgid "$pid" "$caller_pgid")"
            [ -z "$pgid" ] || isolated_pgids+=("$pgid")
            while IFS= read -r d; do
                [ -n "$d" ] && all_targets+=("$d")
            done < <(_live_descendants "$pid")
        done
        for pgid in ${isolated_pgids[@]+"${isolated_pgids[@]}"}; do
            kill -TERM -- "-$pgid" 2>/dev/null || true
        done
        for d in "${all_targets[@]}"; do kill -TERM "$d" 2>/dev/null || true; done
        # Recording runs need a grace window so Python processes flush ENACT_FOOTPRINT_CORE on SIGTERM;
        # non-recording runs cap graceful drain at 3s before SIGKILL so Celery/Node don't stall exit for ~40s.
        if [ -n "${live_recording:-}" ]; then
            max_ticks=60 # 15s at 0.25s
        else
            max_ticks=12 # 3s at 0.25s
        fi
        for (( tick = 0; tick < max_ticks; tick++ )); do
            any_alive=0
            for pgid in ${isolated_pgids[@]+"${isolated_pgids[@]}"}; do
                if kill -0 -- "-$pgid" 2>/dev/null; then
                    any_alive=1
                    break
                fi
            done
            if [ "$any_alive" -eq 0 ]; then
                for d in "${all_targets[@]}"; do
                    if kill -0 "$d" 2>/dev/null; then
                        any_alive=1
                        break
                    fi
                done
            fi
            [ "$any_alive" -eq 0 ] && break
            sleep 0.25
        done
        for pgid in ${isolated_pgids[@]+"${isolated_pgids[@]}"}; do
            kill -KILL -- "-$pgid" 2>/dev/null || true
        done
        for d in "${all_targets[@]}"; do
            kill -0 "$d" 2>/dev/null && kill -KILL "$d" 2>/dev/null || true
        done
        for pid in "${live_pids[@]}"; do wait "$pid" 2>/dev/null || true; done
    fi
    if [ -n "${live_base_env_file:-}" ]; then
        rm -f "$live_base_env_file" 2>/dev/null || true
    fi
    if [ "$status" -ne 0 ] && [ -n "${live_logs:-}" ]; then
        for log in "$live_logs"/*.log; do
            [ -e "$log" ] || continue
            echo "=== $log"
            tail -n 60 "$log"
        done
    fi
}

live_clone_databases() { # <database>
    fresh_django_clone "$1" || return 1
    pg -d postgres -c "DROP DATABASE IF EXISTS ${1}_persons WITH (FORCE);" >/dev/null || return 1
    clone_database "${1}_persons" "$TEMPLATE_PERSONS_DB"
}

live_base_env_file=""
live_db_is_base_clone=0
live_setup() { # <component> <job> <redis db> <log dir>
    local shard_idx="${ENACT_SHARD_INDEX:-1}"
    [[ "$shard_idx" =~ ^[0-9]+$ ]] && [ "$shard_idx" -ge 1 ] || shard_idx=1
    live_worker="$(test_worker_name "$1" "$2" "$shard_idx")"
    live_db="test_posthog_${live_worker}"
    live_ch_db="posthog_${live_worker}"
    live_logs="$4"
    rm -rf "$live_logs" && mkdir -p "$live_logs"
    trap live_stop EXIT

    with_templates live_clone_databases "$live_db"
    # Snapshot only the allowlisted non-secret base-template environment (TEST=1, base
    # CLICKHOUSE_DATABASE, PG*/ENVE_*; no tokens/secrets, no live_record trace vars) to a
    # private 0600 temp file outside the checkout (removed in live_stop) so migrate-pg's
    # cold fallback never drifts the v3 template key or triggers a duplicate pytest bootstrap.
    live_base_env_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/enact-live-base-env.XXXXXX")"
    python3 "$_LIVE_POSTHOG_PY" snapshot-base-env --out "$live_base_env_file"
    live_db_is_base_clone=1
    live_ch=(clickhouse-client --port "${CLICKHOUSE_TCP_PORT:?the env ClickHouse native port}")
    "${live_ch[@]}" -q "DROP DATABASE IF EXISTS ${live_ch_db} SYNC" >/dev/null
    live_clean_ch_keeper
    # The system log tables exist once flushed (upstream's init-db.sh): migration 0159's view
    # reads system.crash_log.
    "${live_ch[@]}" -q "SYSTEM FLUSH LOGS" >/dev/null

    live_pg_url="postgres://${PGUSER}:${PGPASSWORD:-posthog}@${PGHOST}:${PGPORT}"
    live_database="$live_pg_url/$live_db"
    live_persons="$live_pg_url/${live_db}_persons"
    live_redis="redis://127.0.0.1:${ENVE_SERVICE_REDIS_PORT:?redis is not running}/$3"
    redis-cli -u "$live_redis" flushdb >/dev/null
    live_replica_port=$(live_free_port) live_router_port=$(live_free_port) live_web_port=$(live_free_port)

    # The workflows' shared environment, over the profile's test settings: TEST unset, so Django
    # boots as upstream's does (ClickHouse writes go through Kafka, no product routing).
    # OIDC_RSA_PRIVATE_KEY is upstream's fake-key variable, made here as the settings make one
    # under TEST. CELERY_WORKER_QUEUES as "Source celery queues" exports it.
    local oidc_key
    oidc_key="$(uv run --no-sync python -c 'from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric import rsa
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
print(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.TraditionalOpenSSL, s.NoEncryption()).decode())')"
    # shellcheck source=/dev/null
    source bin/celery-queues.env
    live_run=(env -u TEST -u PYTEST_XDIST_WORKER
        DATABASE_URL="$live_database" PERSONS_DB_WRITER_URL="$live_persons"
        POSTHOG_PERSONS_DB_NAME="${live_db}_persons"
        PERSONHOG_ADDR="127.0.0.1:$live_router_port" REDIS_URL="$live_redis"
        CLICKHOUSE_DATABASE="$live_ch_db" CLICKHOUSE_SECURE=False CLICKHOUSE_VERIFY=False
        CLICKHOUSE_LOGS_CLUSTER_SECURE=False KAFKA_PREFIX="${live_worker}_"
        SKIP_SERVICE_VERSION_REQUIREMENTS=1 NO_RESTART_LOOP=1 DISABLE_SECURE_SSL_REDIRECT=True
        CELERY_METRICS_PORT="$(live_free_port)" INTERNAL_API_SECRET=posthog123
        CDP_API_URL="http://127.0.0.1:1" EMBEDDING_API_URL="http://127.0.0.1:1"
        MMDB_FILE_LOCATION="$(pwd)/share/GeoLite2-City.mmdb"
        OIDC_RSA_PRIVATE_KEY="$oidc_key" CELERY_WORKER_QUEUES="$CELERY_WORKER_QUEUES")
}

live_py() { "${live_run[@]}" uv run --no-sync python "$@"; }

# The topics the job's ClickHouse tables consume and its code produces, under its prefix
# (create_test_kafka_topics.py's list, unsuffixed as TEST unset names them, plus any extra
# unprefixed topic names passed as arguments).
live_topics() { # [extra_topic...]
    local extra_args=() topic
    for topic in "$@"; do
        [ -n "$topic" ] && extra_args+=(--extra-topics "$topic")
    done
    live_py "$_LIVE_POSTHOG_PY" create-topics ${extra_args[@]+"${extra_args[@]}"}
}

# Wait until nothing is connected to <db>; CREATE DATABASE ... TEMPLATE and DROP DATABASE fail
# while sessions remain active.
live_wait_db_free() { # <db>
    python3 "$_LIVE_POSTHOG_PY" wait-db-free --db "$1"
}

live_pg_template_ready() { # <template_db> <format_comment>
    python3 "$_LIVE_POSTHOG_PY" pg-template-ready --template-db "$1" --format-comment "$2"
}

live_migrate_pg() {
    local template_key rc=0 extra_args=()
    template_key=$(current_template_key) || return 1
    if [ -n "${live_base_env_file:-}" ] && [ -f "$live_base_env_file" ]; then
        extra_args+=(--base-env-file "$live_base_env_file")
    fi
    if [ "${live_db_is_base_clone:-0}" = "1" ]; then
        extra_args+=(--live-db-is-base-clone)
    fi
    "${live_run[@]}" python3 "$_LIVE_POSTHOG_PY" migrate-pg \
        --repo . \
        --snapshot-root "$SNAPSHOT_ROOT" \
        --live-db "$live_db" \
        --template-key "$template_key" \
        "${extra_args[@]}" || rc=$?
    live_db_is_base_clone=0
    return "$rc"
}

live_clean_ch_keeper() {
    python3 "$_LIVE_POSTHOG_PY" clean-ch-keeper --ch-db "$live_ch_db"
}

live_has_exact_ch_snapshot() {
    local ch_cmd_json
    ch_cmd_json="$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "${live_ch[@]}")"
    "${live_run[@]}" python3 "$_LIVE_POSTHOG_PY" ch-has-exact \
        --repo . \
        --snapshot-root "$SNAPSHOT_ROOT" \
        --ch-cmd-json "$ch_cmd_json"
}

live_migrate_ch() { # [--exact-only]
    local ch_cmd_json extra_args=()
    if [ "${1:-}" = "--exact-only" ]; then
        extra_args+=(--exact-only)
    fi
    ch_cmd_json="$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "${live_ch[@]}")"
    "${live_run[@]}" python3 "$_LIVE_POSTHOG_PY" migrate-ch \
        --repo . \
        --snapshot-root "$SNAPSHOT_ROOT" \
        --ch-cmd-json "$ch_cmd_json" \
        --ch-db "$live_ch_db" \
        --live-worker "$live_worker" \
        --logs-dir "${live_logs:-.}" \
        ${extra_args[@]+"${extra_args[@]}"}
}

live_ensure_geoip() {
    python3 "$_LIVE_POSTHOG_PY" ensure-geoip --repo "${1:-.}"
}

# "Prime posthog from cached schema" and the migrations: the template, like upstream's schema
# dump, lacks the routed product apps' tables, whose migration records go so `migrate` creates
# them on the default database. Then ClickHouse's (it reads posthog_instancesetting).
live_migrate() {
    live_ensure_geoip .
    live_migrate_pg
    live_migrate_ch
    # Django renders these for the pages a readiness check fetches (upstream's "Set up needed
    # files"); a built frontend's stay.
    mkdir -p frontend/dist
    local page
    for page in index layout exporter; do [ -e "frontend/dist/$page.html" ] || touch "frontend/dist/$page.html"; done
}

# Debug builds without debug assertions in the workspace's crates, as upstream's images (the
# code's debug_assert! checks panic on data invariants mid-run): rust_ci_env.sh's
# rust_no_assertions, which keeps .cargo/config.toml's rustflags and the shared dependencies.
# Recording, the build's artifacts (a no-op rebuild) and the workspace's graph go to
# live_rust_footprint, with each package's binary (`$live_bin/<package>`) by its root file.
live_rust_roots=()
live_prebuilt_footprint=""
# <command...> in rust/ with rust_ci_env.sh's build settings: the Rust jobs sharing its target
# dir build with them.
# shellcheck source=showcase/scripts/live_stage_rust.sh
source "$(dirname "${BASH_SOURCE[0]}")/live_stage_rust.sh"
live_build_rust() { # <package[:bin]...>
    local stage_dir="" all_staged=1 spec pkg bin
    if [ -n "${ENACT_LIVE_RUST_BIN_DIR:-}" ]; then
        stage_dir="$ENACT_LIVE_RUST_BIN_DIR"
    elif [ -n "${ENACT_COMPONENT:-}" ] && [ -d "$PWD/.enact/state/live-bin/${ENACT_COMPONENT}" ]; then
        stage_dir="$PWD/.enact/state/live-bin/${ENACT_COMPONENT}"
    elif [ "${GITHUB_ACTIONS:-}" = "true" ]; then
        [ -z "${ENACT_COMPONENT:-}" ] || stage_dir="$PWD/.enact/state/live-bin/${ENACT_COMPONENT}"
    fi
    if [ -n "$stage_dir" ] && [ -s "$stage_dir/built-from.json" ]; then
        for spec in "$@"; do
            bin="${spec#*:}"
            [ -x "$stage_dir/$bin" ] || { all_staged=0; break; }
        done
        if [ "$all_staged" -eq 1 ]; then
            live_bin="$(cd "$stage_dir" && pwd -P)"
            live_prebuilt_footprint="$live_bin/built-from.json"
            echo "live_build_rust: using pre-built Rust binaries from $stage_dir" >&2
            return 0
        fi
    fi
    local args=() seen_pkgs=" " root profile
    for spec in "$@"; do
        pkg="${spec%%:*}"
        case "$seen_pkgs" in
            *" $pkg "*) ;;
            *) seen_pkgs+="$pkg "; args+=(-p "$pkg") ;;
        esac
    done
    profile="$(live_in_rust rust_no_assertions)"
    local build=(env -u REDIS_URL cargo build "${args[@]}" --config "$profile")
    live_in_rust "${build[@]}"
    live_bin="$(cd rust && cargo metadata --no-deps --format-version 1 | jq -r .target_directory)/debug"
    [ -n "$live_recording" ] || return 0
    mkdir -p "$live_recording/rust"
    live_in_rust "${build[@]}" --message-format json >>"$live_recording/rust/artifacts.jsonl" &&
        (cd rust && cargo metadata --format-version 1 >"$live_recording/rust/metadata.json")
    for spec in "$@"; do
        pkg="${spec%%:*}"
        bin="${spec#*:}"
        root="$(jq -r --arg p "$pkg" --arg b "$bin" '.workspace_members as $members | .packages[]
            | select(.name == $p and (.id | IN($members[]))) | .targets[]
            | select(.name == $b and (.kind | index("bin"))) | .src_path' "$live_recording/rust/metadata.json")"
        [ -n "$root" ] || { echo "live_build_rust: $pkg builds no binary named $bin" >&2; return 1; }
        live_rust_roots+=("$root")
    done
}

# The maps live_footprint.py wrote in <dir>, into $ENACT_FOOTPRINT_DIR with what every Rust
# binary the stack ran was built from added to each spec (rust_footprint.py --built-from):
# a spec drives them all (capture, the flags service, personhog), and a change to their code
# reaches it only through their build.
live_rust_footprint() { # <dir>
    local maps=("$1"/*.json) args=() root
    [ -e "${maps[0]}" ] || return 0
    mkdir -p "$ENACT_FOOTPRINT_DIR"
    cp "$1"/*.stats "$ENACT_FOOTPRINT_DIR"/ 2>/dev/null || true
    if [ -n "${live_prebuilt_footprint:-}" ] && [ -s "$live_prebuilt_footprint" ]; then
        python3 "$_LIVE_POSTHOG_PY" merge-prebuilt-rust-footprint \
            --built "$live_prebuilt_footprint" \
            --out-dir "$ENACT_FOOTPRINT_DIR" \
            "${maps[@]}"
        echo "live_footprint: merged pre-built Rust inputs -> $ENACT_FOOTPRINT_DIR" >&2
        return 0
    fi
    if [ "${#live_rust_roots[@]}" -eq 0 ]; then
        cp "${maps[@]}" "$ENACT_FOOTPRINT_DIR"/
        return
    fi
    for root in "${live_rust_roots[@]}"; do args+=(--built-from "$root"); done
    python3 .enact/recorders/rust_footprint.py --repo "$PWD" --artifacts "$live_recording/rust/artifacts.jsonl" \
        --metadata "$live_recording/rust/metadata.json" --recorder "rust_footprint.py/3" --out "$ENACT_FOOTPRINT_DIR" \
        "${args[@]}" "${maps[@]}" || return 1
    echo "live_footprint: the build inputs of ${#live_rust_roots[@]} Rust binaries -> $ENACT_FOOTPRINT_DIR" >&2
}

# Waits until <url> answers or <port> accepts, failing when <pid> exits first.
# [tries] is in 2-second units for backwards compatibility (default 60 -> 120s timeout),
# polled every 0.25s.
live_wait_ready() { # <name> <pid> <port> <url|-> [tries]
    local timeout_s=$(( ${5:-60} * 2 ))
    python3 "$_LIVE_POSTHOG_PY" wait-ready \
        --name "$1" --pid "$2" --port "$3" --url "$4" --timeout "$timeout_s" --interval 0.25
}

# Starts <command...> in the background in its own dedicated process group (via os.setsid so
# live_stop / live_cancel_pid can reap the entire descendant tree without ever targeting the
# caller's process group), logging to <name>.log, without waiting.
# Sets LIVE_LAST_PID so callers can launch multiple independent services concurrently
# and then call live_wait_ready on each.
live_start_async() { # <name> <command...>
    local name="$1"
    shift
    if command -v python3 >/dev/null 2>&1; then
        (cd "${LIVE_CWD:-.}" && exec python3 -c 'import os,sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@") >"$live_logs/$name.log" 2>&1 &
    else
        (cd "${LIVE_CWD:-.}" && exec "$@") >"$live_logs/$name.log" 2>&1 &
    fi
    LIVE_LAST_PID=$!
    live_pids+=("$LIVE_LAST_PID")
    live_pid_names+=("$name")
}

# Starts <command...> in the background, logging to <name>.log, and waits for it on <port>
# (or <url>); a port of 0 doesn't wait. LIVE_TRIES overrides the 60 tries (120 s timeout),
# LIVE_CWD the directory it runs in.
live_start() { # <name> <port> <url|-> <command...>
    local name="$1" port="$2" url="$3"
    shift 3
    live_start_async "$name" "$@"
    [ "$port" = 0 ] || live_wait_ready "$name" "$LIVE_LAST_PID" "$port" "$url" "${LIVE_TRIES:-60}"
}

# compose's personhog-replica and personhog-router: person reads go through them (no ORM
# fallback), so they run before anything creates persons.
live_start_personhog() {
    live_start personhog-replica "$live_replica_port" - "${live_run[@]}" PRIMARY_DATABASE_URL="$live_persons" \
        GRPC_ADDRESS="127.0.0.1:$live_replica_port" METRICS_PORT="$(live_free_port)" "$live_bin/personhog-replica"
    live_start personhog-router "$live_router_port" - "${live_run[@]}" \
        REPLICA_URL="http://127.0.0.1:$live_replica_port" GRPC_ADDRESS="127.0.0.1:$live_router_port" \
        METRICS_PORT="$(live_free_port)" "$live_bin/personhog-router"
}

# "Start PostHog web & Celery worker". --no-reload: upstream's watchman thread has no
# watchman to reach either.
live_start_celery() {
    live_start celery 0 - "${live_run[@]}" uv run --no-sync python manage.py run_autoreload_celery --type=worker --no-reload
}

live_start_web() { # <workers>
    LIVE_TRIES=90 live_start server "$live_web_port" "http://127.0.0.1:$live_web_port" \
        "${live_run[@]}" uv run --no-sync python -m granian --interface asgi posthog.asgi:application \
        --host 127.0.0.1 --port "$live_web_port" --workers "$1"
}

# Footprints (ENACT_FOOTPRINT_DIR set, live_footprint.py): the Python processes started from
# here on record through enact_footprint's child mode, setup for every spec ('<shared>').
live_recording=""
live_record() {
    [ -n "${ENACT_FOOTPRINT_DIR:-}" ] || return 0
    live_recording="$(mktemp -d "${TMPDIR:-/tmp}/live-footprint.XXXXXX")"
    uv run --no-sync python .enact/recorders/live/live_footprint.py prepare "$live_recording"
    printf '%s\n' '<shared>' > "$live_recording/target"
    live_run+=(ENACT_FOOTPRINT_ROOT="$PWD" ENACT_FOOTPRINT_CHILDREN="$live_recording"
        ENACT_FOOTPRINT_CORE="${ENACT_FOOTPRINT_CORE:-$PWD/showcase/pytest_plugins/enact_footprint.py}"
        ENACT_FOOTPRINT_TARGET='<shared>'
        ENACT_FOOTPRINT_TARGET_FILE="$live_recording/target"
        PYTHONPATH="$live_recording/boot${PYTHONPATH:+:$PYTHONPATH}")
}

live_set_target() { # <target>
    printf '%s\n' "$1" > "$live_recording/target.tmp"
    mv -f "$live_recording/target.tmp" "$live_recording/target"
    sleep 0.2
}

# Stops the processes started since live_pids held <count>, SIGTERM first (a recording process
# writes its record as it exits), logs per-service shutdown timing, and forgets them.
live_stop_from() { # <count>
    local mark="$1" idx pid name t0 elapsed outcome tick any_alive
    t0=$SECONDS
    for pid in "${live_pids[@]:$mark}"; do kill "$pid" 2>/dev/null || true; done
    # Shared 15s deadline across all stopping services (polling every 0.25s) so Python
    # processes flush ENACT_FOOTPRINT_CORE concurrently without serial 60s stalls.
    for (( tick = 0; tick < 60; tick++ )); do
        any_alive=0
        for pid in "${live_pids[@]:$mark}"; do
            if kill -0 "$pid" 2>/dev/null; then
                any_alive=1
                break
            fi
        done
        [ "$any_alive" -eq 0 ] && break
        sleep 0.25
    done
    for (( idx = mark; idx < ${#live_pids[@]}; idx++ )); do
        pid="${live_pids[$idx]}"
        name="${live_pid_names[$idx]:-pid-$pid}"
        outcome="exit"
        if kill -0 "$pid" 2>/dev/null; then
            outcome="KILL"
            kill -KILL "$pid" 2>/dev/null || true
        fi
        wait "$pid" 2>/dev/null || true
        elapsed=$(( SECONDS - t0 ))
        echo "live_stop_from: service=$name pid=$pid elapsed=${elapsed}s outcome=$outcome" >&2
    done
    live_pids=("${live_pids[@]:0:$mark}")
    live_pid_names=("${live_pid_names[@]:0:$mark}")
}

# What the app cached in Redis (Django's caches, the query cache, posthog's own keys), not
# Celery's queues: a spec mustn't be served what the code of an earlier one computed.
live_clear_caches() {
    local keep keys
    keep="^(_kombu\..*|unacked.*|${CELERY_WORKER_QUEUES//,/|})\$"
    keys="$(redis-cli -u "$live_redis" --scan | rg -v "$keep" || true)"
    [ -z "$keys" ] || printf '%s\n' "$keys" | tr '\n' '\0' | xargs -0 -n 500 redis-cli -u "$live_redis" del >/dev/null
}

# Runs <run> with the specs against a warm app <start> starts once, switching target
# windows around each spec (and clearing Redis caches between them), then builds the map.
live_each_spec() { # <start> <run> <spec...>
    local each_start="$1" each_run="$2" each_spec each_n=0 each_status each_mark each_result each_results=()
    shift 2
    if [ -z "$live_recording" ]; then
        "$each_start"
        "$each_run" "$@"
        return
    fi
    each_mark=${#live_pids[@]}
    "$each_start"
    for each_spec in "$@"; do
        each_n=$((each_n + 1))
        live_clear_caches
        live_set_target "$each_spec"
        each_status=0
        ENACT_NODE_READS="$live_recording/node/$each_n" ENACT_FOOTPRINT_ROOT="$PWD" \
            ENACT_SKIPS_FILE="$live_recording/skips/$each_n.jsonl" \
            ENACT_FOOTPRINT_TARGET="$each_spec" \
            NODE_OPTIONS="--import $PWD/showcase/scripts/node_reads.mjs${NODE_OPTIONS:+ $NODE_OPTIONS}" \
            "$each_run" "$each_spec" || each_status=$?
        live_set_target '<shared>'
        each_results+=("$each_spec=$each_status")
    done
    echo "live_each_spec: [$(date -u +%Y-%m-%dT%H:%M:%SZ)] stopping app processes" >&2
    live_stop_from "$each_mark"
    echo "live_each_spec: [$(date -u +%Y-%m-%dT%H:%M:%SZ)] writing footprint map" >&2
    ENACT_FOOTPRINT_DIR="$live_recording/maps" LIVE_JOB="${0##*/}" \
        uv run --no-sync python .enact/recorders/live/live_footprint.py write "$live_recording" "${each_results[@]}"
    echo "live_each_spec: [$(date -u +%Y-%m-%dT%H:%M:%SZ)] footprint map written" >&2
    each_status=0
    live_rust_footprint "$live_recording/maps" || each_status=1
    rm -rf "$live_recording" 2>/dev/null || true
    [ "$each_status" -eq 0 ] || return 1
    for each_result in "${each_results[@]}"; do [ "${each_result##*=}" = 0 ] || return 1; done
}

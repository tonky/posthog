#!/usr/bin/env bash
# ci-e2e-playwright.yml's "Playwright E2E tests": a whole PostHog booted for end-to-end testing
# (E2E_TESTING, TEST unset) on the run's services, then Playwright's chromium (the env's
# browsers, PLAYWRIGHT_BROWSERS_PATH) driving it through the specs. As upstream: the frontend
# built (build_e2e.sh, the job's task before) and its static files collected, the databases migrated (Django, persons, ClickHouse),
# personhog's replica and router, setup_dev's user, a Celery worker, the Temporal worker and
# granian, Rust capture (its analytics and AI deployments, behind a proxy as compose's) and the
# Node.js event ingestion, then `playwright test` with CI's
# settings (one retry, --update-snapshots: capture-only, Visual Review compares). The spec
# files narrow the run, as upstream's selective mode; none runs them all.
#
#   run_e2e_tests.sh [spec files...]
#
# Everything the job starts is its own (live_posthog.sh): databases, a ClickHouse database,
# Kafka topics under its prefix, Redis database 5, and a free port per listener (upstream's
# 8000, 3307 and 6738-6746 are fixed). Its reports, artifacts and screenshots go to
# .enact/state/e2e (.enact/vitest/node_env_preload.cjs), never beside the specs.
#
# Recording footprints for enact (ENACT_FOOTPRINT_DIR set): each spec runs alone, against
# Django, Celery and the Temporal worker started afresh for it (live_each_spec,
# live_footprint.py); the frontend's build writes what each output was made from.
#
# Not started (upstream's compose profiles start them): the plugin server's CDP and the session
# replay, recording API, error tracking, logs and traces consumers.
set -euo pipefail
e2e_script_t0=$SECONDS
e2e_phase_log() { # <kv...>
    echo "run_e2e_tests: [$(date -u +%Y-%m-%dT%H:%M:%SZ)] elapsed=$(( SECONDS - e2e_script_t0 ))s $*" >&2
}
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
python3 "$root/.enact/e2e/live_posthog.py" install-compiled-modules --repo "$root" || true
# enact gives the specs relative to the task's directory (or via @<targets_file> /
# ENACT_TARGETS_FILE); Playwright matches them against absolute paths, so they go from the
# checkout's root, as upstream's selection names them.
raw_args=("$@")
if [ "${#raw_args[@]}" -eq 1 ] && [[ "${raw_args[0]}" == @* ]]; then
    target_list="${raw_args[0]#@}"
    raw_args=()
    if [ -z "$target_list" ]; then
        echo "✗ run_e2e_tests.sh: empty target list (@)" >&2
        exit 64
    fi
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ [^[:space:]] ]] && raw_args+=("$line")
    done < "$target_list"
    if [ "${#raw_args[@]}" -eq 0 ]; then
        echo "✗ run_e2e_tests.sh: empty target list ($target_list)" >&2
        exit 64
    fi
elif [ "${#raw_args[@]}" -eq 0 ] && [ -n "${ENACT_TARGETS_FILE:-}" ] && [ -f "$ENACT_TARGETS_FILE" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ [^[:space:]] ]] && raw_args+=("$line")
    done < "$ENACT_TARGETS_FILE"
    if [ "${#raw_args[@]}" -eq 0 ]; then
        echo "✗ run_e2e_tests.sh: empty target list ($ENACT_TARGETS_FILE)" >&2
        exit 64
    fi
fi
specs=()
for spec in ${raw_args[@]+"${raw_args[@]}"}; do
    spec="$(cd "$(dirname "$spec")" && pwd)/$(basename "$spec")"
    specs+=("${spec#"$root"/}")
done
cd "$root"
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
# shellcheck source=live_posthog.sh
source showcase/scripts/live_posthog.sh

# The builds ("Install plugin_transpiler", the frontend's prepare, "Build frontend" and the
# ingestion's Node.js build) ran in the job's task before this one (build_e2e.sh).

shard_idx="${ENACT_SHARD_INDEX:-1}"
[[ "$shard_idx" =~ ^[0-9]+$ ]] && [ "$shard_idx" -ge 1 ] || shard_idx=1
redis_db=$(( 5 + (shard_idx - 1) % 10 ))
results="$root/.enact/state/e2e/shard-$shard_idx"
live_setup "${ENACT_COMPONENT:-e2e}" "${ENACT_JOB:-test}" "$redis_db" "$results/logs"
e2e_phase_log "phase=live_setup_done"

# Opt-in (ENACT_E2E_OVERLAP_NODE=1) unrecorded runs overlap `setup_e2e_runner.sh` with
# DB/topic/collectstatic/personhog/setup_dev startup (Board 323) and join before
# services launch. Uses live_start_async directly (dedicated PGID + EXIT trap drain).
node_setup_pid=""
node_setup_t0=0
node_setup_log=""
node_setup_done_file=""

e2e_should_overlap_node_setup() {
    [ "${ENACT_E2E_OVERLAP_NODE:-1}" = "1" ] \
        && [ -z "${live_recording:-}" ] \
        && [ -z "${ENACT_FOOTPRINT_DIR:-}" ]
}

e2e_node_setup_launch() {
    e2e_should_overlap_node_setup || return 0
    local setup_cmd="${ENACT_E2E_NODE_SETUP_CMD:-$root/showcase/scripts/setup_e2e_runner.sh}"
    local timeout_cmd=()
    command -v timeout >/dev/null 2>&1 && timeout_cmd=(timeout -k 10 10m)
    node_setup_t0=$SECONDS
    node_setup_log="$live_logs/node_setup.log"
    node_setup_done_file="$live_logs/node_setup.done_s"
    rm -f "$node_setup_done_file"
    e2e_phase_log "phase=node_setup_launch"
    live_start_async node_setup ${timeout_cmd[@]+"${timeout_cmd[@]}"} \
        bash -c '
            done_file="$1"; shift
            t0=$SECONDS
            "$@"
            rc=$?
            printf "%s %s\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(( SECONDS - t0 ))" > "$done_file"
            exit "$rc"
        ' _ "$node_setup_done_file" "$setup_cmd"
    node_setup_pid="$LIVE_LAST_PID"
}

e2e_node_setup_join() {
    [ -n "${node_setup_pid:-}" ] || return 0
    local wait_t0=$SECONDS rc=0 done_ts="-" total_s
    wait "$node_setup_pid" || rc=$?
    total_s="$(( SECONDS - node_setup_t0 ))"
    if [ -s "$node_setup_done_file" ]; then
        read -r done_ts total_s < "$node_setup_done_file" || true
    fi
    e2e_phase_log "phase=node_setup_done node_setup_total=${total_s}s node_setup_wait=$(( SECONDS - wait_t0 ))s node_setup_done_at=$done_ts"
    if [ "$rc" -ne 0 ]; then
        # Leave registered peers (setup_dev, collectstatic, granian_early, node_setup) so EXIT drains their groups.
        echo "run_e2e_tests.sh: node_setup failed ($rc)" >&2
        tail -n 60 "$node_setup_log" >&2 || true
        exit "$rc"
    fi
    if [ -s "$node_setup_log" ]; then
        # Bounded success summary so native restore/compile and pnpm root/shim results stay readable in CI logs.
        grep -E 'e2e_npm_native_cache:|Progress: resolved [0-9]+,.*done|compiling native|fallback|cold native|warning:' "$node_setup_log" \
            | tail -n 8 \
            | sed 's/^/node_setup_summary: /' >&2 || true
    fi
    live_forget_pid "$node_setup_pid"
    node_setup_pid=""
}

e2e_node_setup_launch
capture_port=$(live_free_port) capture_ai_port=$(live_free_port) proxy_port=$(live_free_port)
ingestion_port=$(live_free_port) ingestion_grpc_port=$(live_free_port) ingestion_consumer_port=$(live_free_port)
ingestion_ai_port=$(live_free_port) cdp_api_port=$(live_free_port) temporal_metrics_port=$(live_free_port) temporal_health_port=$(live_free_port)
site="http://localhost:$live_web_port"
# ci-e2e-playwright.yml's own environment.
# Use `.enact/e2e/e2e_staticfiles_settings.py` + `e2e_asgi:application` (StaticFilesStorage
# instead of ManifestStaticFilesStorage) so `collectstatic --link` avoids hashing/rewriting
# 10,800+ already esbuild-hashed frontend chunks on every shard without editing
# `posthog/settings/web.py` (preserving all Python test recordings). Export PYTHONPATH so
# `live_record` preserves `.enact/e2e` ahead of its boot shim.
export PYTHONPATH="$root/.enact/e2e${PYTHONPATH:+:$PYTHONPATH}"
LIVE_ASGI_APP="e2e_asgi:application"
# Block non-loopback egress from all runtime app/service processes with instant
# connection-refused failures (Board 358). Keep these proxy lines even though
# `e2e_staticfiles_settings.py` sets `posthoganalytics.host`: direct clients such
# as `posthog/ph_client.py::get_client` pass `https://us.i.posthog.com` explicitly
# and rely on `requests` honoring HTTP(S)_PROXY. Applied strictly to `live_run`
# and Playwright Node invocation (never `live_ensure_geoip` or `live_ensure_tiktoken`),
# keeping loopback SeaweedFS and Playwright's `/api/setup_test/` working via `NO_PROXY`.
live_run+=(E2E_TESTING=1 OPT_OUT_CAPTURE=0 CLOUD_DEPLOYMENT=E2E SITE_URL="$site" SECURE_COOKIES=0
    EMAIL_HOST=127.0.0.1 EMAIL_PORT=9 OBJECT_STORAGE_ENABLED=1
    TIKTOKEN_CACHE_DIR="$root/.enact/state/tiktoken-cache"
    HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
    http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9
    NO_PROXY=127.0.0.1,localhost,::1 no_proxy=127.0.0.1,localhost,::1
    DJANGO_SETTINGS_MODULE=e2e_staticfiles_settings)
# Django's capture_internal (a person property's edit and delete, ...) and capture_ai_internal
# post to upstream's localhost:8010, compose's proxy in front of capture and capture-ai; here
# the job's proxy (below).
proxy="http://127.0.0.1:$proxy_port"
live_run+=(CAPTURE_INTERNAL_URL="$proxy" CAPTURE_AI_INTERNAL_URL="$proxy" CDP_API_URL="http://127.0.0.1:$cdp_api_port"
    MMDB_FILE_LOCATION="$root/share/GeoLite2-City.mmdb")

# Snapshot live_run before live_record so collectstatic never runs under footprint recording
# (collectstatic copies the whole bundle: only what a spec's page fetches should count).
# Point collectstatic at the system `postgres` database (never dropped by live_migrate_pg /
# restore-setup-dev-pg) so collectstatic can overlap Phase 1, Phase 2, personhog, and setup_dev
# with zero DROP DATABASE WITH (FORCE) race.
collectstatic_env=("${live_run[@]}" DATABASE_URL="${live_pg_url}/postgres")
live_record
if [ -n "$live_recording" ] && [ ${#specs[@]} -eq 0 ]; then
    mapfile -t specs < <(git ls-files ':(glob)playwright/e2e/**/*.spec.ts' ':(glob)products/*/frontend/e2e/**/*.spec.ts')
fi

cs_launch_t0=$SECONDS
cs_done_file="$live_logs/collectstatic.done_s"
rm -f "$cs_done_file"
e2e_phase_log "phase=collectstatic_launch"
live_start_async collectstatic bash -c '
    done_file="$1"; shift
    t0=$SECONDS
    "$@"
    rc=$?
    printf "%s %s\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(( SECONDS - t0 ))" > "$done_file"
    exit "$rc"
' _ "$cs_done_file" showcase/scripts/exclusive.sh collectstatic \
    "${collectstatic_env[@]}" STATIC_PRECOMPRESS=0 STATIC_COLLECTION=1 \
    uv run --no-sync python manage.py collectstatic --noinput --link --ignore '.enact-*'
collectstatic_pid="$LIVE_LAST_PID"

# Overlap GeoIP validation/download, tiktoken cache warming, Kafka topic creation (including
# personhog topics in the same AdminClient batch), and Postgres restore/migrations.
phase1_t0=$SECONDS
live_ensure_geoip "$root" &
mmdb_pid=$!
live_ensure_tiktoken "$root" &
tiktoken_pid=$!
live_topics --extra-topics "personhog_updates,personhog_changelog_relay_dlq" &
topics_pid=$!
live_migrate_pg
mmdb_rc=0; wait "$mmdb_pid" || mmdb_rc=$?
tiktoken_rc=0; wait "$tiktoken_pid" || tiktoken_rc=$?
topics_rc=0; wait "$topics_pid" || topics_rc=$?
[ "$mmdb_rc" -eq 0 ] || { echo "run_e2e_tests.sh: download-mmdb failed ($mmdb_rc)" >&2; exit "$mmdb_rc"; }
[ "$tiktoken_rc" -eq 0 ] || { echo "run_e2e_tests.sh: ensure-tiktoken failed ($tiktoken_rc)" >&2; exit "$tiktoken_rc"; }
[ "$topics_rc" -eq 0 ] || { echo "run_e2e_tests.sh: live_topics failed ($topics_rc)" >&2; exit "$topics_rc"; }
e2e_phase_log "phase=phase1_done phase1_pg_topics_geoip=$(( SECONDS - phase1_t0 ))s"

live_migrate_ch
# Django renders these for the pages a readiness check fetches (upstream's "Set up needed
# files"); a built frontend's stay.
mkdir -p frontend/dist
for page in index layout exporter; do [ -e "frontend/dist/$page.html" ] || touch "frontend/dist/$page.html"; done
live_build_rust capture personhog-replica personhog-router ingestion-consumer personhog-leader personhog-identity personhog-identity:personhog-publisher personhog-writer personhog-changelog-relay
prefix="${live_worker}_"
etcd_endpoints="http://127.0.0.1:${ENVE_SERVICE_ETCD_PORT:?etcd is not running}"
etcd_prefix="/personhog/${live_worker}/"
etcdctl --endpoints="$etcd_endpoints" put "${etcd_prefix}config/changelog"     "{\"topic\":\"${prefix}personhog_updates\",\"partitions\":1,\"epoch\":1,\"writer_group\":\"${prefix}personhog-writer\",\"retire_groups\":[\"${prefix}personhog-changelog-relay\"],\"draining\":[]}" >/dev/null
ph_leader_port=$(live_free_port)
ph_identity_port=$(live_free_port)
ph_tables=(
    PERSON_TABLE=posthog_person
    PERSON_DISTINCT_ID_TABLE=posthog_persondistinctid
    FF_HASH_KEY_OVERRIDE_TABLE=posthog_featureflaghashkeyoverride
    LIFECYCLE_OP_TABLE=lifecycle_op
    LIFECYCLE_OP_PERSON_TABLE=lifecycle_op_person
    PERSON_PUBLISH_OUTBOX_TABLE=person_publish_outbox
)
live_start personhog-replica "$live_replica_port" - "${live_run[@]}" PRIMARY_DATABASE_URL="$live_persons"     GRPC_ADDRESS="127.0.0.1:$live_replica_port" METRICS_PORT="$(live_free_port)" "$live_bin/personhog-replica"
live_start personhog-leader "$ph_leader_port" - "${live_run[@]}"     GRPC_ADDRESS="127.0.0.1:$ph_leader_port" CACHE_MEMORY_CAPACITY=100000     ETCD_ENDPOINTS="$etcd_endpoints" ETCD_PREFIX="$etcd_prefix" POD_NAME="personhog-leader-${live_worker}"     KAFKA_HOSTS="$KAFKA_HOSTS" FALLBACK_DATABASE_URL="$live_persons" WRITER_CONSUMER_GROUP="${prefix}personhog-writer"     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-leader"
live_start personhog-identity "$ph_identity_port" - "${live_run[@]}" "${ph_tables[@]}"     GRPC_ADDRESS="127.0.0.1:$ph_identity_port" PRIMARY_DATABASE_URL="$live_persons"     ROUTER_URL="http://127.0.0.1:$live_router_port"     ETCD_ENDPOINTS="$etcd_endpoints" ETCD_PREFIX="$etcd_prefix" LIFECYCLE_OUTBOX_ENABLED=true     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-identity"
live_start personhog-router "$live_router_port" - "${live_run[@]}"     GRPC_ADDRESS="127.0.0.1:$live_router_port" REPLICA_URL="http://127.0.0.1:$live_replica_port"     ROUTER_MODE=leader IDENTITY_ENABLED=true IDENTITY_URL="http://127.0.0.1:$ph_identity_port"     ETCD_ENDPOINTS="$etcd_endpoints" ETCD_PREFIX="$etcd_prefix" BACKEND_TIMEOUT_MS=5000     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-router"
live_start_async personhog-writer "${live_run[@]}"     DATABASE_URL="$live_persons" KAFKA_HOSTS="$KAFKA_HOSTS"     ETCD_ENDPOINTS="$etcd_endpoints" ETCD_PREFIX="$etcd_prefix"     KAFKA_CONSUMER_GROUP="${prefix}personhog-writer" PG_TARGET_TABLE=posthog_person     FLUSH_INTERVAL_MS=500 FLUSH_BUFFER_SIZE=1000 BUFFER_CAPACITY=50000     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-writer"
live_start_async personhog-publisher "${live_run[@]}" "${ph_tables[@]}"     PRIMARY_DATABASE_URL="$live_persons" KAFKA_HOSTS="$KAFKA_HOSTS"     PERSON_DISTINCT_ID_TOPIC="${prefix}clickhouse_person_distinct_id"     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-publisher"
live_start_async personhog-changelog-relay "${live_run[@]}"     KAFKA_HOSTS="$KAFKA_HOSTS" OUTPUT_KAFKA_HOSTS="$KAFKA_HOSTS"     KAFKA_CONSUMER_GROUP="${prefix}personhog-changelog-relay"     OUTPUT_TOPIC="${prefix}clickhouse_person" DLQ_TOPIC="${prefix}personhog_changelog_relay_dlq"     ETCD_ENDPOINTS="$etcd_endpoints" ETCD_PREFIX="$etcd_prefix"     METRICS_PORT="$(live_free_port)" "$live_bin/personhog-changelog-relay"

# Cap Playwright workers to PW=2 when effective CPUs <= 4 (bounded by
# min(ENACT_WORKER_CPUS, live_cpus); G1 proof 229/230: PW=2 passes 37/37 under 4c/10GiB,
# whereas PW=3 fails notebooks.spec.ts 0/3), and log reserved_cpus, live_cpus,
# effective_cpus, and chosen PW_WORKERS / GRANIAN_WORKERS.
eval "$(python3 "$root/.enact/e2e/live_posthog.py" e2e-workers --shell)"

# Pass DISABLE_MMDB=1 ONLY to setup_dev on every shard so Team post_save skips the
# unreachable /api/hog_function_templates retry loop (matching upstream ci-e2e-playwright.yml,
# which runs setup_dev before starting the plugins container), while keeping MMDB enabled
# for all runtime services (granian, celery, temporal, ingestion).
# Point 2 (Granian-only overlap): run setup_dev alongside Granian process boot ONLY after
# collectstatic completes. HTTP probes, capture, ingestion, Celery, and Temporal all stay
# gated behind setup_dev exit 0; a failed seed immediately kills and reaps Granian and
# fails the job (board 218-codex-setup-dev-barrier / 218-opus-granian-only).
setup_dev_t0=$SECONDS
live_start_async setup_dev "${live_run[@]}" DISABLE_MMDB=1 uv run --no-sync python .enact/e2e/profile_setup_dev.py
setup_dev_pid="$LIVE_LAST_PID"

# Join collectstatic before spawning Granian so WhiteNoise sees the complete staticfiles/
# directory during ASGI init. If collectstatic fails, exiting lets the EXIT trap drain
# setup_dev's dedicated process group while preserving collectstatic's exit code and log.
cs_wait_t0=$SECONDS
collectstatic_rc=0
wait "$collectstatic_pid" || collectstatic_rc=$?
live_forget_pid "$collectstatic_pid"
cs_done_ts="-"
cs_total_s="$(( SECONDS - cs_launch_t0 ))"
if [ -s "$cs_done_file" ]; then
    read -r cs_done_ts cs_total_s < "$cs_done_file" || true
fi
e2e_phase_log "phase=collectstatic_done collectstatic_done_at=$cs_done_ts collectstatic_total=${cs_total_s}s collectstatic_wait=$(( SECONDS - cs_wait_t0 ))s"
if [ "$collectstatic_rc" -ne 0 ]; then
    echo "run_e2e_tests.sh: collectstatic failed ($collectstatic_rc)" >&2
    tail -n 60 "$live_logs/collectstatic.log" >&2 || true
    exit "$collectstatic_rc"
fi
# In clean-room sandboxes (`enact run --canary`), `manage.py` is a symlink into the real
# repo so `python manage.py collectstatic` populates `<real_repo>/staticfiles`, whereas
# `python -m granian` computes `BASE_DIR` from `$PWD`. Link `staticfiles` so WhiteNoise
# finds the collected assets in the sandbox without copying ~20k files.
if [ -L manage.py ] && [ ! -e staticfiles ]; then
    real_staticfiles="$(dirname "$(realpath manage.py)")/staticfiles"
    [ -d "$real_staticfiles" ] && ln -sfn "$real_staticfiles" staticfiles
fi

# Direct `/static` serving via Granian, default-on for unrecorded jobs only (Board 357).
# Set ENACT_E2E_STATIC_MOUNT=0 to disable and revert to WhiteNoise.
# Recorded runs must keep WhiteNoise so Python footprint tracing records opened assets.
# Stages regular files under `$results/` (Granian 404s on collectstatic symlinks).
# Hardlinks file-by-file where possible and copies entries that fail EXDEV/EPERM/EACCES/EMLINK
# (e.g. `.venv` or restored outputs on another mount/owner under `fs.protected_hardlinks=1`).
# Logs staging errors explicitly; exits non-zero only if ENACT_E2E_REQUIRE_STATIC_MOUNT=1.
e2e_maybe_enable_static_mount() {
    local enabled="${ENACT_E2E_STATIC_MOUNT:-1}"
    if [ "$enabled" != "1" ] || [ -n "${live_recording:-}" ]; then
        return 0
    fi
    local src="staticfiles"
    local stage_tmp="$results/static-mount-tmp"
    local stage_dir="$results/static-mount"
    local err_file="$results/static-mount-err.log"
    rm -rf "$stage_tmp" "$stage_dir" "$err_file"
    mkdir -p "$results"
    local t0 t1 ms stats=""
    t0=$(python3 -c 'import time; print(int(time.monotonic() * 1000))')
    if stats=$(python3 - "$src" "$stage_tmp" 2>"$err_file" <<'PY'
import errno, os, shutil, sys

src, dst_root = sys.argv[1], sys.argv[2]
if not os.path.isdir(src):
    raise FileNotFoundError(f"missing staticfiles directory: {src}")

FALLBACK_ERRNOS = {errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK}
linked = copied = copied_bytes = 0
seen_dirs: set[tuple[int, int]] = set()

def walk_stage(cur_src: str, cur_dst: str) -> None:
    global linked, copied, copied_bytes
    st_dir = os.stat(cur_src)
    key = (st_dir.st_dev, st_dir.st_ino)
    if key in seen_dirs:
        return
    seen_dirs.add(key)
    os.makedirs(cur_dst, exist_ok=True)
    with os.scandir(cur_src) as it:
        for entry in it:
            target_dst = os.path.join(cur_dst, entry.name)
            if entry.is_dir(follow_symlinks=True):
                walk_stage(entry.path, target_dst)
            else:
                rp = os.path.realpath(entry.path)
                if not os.path.isfile(rp):
                    raise FileNotFoundError(f"broken static symlink: {entry.path} -> {rp}")
                try:
                    os.link(rp, target_dst)
                    linked += 1
                except OSError as exc:
                    if exc.errno not in FALLBACK_ERRNOS:
                        raise
                    shutil.copy2(rp, target_dst)
                    copied += 1
                    copied_bytes += os.path.getsize(target_dst)
    seen_dirs.discard(key)

walk_stage(src, dst_root)

for root_dir, dir_names, file_names in os.walk(dst_root, followlinks=False):
    for name in (*dir_names, *file_names):
        p = os.path.join(root_dir, name)
        if os.path.islink(p):
            raise RuntimeError(f"unexpected symlink in staged static mount: {p}")

print(f"linked={linked} copied={copied} copied_bytes={copied_bytes}")
PY
    ) && mv "$stage_tmp" "$stage_dir" 2>>"$err_file"; then
        rm -f "$err_file"
        t1=$(python3 -c 'import time; print(int(time.monotonic() * 1000))')
        ms=$(( t1 - t0 ))
        live_run+=(
            GRANIAN_STATIC_PATH_ROUTE=/static
            GRANIAN_STATIC_PATH_MOUNT="$stage_dir"
            GRANIAN_STATIC_PATH_EXPIRES=3600
        )
        echo "run_e2e_tests: static-mount staged (${ms}ms, ${stats}, $stage_dir)" >&2
    else
        local reason
        reason="$(head -n 5 "$err_file" 2>/dev/null | tr '\n' ' ' | sed 's/  */ /g; s/^ //; s/ $//')"
        [ -n "$reason" ] || reason="unknown staging error"
        rm -rf "$stage_tmp" "$stage_dir" "$err_file"
        if [ "${ENACT_E2E_REQUIRE_STATIC_MOUNT:-0}" = "1" ]; then
            echo "run_e2e_tests: static-mount staging failed (required): $reason" >&2
            exit 1
        fi
        echo "run_e2e_tests: static-mount staging failed: $reason; falling back to WhiteNoise" >&2
    fi
}
e2e_maybe_enable_static_mount

# Non-recording runs overlap Granian process boot with setup_dev (zero HTTP traffic until
# setup_dev exits 0). Recording runs keep serial e2e_app startup inside live_each_spec.
granian_early_pid=""
if [ -z "$live_recording" ]; then
    e2e_phase_log "phase=granian_early_launch granian_workers=${GRANIAN_WORKERS:-2}"
    live_start_web_async "${GRANIAN_WORKERS:-2}"
    granian_early_pid="$LIVE_LAST_PID"
fi

setup_dev_rc=0
wait "$setup_dev_pid" || setup_dev_rc=$?
live_forget_pid "$setup_dev_pid"
if [ "$setup_dev_rc" -ne 0 ]; then
    # Leave granian_early_pid registered so exit triggers the EXIT trap and drains its group.
    echo "run_e2e_tests.sh: setup_dev failed ($setup_dev_rc)" >&2
    grep -F '[setup_dev_profile]' "$live_logs/setup_dev.log" >&2 || true
    tail -n 60 "$live_logs/setup_dev.log" >&2 || true
    exit "$setup_dev_rc"
fi
grep -F '[setup_dev_profile]' "$live_logs/setup_dev.log" >&2 || true
e2e_phase_log "phase=setup_dev_done setup_dev=$(( SECONDS - setup_dev_t0 ))s"
e2e_node_setup_join
svc_t0=$SECONDS
e2e_phase_log "phase=services_launch"

# "Start PostHog web, Celery worker, Temporal worker & ingestion": capture, capture-ai, the
# ingestion and the proxy here, the app's Python processes by e2e_app below.
# compose's capture and capture-ai (docker-compose.base.yml): one binary, whose CAPTURE_MODE
# picks the routes it mounts (ai: /i/v0/ai/batch/ and the rest of the AI lane), its topics
# under the job's prefix. Its v1 sink mounts /i/v1/analytics/events (ai: /i/v1/ai/events),
# where Django's capture_internal posts (else a 404).
prefix="${live_worker}_"
e2e_capture_async() { # <name> <port> <mode> <main topic> <v1 historical topic> <v1 overflow topic>
    live_start_async "$1" "${live_run[@]}" \
        ADDRESS="127.0.0.1:$2" KAFKA_HOSTS="$KAFKA_HOSTS" \
        KAFKA_INGESTION_PRODUCER_METADATA_BROKER_LIST="$KAFKA_HOSTS" CAPTURE_MODE="$3" \
        KAFKA_TOPIC="${prefix}$4" KAFKA_ERROR_TRACKING_TOPIC="${prefix}ingestion-errortracking-main" \
        KAFKA_OVERFLOW_TOPIC="${prefix}events_plugin_ingestion_overflow" \
        KAFKA_HISTORICAL_TOPIC="${prefix}events_plugin_ingestion_historical" \
        KAFKA_DLQ_TOPIC="${prefix}events_plugin_ingestion_dlq" KAFKA_HEATMAPS_TOPIC="${prefix}heatmaps_ingestion" \
        KAFKA_CLIENT_INGESTION_WARNING_TOPIC="${prefix}ingestion-clientwarnings-main-1" \
        CAPTURE_ANALYTICS_AI_EVENTS_TOPIC="${prefix}events_plugin_ingestion_ai" \
        CAPTURE_OUTPUT_ANALYTICS_MAIN_TOPIC="${prefix}events_plugin_ingestion" \
        CAPTURE_OUTPUT_ANALYTICS_OVERFLOW_TOPIC="${prefix}events_plugin_ingestion_overflow" \
        CAPTURE_OUTPUT_ANALYTICS_HISTORICAL_TOPIC="${prefix}events_plugin_ingestion_historical" \
        CAPTURE_OUTPUT_HEATMAPS_TOPIC="${prefix}heatmaps_ingestion" \
        CAPTURE_OUTPUT_CLIENT_WARNINGS_TOPIC="${prefix}ingestion-clientwarnings-main-1" \
        CAPTURE_OUTPUT_ERROR_TRACKING_TOPIC="${prefix}ingestion-errortracking-main" \
        CAPTURE_OUTPUT_DLQ_TOPIC="${prefix}events_plugin_ingestion_dlq" \
        CAPTURE_OUTPUT_AI_MAIN_TOPIC="${prefix}events_plugin_ingestion_ai" \
        CAPTURE_OUTPUT_AI_OVERFLOW_TOPIC="${prefix}events_plugin_ingestion_ai_overflow" \
        CAPTURE_V1_SINKS=msk CAPTURE_V1_SINK_MSK_KAFKA_HOSTS="$KAFKA_HOSTS" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_MAIN="${prefix}$4" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_HISTORICAL="${prefix}$5" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_OVERFLOW="${prefix}$6" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_DLQ="${prefix}events_plugin_ingestion_dlq" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_EXCEPTION="${prefix}ingestion-errortracking-main" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_HEATMAP="${prefix}heatmaps_ingestion" \
        CAPTURE_V1_SINK_MSK_KAFKA_TOPIC_CLIENT_INGESTION_WARNING="${prefix}ingestion-clientwarnings-main-1" \
        RUST_LOG='info,rdkafka=warn' "$live_bin/capture"
}
# Start capture, capture-ai, ingestion-general, and proxy concurrently (none depend on each
# other at boot; proxy forwards lazily on incoming requests), then wait for readiness on each.
e2e_capture_async capture "$capture_port" events events_plugin_ingestion events_plugin_ingestion_historical \
    events_plugin_ingestion_overflow
capture_pid="$LIVE_LAST_PID"
e2e_capture_async capture-ai "$capture_ai_port" ai events_plugin_ingestion_ai events_plugin_ingestion_ai \
    events_plugin_ingestion_ai
capture_ai_pid="$LIVE_LAST_PID"
# compose's ingestion-general: the posthog-node image's `node nodejs/dist/index.js`, built as
# the image builds it (build_e2e.sh). Its consumers and each producer slot take their brokers
# from variables of their own, else compose's `kafka:9092`.
brokers=()
for client in CONSUMER PRODUCER CDP_PRODUCER INGESTION_UPSTREAM_PRODUCER INGESTION_DOWNSTREAM_PRODUCER WAREHOUSE_PRODUCER \
    WARPSTREAM_INGESTION_PRODUCER WARPSTREAM_CYCLOTRON_PRODUCER WARPSTREAM_LOGS_PRODUCER WARPSTREAM_METRICS_PRODUCER \
    MSK_CDP_INTAKE_PRODUCER; do
    brokers+=("KAFKA_${client}_METADATA_BROKER_LIST=$KAFKA_HOSTS" "KAFKA_${client}_SECURITY_PROTOCOL=plaintext")
done
redis_port="${ENVE_SERVICE_REDIS_PORT:-6379}"
ingestion_common_env=(
    "${live_run[@]}" "${brokers[@]}" NODE_ENV=production
    NODE_OPTIONS="--max-old-space-size=512 --require $root/.enact/vitest/node_egress_guard.cjs"
    PERSONS_DATABASE_URL="$live_persons" BEHAVIORAL_COHORTS_DATABASE_URL="$live_database"
    CLICKHOUSE_HOST=127.0.0.1 CLICKHOUSE_SECURE=false CLICKHOUSE_VERIFY=false
    COOKIELESS_REDIS_HOST=127.0.0.1 COOKIELESS_REDIS_PORT="$redis_port"
    CDP_REDIS_HOST=127.0.0.1 CDP_REDIS_PORT="$redis_port"
    CDP_VALKEY_HOST=127.0.0.1 CDP_VALKEY_PORT="$redis_port"
    INGESTION_REDIS_PORT="$redis_port" POSTHOG_REDIS_PORT="$redis_port"
    INGESTION_FEATURE_FLAG_CALLED_DEDUP_REDIS_PORT="$redis_port"
    SES_RATE_LIMITER_VALKEY_PORT="$redis_port" CDP_FREQUENCY_CAP_VALKEY_PORT="$redis_port"
    CDP_EMAIL_ATTACHMENTS_VALKEY_PORT="$redis_port" WORKFLOWS_SANDBOX_CAPS_VALKEY_PORT="$redis_port"
    PERSONHOG_ENABLED=true
    PERSONHOG_IDENTITY_ADDR="127.0.0.1:$live_router_port"
    ENCRYPTION_SALT_KEYS=00beef0000beef0000beef0000beef00 SITE_URL="$site"
)
live_start_async ingestion-analytics-processor \
    "${ingestion_common_env[@]}" PLUGIN_SERVER_MODE=ingestion-api INGESTION_PIPELINE=analytics \
    HTTP_SERVER_PORT="$ingestion_port" INGESTION_API_GRPC_PORT="$ingestion_grpc_port" \
    node nodejs/dist/index.js
ingestion_pid="$LIVE_LAST_PID"
live_start_async ingestion-analytics-consumer \
    env BIND_HOST=127.0.0.1 BIND_PORT="$ingestion_consumer_port" \
    KAFKA_HOSTS="$KAFKA_HOSTS" KAFKA_CONSUMER_AUTO_OFFSET_RESET=earliest \
    CONSUMER_PARTITION_BUDGET_EVENTS=10000 CONSUMER_PARTITION_BUDGET_BYTES=33554432 \
    CONSUMER_IN_FLIGHT_EVENTS=100000 CONSUMER_IN_FLIGHT_BYTES=67108864 \
    INGESTION_CONSUMER_CONSUME_TOPIC="${prefix}events_plugin_ingestion" \
    INGESTION_CONSUMER_GROUP_ID="${prefix}clickhouse-ingestion" \
    WORKER_ADDRESSES="http://127.0.0.1:$ingestion_port" \
    INGESTION_WORKER_GRPC_PORT="$ingestion_grpc_port" \
    "$live_bin/ingestion-consumer"
ingestion_consumer_pid="$LIVE_LAST_PID"
live_start_async ingestion-ai \
    "${ingestion_common_env[@]}" PLUGIN_SERVER_MODE=ingestion-v2 INGESTION_PIPELINE=ai \
    HTTP_SERVER_PORT="$ingestion_ai_port" \
    INGESTION_CONSUMER_CONSUME_TOPIC="${prefix}events_plugin_ingestion_ai" \
    INGESTION_CONSUMER_GROUP_ID="${prefix}clickhouse-ingestion-ai" \
    AI_BLOB_S3_BUCKET=ai-blobs AI_BLOB_S3_PREFIX=aio/ AI_BLOB_S3_ENDPOINT="http://127.0.0.1:$ENVE_SERVICE_SEAWEEDFS_PORT" \
    AI_BLOB_S3_REGION=us-east-1 AI_BLOB_S3_ACCESS_KEY_ID=object_storage_root_user \
    AI_BLOB_S3_SECRET_ACCESS_KEY=object_storage_root_password AI_BLOB_OFFLOAD_TEAMS='*' \
    node nodejs/dist/index.js
ingestion_ai_pid="$LIVE_LAST_PID"
need_cdp_api=0
if [ ${#specs[@]} -eq 0 ]; then
    need_cdp_api=1
else
    for spec in "${specs[@]}"; do
        case "$spec" in
            products/messaging/*|*/products/messaging/*) need_cdp_api=1; break ;;
        esac
    done
fi
cdp_api_pid=""
if [ "$need_cdp_api" -eq 1 ]; then
    live_start_async cdp-api \
        "${ingestion_common_env[@]}" PLUGIN_SERVER_MODE=cdp-api \
        CYCLOTRON_NODE_DATABASE_URL="$DATABASE_URL" \
        ENCRYPTION_SALT_KEYS="${ENCRYPTION_SALT_KEYS:-00beef0000beef0000beef0000beef00}" \
        CDP_REDIS_HOST=127.0.0.1 CDP_REDIS_PORT="${ENVE_SERVICE_REDIS_PORT:-6379}" \
        CDP_VALKEY_HOST=127.0.0.1 CDP_VALKEY_PORT="${ENVE_SERVICE_REDIS_PORT:-6379}" \
        HTTP_SERVER_PORT="$cdp_api_port" \
        node nodejs/dist/index.js
    cdp_api_pid="$LIVE_LAST_PID"
fi
# compose's proxy (Caddy, upstream's localhost:8010) as far as the job reaches it: its capture-ai
# paths to capture-ai, its capture paths to capture, the rest to the web server.
live_start_async proxy env PORT="$proxy_port" AI="$capture_ai_port" EVENTS="$capture_port" \
    WEB="$live_web_port" node --input-type=module -e '
import http from "node:http"
const ai = /^\/i\/v0\/ai(\/|$)|^\/i\/v1\/ai\/events\/?$/
const events = /^\/e(\/|$)|^\/i\/v0\/|^\/i\/v1\/analytics\/events\/?$|^\/batch|^\/capture/
const port = (path) => (ai.test(path) ? process.env.AI : events.test(path) ? process.env.EVENTS : process.env.WEB)
http.createServer((req, res) => {
    const options = { host: "127.0.0.1", port: port(req.url.split("?")[0]), path: req.url, method: req.method, headers: req.headers }
    const upstream = http.request(options, (answer) => {
        res.writeHead(answer.statusCode, answer.headers)
        answer.pipe(res)
    })
    upstream.on("error", (error) => res.writeHead(502).end(String(error)))
    req.pipe(upstream)
}).listen(Number(process.env.PORT), "127.0.0.1")
'
proxy_pid="$LIVE_LAST_PID"

# Wait for capture/proxy/ingestion readiness AFTER granian HTTP readiness is confirmed so
# service startup overlaps with any remaining Django/granian boot.
e2e_services_waited=0
e2e_wait_services_ready() {
    [ "$e2e_services_waited" -eq 0 ] || return 0
    local wait_t0=$SECONDS
    live_wait_ready capture "$capture_pid" "$capture_port" "http://127.0.0.1:$capture_port/_liveness" 60
    live_wait_ready capture-ai "$capture_ai_pid" "$capture_ai_port" "http://127.0.0.1:$capture_ai_port/_liveness" 60
    live_wait_ready proxy "$proxy_pid" "$proxy_port" - 15
    live_wait_ready ingestion-analytics-processor "$ingestion_pid" "$ingestion_port" "http://127.0.0.1:$ingestion_port/_ready" 90
    live_wait_ready ingestion-analytics-consumer "$ingestion_consumer_pid" "$ingestion_consumer_port" "http://127.0.0.1:$ingestion_consumer_port/_liveness" 60
    live_wait_ready ingestion-ai "$ingestion_ai_pid" "$ingestion_ai_port" "http://127.0.0.1:$ingestion_ai_port/_ready" 90
    [ -z "$cdp_api_pid" ] || live_wait_ready cdp-api "$cdp_api_pid" "$cdp_api_port" "http://127.0.0.1:$cdp_api_port/_ready" 90
    e2e_services_waited=1
    e2e_phase_log "phase=services_ready services_wait=$(( SECONDS - wait_t0 ))s services_total=$(( SECONDS - svc_t0 ))s"
}
e2e_app() {
    local app_t0=$SECONDS worker_t0=$SECONDS granian_wait_t0
    e2e_phase_log "phase=e2e_app_start granian_workers=${GRANIAN_WORKERS:-2}"
    live_start_celery
    live_start temporal-worker 0 - "${live_run[@]}" uv run --no-sync python manage.py start_temporal_worker \
        --task-queue analytics-platform-task-queue \
        --metrics-port "$temporal_metrics_port" --health-port "$temporal_health_port"
    e2e_phase_log "phase=celery_temporal_launched celery_temporal_launch=$(( SECONDS - worker_t0 ))s"
    granian_wait_t0=$SECONDS
    if [ -n "${granian_early_pid:-}" ]; then
        live_wait_ready server "$granian_early_pid" "$live_web_port" "http://127.0.0.1:$live_web_port" 90
        granian_early_pid=""
    else
        live_start_web "${GRANIAN_WORKERS:-2}"
    fi
    e2e_phase_log "phase=granian_ready granian_ready_wait=$(( SECONDS - granian_wait_t0 ))s app_boot=$(( SECONDS - app_t0 ))s"
    e2e_phase_log "phase=web_ready app_boot=$(( SECONDS - app_t0 ))s"
    e2e_wait_services_ready
}

# "Run Playwright tests".
# Preserve failed spec artifacts outside $results/run because live_each_spec invokes
# Playwright once per spec and Playwright cleans its outputDir at startup (board 060/092).
e2e_run_seq=0
e2e_preserve_failed_results() { # <seq> <src_dir> <failed_root>
    local seq="$1" src="$2" failed_root="$3"
    [ -d "$src" ] || return 0
    local dest="$failed_root/spec-$seq"
    mkdir -p "$dest"
    cp -R "$src/." "$dest/"
}

e2e_log_retried_tests() { # <pw_log_file>
    local log_file="$1"
    [ -f "$log_file" ] || return 0
    python3 - "$log_file" <<'PY' >&2
import re, sys
ansi = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
seen = []
with open(sys.argv[1], errors="replace") as fh:
    for raw in fh:
        line = ansi.sub("", raw).strip()
        m = re.search(r"\[chromium[^\]]*\]\s+›\s+(.+?)\s+\(retry #(\d+)\)", line)
        if m:
            entry = (m.group(1).strip(), m.group(2))
            if entry not in seen:
                seen.append(entry)
for name, attempt in seen:
    print(f"e2e_run: retried test: {name} (retry #{attempt})")
PY
}

e2e_run_batch() { # <workers> [spec...]
    local workers="$1"
    shift
    local reporters=("--reporter=list")
    local pw_retries="${PLAYWRIGHT_RETRIES:-3}"
    local rc=0
    local pw_log="$results/pw-batch-$((e2e_run_seq + 1)).log"
    e2e_run_seq=$((e2e_run_seq + 1))
    e2e_phase_log "phase=playwright_invoke seq=$e2e_run_seq workers=$workers retries=$pw_retries specs=$#"
    [ -z "${ENACT_SKIPS_FILE:-}" ] || reporters=("--reporter=list,$root/showcase/scripts/node_reads.mjs")
    # Invoke Playwright from $root (matching comp_e2e.cue `root: "."`) so list-reporter paths
    # print exact repo-relative keys (`products/...`, `playwright/e2e/...`) instead of
    # `../products/...`, enabling strict receipt binding and pr_pass_reuse across all shards.
    (cd "$root" && CI=1 BASE_URL="$site" E2E_PROXY_URL="$proxy" PLAYWRIGHT_RETRIES="$pw_retries" \
        HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 \
        http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 \
        NO_PROXY=127.0.0.1,localhost,::1 no_proxy=127.0.0.1,localhost,::1 \
        PLAYWRIGHT_RESULTS_DIR="$results/run" \
        NODE_PATH="$root/.enact/e2e-frontend-shims/node_modules:$root/playwright/node_modules${NODE_PATH:+:$NODE_PATH}" \
        NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--require $root/.enact/vitest/node_env_preload.cjs --require $root/.enact/vitest/node_egress_guard.cjs" \
        "$root/playwright/node_modules/.bin/playwright" test --config "$root/showcase/playwright.enact.config.ts" "$@" \
        ${reporters[@]+"${reporters[@]}"} --workers="$workers" --update-snapshots 2>&1 | tee "$pw_log"; exit "${PIPESTATUS[0]}") || rc=$?
    e2e_log_retried_tests "$pw_log"
    if [ "$rc" -ne 0 ]; then
        e2e_preserve_failed_results "$e2e_run_seq" "$results/run/test-results" "$results/failed"
        echo "e2e_run: FAILED ($rc) specs: $* (preserved: $results/failed/spec-$e2e_run_seq)" >&2
    fi
    return "$rc"
}

e2e_run() { # [spec...]
    # On <= 4 effective CPUs (e.g. hosted ubuntu-24.04 4-vCPU VMs), notebooks.spec.ts loads
    # ~965 static JS/CSS chunks on "New notebook" click under a hard 10s editor-visible
    # assertion. Two concurrent Playwright workers push chunk-fetch + mount to ~9.7s+
    # (cliff edge), whereas --workers=1 isolates the burst and mounts in ~3.7s.
    if [ "${PW_EFFECTIVE_CPUS:-4}" -le 4 ] && [ "${PW_WORKERS:-2}" -gt 1 ] && [ "$#" -gt 0 ]; then
        local serial_specs=() parallel_specs=() spec rc=0
        for spec in "$@"; do
            case "$spec" in
                playwright/e2e/product-analytics/notebooks.spec.ts|*/playwright/e2e/product-analytics/notebooks.spec.ts)
                    serial_specs+=("$spec")
                    ;;
                *)
                    parallel_specs+=("$spec")
                    ;;
            esac
        done
        if [ "${#serial_specs[@]}" -gt 0 ]; then
            echo "e2e_run: isolating ${#serial_specs[@]} chunk-heavy spec(s) with --workers=1 (effective_cpus=${PW_EFFECTIVE_CPUS:-4}): ${serial_specs[*]}" >&2
            if [ "${#parallel_specs[@]}" -gt 0 ]; then
                e2e_run_batch "${PW_WORKERS:-2}" "${parallel_specs[@]}" || rc=$?
            fi
            e2e_run_batch 1 "${serial_specs[@]}" || rc=$?
            return "$rc"
        fi
    fi
    e2e_run_batch "${PW_WORKERS:-2}" "$@"
}
rm -rf "$results/run" "$results/failed" && mkdir -p "$results/run"
live_each_spec e2e_app e2e_run ${specs[@]+"${specs[@]}"}

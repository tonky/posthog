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
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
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
capture_port=$(live_free_port) capture_ai_port=$(live_free_port) proxy_port=$(live_free_port)
ingestion_port=$(live_free_port) temporal_metrics_port=$(live_free_port) temporal_health_port=$(live_free_port)
site="http://localhost:$live_web_port"
# ci-e2e-playwright.yml's own environment.
live_run+=(E2E_TESTING=1 OPT_OUT_CAPTURE=0 CLOUD_DEPLOYMENT=E2E SITE_URL="$site" SECURE_COOKIES=0
    EMAIL_HOST=email.test.posthog.net OBJECT_STORAGE_ENABLED=1)
# Django's capture_internal (a person property's edit and delete, ...) and capture_ai_internal
# post to upstream's localhost:8010, compose's proxy in front of capture and capture-ai; here
# the job's proxy (below).
proxy="http://127.0.0.1:$proxy_port"
live_run+=(CAPTURE_INTERNAL_URL="$proxy" CAPTURE_AI_INTERNAL_URL="$proxy")

# Snapshot live_run before live_record so collectstatic never runs under footprint recording
# (collectstatic copies the whole bundle: only what a spec's page fetches should count).
collectstatic_env=("${live_run[@]}")
live_record
if [ -n "$live_recording" ] && [ ${#specs[@]} -eq 0 ]; then
    mapfile -t specs < <(git ls-files ':(glob)playwright/e2e/**/*.spec.ts' ':(glob)products/*/frontend/e2e/**/*.spec.ts')
fi

# Overlap GeoIP download, Kafka topic creation, and Postgres migrations first (independent services)
# so $live_db is settled before Django's collectstatic boots (avoiding a DROP DATABASE ... WITH (FORCE)
# race on Django startup), then overlap collectstatic with ClickHouse migrations and Rust setup.
showcase/scripts/exclusive.sh geoip bin/download-mmdb &
mmdb_pid=$!
live_topics &
topics_pid=$!
live_migrate_pg
mmdb_rc=0; wait "$mmdb_pid" || mmdb_rc=$?
topics_rc=0; wait "$topics_pid" || topics_rc=$?
[ "$mmdb_rc" -eq 0 ] || { echo "run_e2e_tests.sh: download-mmdb failed ($mmdb_rc)" >&2; exit "$mmdb_rc"; }
[ "$topics_rc" -eq 0 ] || { echo "run_e2e_tests.sh: live_topics failed ($topics_rc)" >&2; exit "$topics_rc"; }

live_start_async collectstatic showcase/scripts/exclusive.sh collectstatic \
    "${collectstatic_env[@]}" STATIC_PRECOMPRESS=0 STATIC_COLLECTION=1 \
    uv run --no-sync python manage.py collectstatic --noinput --ignore '.enact-*'
collectstatic_pid="$LIVE_LAST_PID"
collectstatic_idx=$(( ${#live_pids[@]} - 1 ))

live_migrate_ch
# Django renders these for the pages a readiness check fetches (upstream's "Set up needed
# files"); a built frontend's stay.
mkdir -p frontend/dist
for page in index layout exporter; do [ -e "frontend/dist/$page.html" ] || touch "frontend/dist/$page.html"; done
live_build_rust capture personhog-replica personhog-router
live_start_personhog

collectstatic_rc=0
wait "$collectstatic_pid" || collectstatic_rc=$?
unset 'live_pids[collectstatic_idx]' 'live_pid_names[collectstatic_idx]'
live_pids=(${live_pids[@]+"${live_pids[@]}"})
live_pid_names=(${live_pid_names[@]+"${live_pid_names[@]}"})
if [ "$collectstatic_rc" -ne 0 ]; then
    echo "run_e2e_tests.sh: collectstatic failed ($collectstatic_rc)" >&2
    tail -n 60 "$live_logs/collectstatic.log" >&2 || true
    exit "$collectstatic_rc"
fi
live_py manage.py setup_dev >"$live_logs/setup_dev.log"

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
for client in CONSUMER PRODUCER INGESTION_UPSTREAM_PRODUCER INGESTION_DOWNSTREAM_PRODUCER WAREHOUSE_PRODUCER \
    WARPSTREAM_INGESTION_PRODUCER WARPSTREAM_CYCLOTRON_PRODUCER WARPSTREAM_LOGS_PRODUCER WARPSTREAM_METRICS_PRODUCER; do
    brokers+=("KAFKA_${client}_METADATA_BROKER_LIST=$KAFKA_HOSTS")
done
live_start_async ingestion-general \
    "${live_run[@]}" "${brokers[@]}" NODE_ENV=production PLUGIN_SERVER_MODE=ingestion-v2-combined HTTP_SERVER_PORT="$ingestion_port" \
    PERSONS_DATABASE_URL="$live_persons" BEHAVIORAL_COHORTS_DATABASE_URL="$live_database" \
    CLICKHOUSE_HOST=127.0.0.1 CLICKHOUSE_SECURE=false CLICKHOUSE_VERIFY=false \
    COOKIELESS_REDIS_HOST=127.0.0.1 CDP_REDIS_HOST=127.0.0.1 PERSONHOG_ENABLED=true \
    ENCRYPTION_SALT_KEYS=00beef0000beef0000beef0000beef00 SITE_URL="$site" \
    AI_BLOB_S3_BUCKET=ai-blobs AI_BLOB_S3_PREFIX=aio/ AI_BLOB_S3_ENDPOINT="http://127.0.0.1:$ENVE_SERVICE_SEAWEEDFS_PORT" \
    AI_BLOB_S3_REGION=us-east-1 AI_BLOB_S3_ACCESS_KEY_ID=object_storage_root_user \
    AI_BLOB_S3_SECRET_ACCESS_KEY=object_storage_root_password AI_BLOB_OFFLOAD_TEAMS='*' \
    node nodejs/dist/index.js
ingestion_pid="$LIVE_LAST_PID"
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
live_wait_ready capture "$capture_pid" "$capture_port" "http://127.0.0.1:$capture_port/_liveness" 60
live_wait_ready capture-ai "$capture_ai_pid" "$capture_ai_port" "http://127.0.0.1:$capture_ai_port/_liveness" 60
live_wait_ready proxy "$proxy_pid" "$proxy_port" - 15
live_wait_ready ingestion-general "$ingestion_pid" "$ingestion_port" "http://127.0.0.1:$ingestion_port/_ready" 90
# Cap Playwright workers to PW=2 when effective CPUs <= 4 (bounded by
# min(ENACT_WORKER_CPUS, live_cpus); G1 proof 229/230: PW=2 passes 37/37 under 4c/10GiB,
# whereas PW=3 fails notebooks.spec.ts 0/3), and log reserved_cpus, live_cpus,
# effective_cpus, and chosen PW_WORKERS / GRANIAN_WORKERS.
eval "$(python3 "$root/showcase/scripts/live_posthog.py" e2e-workers --shell)"
e2e_app() {
    live_start_celery
    live_start temporal-worker 0 - "${live_run[@]}" uv run --no-sync python manage.py start_temporal_worker \
        --task-queue analytics-platform-task-queue \
        --metrics-port "$temporal_metrics_port" --health-port "$temporal_health_port"
    live_start_web "${GRANIAN_WORKERS:-2}"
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

e2e_run_batch() { # <workers> [spec...]
    local workers="$1"
    shift
    local reporters=("--reporter=list")
    local rc=0
    e2e_run_seq=$((e2e_run_seq + 1))
    [ -z "${ENACT_SKIPS_FILE:-}" ] || reporters=("--reporter=list,$root/showcase/scripts/node_reads.mjs")
    (cd playwright && CI=1 BASE_URL="$site" E2E_PROXY_URL="$proxy" PLAYWRIGHT_RETRIES=1 \
        PLAYWRIGHT_RESULTS_DIR="$results/run" \
        NODE_PATH="$root/.enact/e2e-frontend-shims/node_modules${NODE_PATH:+:$NODE_PATH}" \
        NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--require $root/.enact/vitest/node_env_preload.cjs" \
        pnpm exec playwright test --config "$root/showcase/playwright.enact.config.ts" "$@" \
        ${reporters[@]+"${reporters[@]}"} --workers="$workers" --update-snapshots) || rc=$?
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

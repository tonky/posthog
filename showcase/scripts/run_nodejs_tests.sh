#!/usr/bin/env bash
# The plugin server's jest suite (nodejs/), as ci-nodejs.yml's tests job runs it: test databases
# (the Django schema, the rust services' sqlx databases, ClickHouse and its Kafka topics), the
# workspace build, then the parallel and the serial lane. Arguments (test paths,
# --findRelatedTests ...) go to the jest of each lane holding a file they match, whole (enact splits
# its targets between the shards); arguments that match none fail (a run told to run tests that runs none is no pass).
#
# CI runs each shard on its own runner, with its own services. A local `enact run` starts the
# shards side by side, and the suite names what it resets with no worker suffix: ClickHouse's
# posthog_test, its Kafka engine tables' consumer group group1, the <topic>_test topics, and
# test_cyclotron_node (on $PGPORT, patches/0001). So each shard runs in an enve service instance
# of its own, with its own Postgres, Redis, ClickHouse, Kafka, both object stores (objectstorage
# and the open seaweedfs), Valkey cluster, DynamoDB and maildev, and sets them up as CI's
# runner does. Only the
# Django database is the run's: a fresh clone of the migrated template on the run's Postgres,
# under its service slot's name.
#
# Two phases in one file: in the run's environment the Django clone, the install and build, and
# the lanes the arguments select; then `enve run --instance <the shard's> --with-services` runs
# this script again (NODEJS_SHARD_INSTANCE set) for the instance's setup and the jest lanes.
#
# `--rust-ingestion-e2e` (first, alone) runs ci-nodejs.yml's rust_ingestion_e2e job instead of
# the lanes, set up the same way: the debug build of ingestion-consumer, then
# `pnpm run test:rust-ingestion-e2e`, whose test spawns the consumer (`cargo run`) and the Node
# ingestion API workers on the instance's services. Its argument, if any, is that test's file.
# In a recording run on Linux that wants it, the e2e runs under `enact trace run`, and
# rust_footprint.py adds what the consumer was built from.
set -euo pipefail
caller="$PWD"
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# The suite: the jest lanes, or the e2e (the instance's phase has it from NODEJS_SUITE).
suite="${NODEJS_SUITE:-jest}"
rust_e2e_test=nodejs/tests/service-e2e/rust-ingestion-consumer.serial.test.ts
if [ "${1:-}" = "--rust-ingestion-e2e" ]; then
    suite=rust-ingestion-e2e
    shift
    # Its one test, passed either relative to the caller's directory (nodejs/) or repo root.
    for target in "$@"; do
        dir="$(cd "$caller" && cd "$(dirname "$target")" 2>/dev/null && pwd -P)" ||
            dir="$(cd "$(dirname "$target")" 2>/dev/null && pwd -P)" || dir=""
        [ "${dir#"$(pwd -P)"/}/$(basename "$target")" = "$rust_e2e_test" ] || {
            echo "✗ run_nodejs_tests.sh: --rust-ingestion-e2e runs $rust_e2e_test, not $target" >&2
            exit 64
        }
    done
    set --
fi

# Optional default target for whole-suite runs where `{targets_file}` expands to empty (`@`).
default_target=""
if [ "$suite" = jest ] && [ "${1:-}" = "--default-target" ]; then
    if [ "$#" -lt 2 ] || [ -z "$2" ]; then
        echo "✗ run_nodejs_tests.sh: --default-target requires a non-empty value" >&2
        exit 64
    fi
    default_target="$2"
    shift 2
fi

# Normalize selected paths before the service-instance re-exec. Only explicit test files
# are already assigned by enact; directories, patterns and selectors still need jest's
# original shard for discovery. Keep that index for this shard's services and database.
if [ "$suite" = jest ] && [ "$#" -eq 1 ] && [[ "$1" == @* ]]; then
    target_list="${1#@}"
    shift
    if [ -n "$target_list" ]; then
        if [[ "$target_list" != /* && ! -f "$target_list" && -f "$caller/$target_list" ]]; then
            target_list="$caller/$target_list"
        fi
        targets=()
        while IFS= read -r target || [ -n "$target" ]; do
            if [[ "$target" =~ [^[:space:]] ]]; then targets+=("$target"); fi
        done < "$target_list"
        if [ "${#targets[@]}" -eq 0 ]; then
            echo "✗ run_nodejs_tests.sh: empty target list ($target_list)" >&2
            exit 64
        fi
        caller="$PWD"
        set -- "${targets[@]}"
    elif [ -n "$default_target" ]; then
        read -r -a targets <<< "$default_target"
        caller="$PWD"
        set -- ${targets[@]+"${targets[@]}"}
    else
        echo "✗ run_nodejs_tests.sh: empty target list (@) with no --default-target" >&2
        exit 64
    fi
elif [ "$suite" = jest ] && [ "$#" -eq 0 ] && [ -n "${ENACT_TARGETS_FILE:-}" ]; then
    targets=()
    while IFS= read -r target || [ -n "$target" ]; do
        if [[ "$target" =~ [^[:space:]] ]]; then targets+=("$target"); fi
    done < "$ENACT_TARGETS_FILE"
    if [ "${#targets[@]}" -eq 0 ]; then
        echo "✗ run_nodejs_tests.sh: empty target list ($ENACT_TARGETS_FILE)" >&2
        exit 64
    fi
    caller="$PWD"
    set -- "${targets[@]}"
elif [ "$suite" = jest ] && [ "$#" -eq 0 ] && [ -n "$default_target" ]; then
    read -r -a targets <<< "$default_target"
    caller="$PWD"
    set -- ${targets[@]+"${targets[@]}"}
fi
given=()
for target in "$@"; do
    if [[ "$target" != -* ]] && dir="$(cd "$caller" && [ -e "$target" ] && cd "$(dirname "$target")" 2>/dev/null && pwd -P)"; then
        given+=("$dir/$(basename "$target")")
    else
        given+=("$target")
    fi
done
set -- ${given[@]+"${given[@]}"}
shard_index="${ENACT_SHARD_INDEX:-${SHARD_INDEX:-1}}"
[[ "$shard_index" =~ ^[0-9]{1,4}$ ]] || { echo "Invalid shard index: $shard_index" >&2; exit 64; }
explicit_files=false
if [ "$#" -gt 0 ]; then
    explicit_files=true
    for target in "$@"; do
        if [[ "$target" != *.test.ts ]] || [ ! -f "$target" ]; then explicit_files=false; fi
    done
fi
if [ "$explicit_files" = true ]; then
    export SHARD_INDEX=1 SHARD_COUNT=1
else
    export SHARD_INDEX="$shard_index" SHARD_COUNT="${ENACT_SHARD_TOTAL:-${SHARD_COUNT:-1}}"
fi

set_now_ms() {
    local _var="$1"
    if [ -n "${EPOCHREALTIME:-}" ]; then
        local _s _u
        IFS='.,' read -r _s _u <<< "$EPOCHREALTIME"
        _u="${_u}000"
        printf -v "$_var" '%s%s' "$_s" "${_u:0:3}"
    else
        printf -v "$_var" '%s' "$(node -e 'console.log(Date.now())')"
    fi
}

# Load Jest lane flags directly from nodejs/package.json once per shard so direct
# `./node_modules/.bin/jest` invocations stay in lockstep with upstream scripts and fall back
# cleanly to `pnpm run test:<lane>` if upstream changes the script shape.
JEST_PARALLEL_ARGS=()
JEST_SERIAL_ARGS=()
JEST_DIRECT_READY=false
JEST_EXPECTED_IGNORE_PATTERN='postgres-parity|service-e2e|<rootDir>/(src|tests)(/.*)?/dev/'

load_jest_lane_args() {
    local nodejs_dir="$1"
    JEST_PARALLEL_ARGS=()
    JEST_SERIAL_ARGS=()
    JEST_DIRECT_READY=false
    if [ ! -x "$nodejs_dir/node_modules/.bin/jest" ] || [ ! -f "$nodejs_dir/package.json" ] || ! command -v node >/dev/null 2>&1; then
        return 0
    fi
    local parsed
    if ! parsed="$(node - "$nodejs_dir/package.json" <<'NODE'
const fs = require('node:fs');
const pkg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const scripts = pkg && pkg.scripts ? pkg.scripts : {};

function tokenizeArgs(input) {
  const args = [];
  let cur = '';
  let quote = null;
  let inTok = false;
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (quote === "'") {
      if (ch === "'") {
        quote = null;
      } else {
        cur += ch;
      }
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
      } else if (ch === '\\' && i + 1 < input.length && ['"', '\\', '$', '`'].includes(input[i + 1])) {
        cur += input[++i];
      } else {
        cur += ch;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      inTok = true;
      continue;
    }
    if (/\s/.test(ch)) {
      if (inTok) {
        args.push(cur);
        cur = '';
        inTok = false;
      }
      continue;
    }
    if (';&|`<>()'.includes(ch) || (ch === '$' && input[i + 1] === '(')) {
      process.exit(2);
    }
    cur += ch;
    inTok = true;
  }
  if (quote !== null) process.exit(2);
  if (inTok) args.push(cur);
  return args;
}

function parseLane(lane) {
  const raw = scripts[`test:${lane}`];
  if (typeof raw !== 'string') process.exit(3);
  const prefix =
    `SHARD_IDX=\${SHARD_INDEX:-1}; SHARD_TOTAL=\${SHARD_COUNT:-1}; ` +
    `echo ${lane} $SHARD_IDX/$SHARD_TOTAL; ` +
    `JEST_JUNIT_OUTPUT_NAME=\${JEST_JUNIT_OUTPUT_NAME%.xml}-${lane}.xml jest `;
  if (!raw.startsWith(prefix)) process.exit(4);
  const rest = raw.slice(prefix.length);
  const tokens = tokenizeArgs(rest);
  if (!tokens.includes('--forceExit')) process.exit(5);
  return tokens.map((tok) =>
    tok === '--shard=$SHARD_IDX/$SHARD_TOTAL' ? '--shard=__ENACT_SHARD__' : tok
  );
}

const out = {
  parallel: parseLane('parallel'),
  serial: parseLane('serial'),
};
for (const lane of ['parallel', 'serial']) {
  for (const tok of out[lane]) {
    if (tok.includes('\n') || tok.includes('\0')) process.exit(6);
    process.stdout.write(`${lane}\t${tok}\n`);
  }
}
NODE
)"; then
        return 0
    fi
    local line lane tok
    while IFS= read -r line; do
        lane="${line%%$'\t'*}"
        tok="${line#*$'\t'}"
        if [ "$lane" = parallel ]; then
            JEST_PARALLEL_ARGS+=("$tok")
        elif [ "$lane" = serial ]; then
            JEST_SERIAL_ARGS+=("$tok")
        fi
    done <<< "$parsed"
    if [ "${#JEST_PARALLEL_ARGS[@]}" -gt 0 ] && [ "${#JEST_SERIAL_ARGS[@]}" -gt 0 ]; then
        JEST_DIRECT_READY=true
    fi
}

# Build expanded Jest args for a lane into JEST_LANE_CMD (substituting current SHARD_INDEX/SHARD_COUNT).
# When drop_pass_with_no_tests=true (explicit 1/1 test runs), strip --passWithNoTests so a lane
# given explicit files fails closed if Jest matches zero tests.
build_jest_lane_cmd() {
    local lane="$1"
    local drop_pass_with_no_tests="${2:-false}"
    local shard_spec="${SHARD_INDEX:-1}/${SHARD_COUNT:-1}"
    JEST_LANE_CMD=()
    local -a src=()
    if [ "$lane" = parallel ]; then
        src=("${JEST_PARALLEL_ARGS[@]}")
    else
        src=("${JEST_SERIAL_ARGS[@]}")
    fi
    local tok
    for tok in "${src[@]}"; do
        if [ "$tok" = "--shard=__ENACT_SHARD__" ]; then
            JEST_LANE_CMD+=("--shard=${shard_spec}")
        elif [ "$drop_pass_with_no_tests" = true ] && [ "$tok" = "--passWithNoTests" ]; then
            continue
        else
            JEST_LANE_CMD+=("$tok")
        fi
    done
}

run_jest_lane() {
    local lane="$1"
    shift
    local silent=false
    if [ "${1:-}" = "--silent" ]; then
        silent=true
        shift
    fi
    if [ "$JEST_DIRECT_READY" = true ]; then
        local shard_idx="${SHARD_INDEX:-1}"
        local shard_total="${SHARD_COUNT:-1}"
        local junit_name="${JEST_JUNIT_OUTPUT_NAME:-}"
        junit_name="${junit_name%.xml}-${lane}.xml"
        local drop_no_tests=false
        if [ "$silent" = false ] && [ "${explicit_files:-false}" = true ]; then
            drop_no_tests=true
        fi
        build_jest_lane_cmd "$lane" "$drop_no_tests"
        [ "$silent" = true ] || echo "$lane ${shard_idx}/${shard_total}"
        JEST_JUNIT_OUTPUT_NAME="$junit_name" \
            ./node_modules/.bin/jest "${JEST_LANE_CMD[@]}" "$@"
    elif [ "$silent" = true ]; then
        pnpm --silent run "test:$lane" "$@"
    else
        pnpm run "test:$lane" "$@"
    fi
}

# Classify explicit 1/1 .test.ts paths into parallel/serial lanes without spawning two
# `jest --listTests` processes. Mirrors jest.config.js, jest.serial.config.js,
# jest.config.shared.js (modulePathIgnorePatterns) and package.json (--testPathIgnorePatterns).
# Returns 0 and sets `lanes` when classification is authoritative; returns 1 to fall back to
# `jest --listTests` if package.json or jest config drifted.
classify_explicit_lanes() {
    local nodejs_root="$1"
    shift
    lanes=""
    [ "$JEST_DIRECT_READY" = true ] || return 1
    [ -f "$nodejs_root/jest.config.js" ] && [ -f "$nodejs_root/jest.serial.config.js" ] || return 1
    grep -qF "!(*.serial).test.ts" "$nodejs_root/jest.config.js" || return 1
    grep -qF "*.serial.test.ts" "$nodejs_root/jest.serial.config.js" || return 1
    local expected_flag="--testPathIgnorePatterns=${JEST_EXPECTED_IGNORE_PATTERN}"
    local ok_p=false ok_s=false tok
    for tok in "${JEST_PARALLEL_ARGS[@]}"; do
        [ "$tok" = "$expected_flag" ] && ok_p=true
    done
    for tok in "${JEST_SERIAL_ARGS[@]}"; do
        [ "$tok" = "$expected_flag" ] && ok_s=true
    done
    [ "$ok_p" = true ] && [ "$ok_s" = true ] || return 1

    local target rel
    for target in "$@"; do
        [ -f "$target" ] || continue
        case "$target" in
            "$nodejs_root/src/"*.test.ts | "$nodejs_root/tests/"*.test.ts) ;;
            *) continue ;;
        esac
        rel="${target#"$nodejs_root/"}"
        case "$target" in
            */node_modules/* | "$nodejs_root/.tmp/"* | "$nodejs_root/src/ingestion/pipelines/sessionreplay/ml-mirror-image-scrub-sidecar/"*)
                continue
                ;;
        esac
        case "$rel" in
            *postgres-parity* | *service-e2e* | src/dev/* | src/*/dev/* | tests/dev/* | tests/*/dev/*)
                continue
                ;;
        esac
        if [[ "$target" == *.serial.test.ts ]]; then
            [[ " $lanes " == *" serial "* ]] || lanes="$lanes serial"
        else
            [[ " $lanes " == *" parallel "* ]] || lanes="$lanes parallel"
        fi
    done
    return 0
}

# Warm Jest's haste-map cache untraced once per active lane before entering the
# `enact trace run` loop. `jest.serial.config.js` declares a custom testSequencer
# (`jest.serial.sequencer.js`), so enact's preload intentionally does not mute
# `_buildHasteMap` content reads; without an untraced warm on a cold Jest cache,
# the first traced serial-lane test crawls all ~2,200 files across `nodejs/`
# (including `service-e2e/**`). Called only in recording mode, never on plain shards.
warm_jest_haste_indexes() {
    [ "${ENACT_JEST_INDEX_WARMED:-0}" != "1" ] || return 0
    local warm_parallel_target="" warm_serial_target="" target test warm_lane warm_target
    for target in "$@"; do
        test=$(realpath -ms --relative-to=.. "$target")
        if [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ] && ! rg -qxF -- "$test" "$ENACT_FOOTPRINT_TARGETS"; then
            continue
        fi
        if [[ "$target" == *.serial.test.ts ]]; then
            [ -n "$warm_serial_target" ] || warm_serial_target="$target"
        else
            [ -n "$warm_parallel_target" ] || warm_parallel_target="$target"
        fi
        [ -n "$warm_parallel_target" ] && [ -n "$warm_serial_target" ] && break
    done
    for warm_lane in parallel serial; do
        warm_target=""
        if [ "$warm_lane" = parallel ]; then
            warm_target="$warm_parallel_target"
        else
            warm_target="$warm_serial_target"
        fi
        [ -n "$warm_target" ] || continue
        run_jest_lane "$warm_lane" --silent --ci --listTests "$warm_target" || {
            echo "✗ run_nodejs_tests.sh: jest couldn't warm $warm_lane haste-map index for: $warm_target" >&2
            exit 1
        }
    done
    ENACT_JEST_INDEX_WARMED=1
}

# The broker list settings the plugin server reads from env: every *_METADATA_BROKER_LIST name
# its sources hold, and KAFKA_<target>_METADATA_BROKER_LIST for each getKafkaConfigFromEnv
# target (common/kafka/config.ts's KafkaConfigTarget).
kafka_broker_settings() {
    {
        grep -rhoE --include='*.ts' --exclude='*.test.ts' '\b[A-Z][A-Z0-9_]*_METADATA_BROKER_LIST\b' nodejs/src
        sed -n '/^export type KafkaConfigTarget/,/^$/p' nodejs/src/common/kafka/config.ts 2>/dev/null |
            sed -nE "s/^ *\| *'([A-Z0-9_]+)'.*/KAFKA_\1_METADATA_BROKER_LIST/p"
    } | sort -u
}

if [ -n "${NODEJS_SHARD_INSTANCE:-}" ]; then
    # In the shard's instance. jest writes to the shard's own stdout and stderr (fds 3 and 4);
    # enve's output, the services' logs, goes to the instance's log.
    if [ "${NODEJS_NESTED_FDS:-}" = 1 ]; then
        unset NODEJS_NESTED_FDS
        if { true >&3 && true >&4; } 2>/dev/null; then exec 1>&3 2>&4 3>&- 4>&-; fi
    fi
    [ "${ENVE_INSTANCE:-}" = "$NODEJS_SHARD_INSTANCE" ] || {
        echo "✗ run_nodejs_tests.sh: in instance '${ENVE_INSTANCE:-}', not the shard's $NODEJS_SHARD_INSTANCE" >&2
        exit 70
    }
    # The databases ci-nodejs.yml points the suite at, by its names, on the instance's
    # Postgres; the Django one is the run's clone.
    pg_url="postgres://${PGUSER}:${PGPASSWORD:-posthog}@${PGHOST}:${PGPORT}"
    export DATABASE_URL="${NODEJS_DJANGO_DATABASE_URL:?the Django clone}"
    export PERSONS_DATABASE_URL="$pg_url/test_persons"
    export PERSONS_READONLY_DATABASE_URL="$PERSONS_DATABASE_URL"
    export BEHAVIORAL_COHORTS_DATABASE_URL="$pg_url/test_behavioral_cohorts"
    export CYCLOTRON_NODE_DATABASE_URL="$pg_url/test_cyclotron_node"
    # The Redis clients reach the instance's REDIS_URL and REDIS_PORT through their defaults
    # (patches/0004): tests build them from getDefault*Config(), not the env.
    export CLICKHOUSE_DATABASE=posthog_test
    # The CDP's Valkey cluster (CI's valkey-cluster on :6390), the instance's. Without one its
    # shadow client's reconnects end in killGracefully(): a SIGTERM to the jest process.
    if [ -n "${ENVE_SERVICE_VALKEY_CLUSTER_PORT:-}" ]; then
        export CDP_VALKEY_HOST=127.0.0.1 CDP_VALKEY_PORT="${ENVE_SERVICE_VALKEY_CLUSTER_PORT:-}"
        export CDP_FREQUENCY_CAP_VALKEY_HOST=127.0.0.1 CDP_FREQUENCY_CAP_VALKEY_PORT="$CDP_VALKEY_PORT"
        export CDP_EMAIL_ATTACHMENTS_VALKEY_HOST=127.0.0.1 CDP_EMAIL_ATTACHMENTS_VALKEY_PORT="$CDP_VALKEY_PORT"
        export SES_RATE_LIMITER_VALKEY_HOST=127.0.0.1 SES_RATE_LIMITER_VALKEY_PORT="$CDP_VALKEY_PORT"
    fi
    # Session replay's (and the AI blob store's) S3, CI's seaweedfs on :8333: the instance's.
    if [ -n "${ENVE_SERVICE_SEAWEEDFS_OPEN_PORT:-}" ]; then
        export SESSION_RECORDING_V2_S3_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_OPEN_PORT:-}"
    fi
    if [ -n "${ENVE_SERVICE_SEAWEEDFS_PORT:-}" ]; then
        export CDP_EMAIL_ATTACHMENTS_S3_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_SEAWEEDFS_PORT:-}"
        export CDP_EMAIL_ATTACHMENTS_S3_PUBLIC_ENDPOINT="$CDP_EMAIL_ATTACHMENTS_S3_ENDPOINT"
    fi
    # CI's dynamodb on :18010 (the recording API's and the crawl history's integration tests,
    # patches/0001) and maildev on :1025 (SMTP) and :1080 (its /email API; the CDP's email
    # tests, which read these names themselves): the instance's.
    if [ -n "${ENVE_SERVICE_DYNAMODB_PORT:-}" ]; then
        export DYNAMODB_ENDPOINT="http://127.0.0.1:${ENVE_SERVICE_DYNAMODB_PORT:-}"
    fi
    if [ -n "${ENVE_SERVICE_MAILDEV_PORT_SMTP:-}" ]; then
        export MAILDEV_PORT="${ENVE_SERVICE_MAILDEV_PORT_SMTP:-}"
        export MAILDEV_WEB_PORT="${ENVE_SERVICE_MAILDEV_PORT:-}"
    fi
    # CI's runner resolves `kafka` to its broker on 9092 (/etc/hosts), the default of every
    # Kafka client the suite configures no broker for: the producers' and consumers' broker
    # lists, read from env by name (KAFKA_<target>_METADATA_BROKER_LIST, the
    # *_METADATA_BROKER_LIST settings). Here every one of them is the instance's broker
    # (patches/0004 keeps them out of the env-parsing tests' snapshots).
    for setting in $(kafka_broker_settings); do export "$setting=$KAFKA_HOSTS"; done
    : "${CLICKHOUSE_TCP_PORT:?the instance ClickHouse native port}"

    # The rust services' databases, as `pnpm run setup:test:rust` makes them (but
    # flags_read_store, which the suite doesn't use).
    for kind in persons cyclotron-node behavioral-cohorts; do
        rust/bin/migrate-entry "$kind" --fresh
    done
    _ch_schema=""
    for _cand in .enact/state/pg-templates/v3/*/clickhouse-schema.sql; do
        if [ -f "$_cand" ]; then
            _ch_schema="$_cand"
            break
        fi
    done
    if [ -n "$_ch_schema" ]; then
        set_now_ms _t0
        clickhouse-client --port "$CLICKHOUSE_TCP_PORT" -q "DROP DATABASE IF EXISTS posthog_test SYNC"
        set_now_ms _t1
        ch_drop_ms=$((_t1 - _t0))
        sed "s|__ENACT_KAFKA_HOSTS__|${KAFKA_HOSTS}|g" "$_ch_schema" \
            | clickhouse-client --port "$CLICKHOUSE_TCP_PORT" --multiquery
        set_now_ms _t2
        ch_schema_ms=$((_t2 - _t1))
    else
        ch_drop_ms=0
        set_now_ms _t1
        TEST=1 uv run --no-sync python manage.py setup_test_environment --only-clickhouse
        set_now_ms _t2
        ch_schema_ms=$((_t2 - _t1))
    fi
    set_now_ms _t3
    node showcase/scripts/create_test_kafka_topics.mjs
    set_now_ms _t4
    kafka_topics_ms=$((_t4 - _t3))
    # The ingestion e2e suites probe ClickHouse's Kafka engine for 30s. New consumers were
    # measured starting at `earliest` (not `latest`) on linux2; keep the readiness wait in
    # place so every consumer holds its partitions before tests start (35-38s on reused
    # services, 6-8s on clean ones; on CI, kafka-init and the workspace build outlast that).
    tables="SELECT count() FROM system.tables WHERE database = 'posthog_test' AND engine = 'Kafka'"
    assigned="SELECT countIf(length(assignments.topic) > 0) FROM system.kafka_consumers WHERE database = 'posthog_test'"
    deadline=$((SECONDS + ${ENACT_KAFKA_ASSIGNMENT_TIMEOUT:-180}))
    until [ "$(clickhouse-client --port "$CLICKHOUSE_TCP_PORT" -q "$assigned")" -ge "$(clickhouse-client --port "$CLICKHOUSE_TCP_PORT" -q "$tables")" ]; do
        if [ "$SECONDS" -ge "$deadline" ]; then
            echo "ClickHouse's Kafka consumers have no partitions after ${ENACT_KAFKA_ASSIGNMENT_TIMEOUT:-180}s" >&2
            exit 1
        fi
        sleep 1
    done
    set_now_ms _t5
    ch_kafka_assign_ms=$((_t5 - _t4))
    echo "ch_drop_ms=$ch_drop_ms" >&2
    echo "ch_schema_ms=$ch_schema_ms" >&2
    echo "kafka_topics_ms=$kafka_topics_ms" >&2
    echo "ch_kafka_assign_ms=$ch_kafka_assign_ms" >&2

    cd nodejs
    repo_root="$(cd .. && pwd -P)"
    load_jest_lane_args "$PWD"
    if [ "$JEST_DIRECT_READY" = true ]; then
        export PATH="$PWD/node_modules/.bin:$repo_root/node_modules/.bin:$PATH"
    fi
    if [ "$suite" = rust-ingestion-e2e ]; then
        # ci-nodejs.yml's step env.
        export LOG_LEVEL="${LOG_LEVEL:-error}"
        if [ -z "${ENACT_FOOTPRINT_DIR:-}" ] || [ "$(uname -s)" != Linux ] ||
            { [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ] && ! rg -qxF "$rust_e2e_test" "$ENACT_FOOTPRINT_TARGETS"; }; then
            exec pnpm run test:rust-ingestion-e2e
        fi
        # Recording: the e2e traced, the consumer's `cargo run` and the workers included, then
        # what the consumer was built from (its build's artifacts, a no-op rebuild).
        traces="$(mktemp -d)"
        trap 'rm -rf "$traces"' EXIT
        echo "🎙️  tracing $rust_e2e_test for enact's reach map"
        status=0
        "${ENACT_EXE:-enact}" trace run --outcomes --shared-tmpdir --no-fingerprint \
            --reach-file "$traces/rust_e2e.json" -t "$rust_e2e_test" -- pnpm run test:rust-ingestion-e2e || status=1
        if (cd ../rust && cargo build -p ingestion-consumer --message-format json >"$traces/artifacts.jsonl" &&
            cargo metadata --format-version 1 >"$traces/metadata.json"); then
            python3 ../.enact/recorders/rust_footprint.py --repo "$(cd .. && pwd -P)" --artifacts "$traces/artifacts.jsonl" \
                --metadata "$traces/metadata.json" --recorder "rust_footprint.py/3" --out "$ENACT_FOOTPRINT_DIR" \
                --built-from rust/ingestion-consumer/src/main.rs "$traces/rust_e2e.json" || status=1
        else
            status=1
        fi
        exit "$status"
    fi
    # Resolve broad selections on their original jest shard before recording individual
    # files. Reset sharding only after discovery: otherwise a directory runs on every shard,
    # or the discovered files are sharded twice. Explicit file lists avoid this extra probe.
    if [ "$suite" = jest ] && [ "$explicit_files" = false ] &&
        [ -n "${ENACT_FOOTPRINT_DIR:-}" ] && [ "$(uname -s)" = Linux ]; then
        selected=()
        for lane in parallel serial; do
            listed=$(run_jest_lane "$lane" --silent --ci --listTests "$@") || {
                echo "✗ run_nodejs_tests.sh: jest couldn't list the $lane lane's tests for: $*" >&2
                exit 1
            }
            while IFS= read -r target; do
                [[ "$target" != *.test.ts ]] || selected+=("$target")
            done <<< "$listed"
        done
        if [ "${#selected[@]}" -eq 0 ]; then
            echo "✗ run_nodejs_tests.sh: no test of either lane matches this shard: $*" >&2
            exit 1
        fi
        set -- "${selected[@]}"
        export SHARD_INDEX=1 SHARD_COUNT=1
        ENACT_JEST_INDEX_WARMED=1
    fi
    # Collect a per-invocation clean-attempt report for every Jest execution in this shard, then
    # emit __ENACT_CLEAN_FIRST_ATTEMPT__ once at the shard boundary only if every expected
    # invocation wrote a valid single-attempt report with >0 passed tests and no all-skipped files.
    clean_attempt_reporter="$repo_root/showcase/scripts/jest_clean_attempt_reporter.cjs"
    attempt_report_dir="$(mktemp -d)"
    cleanup_dirs=("$attempt_report_dir")
    trap 'rm -rf "${cleanup_dirs[@]}"' EXIT
    expected_invocations=0
    attempt_reports=()
    base_reporters=(--reporters=default)
    if [ -n "${JEST_JUNIT_OUTPUT_DIR:-}" ]; then
        base_reporters+=(--reporters=jest-junit)
    fi
    if [ -f "$clean_attempt_reporter" ]; then
        base_reporters+=("--reporters=$clean_attempt_reporter")
    fi
    emit_clean_attempt_marker_if_verified() {
        if [ "$status" -ne 0 ] || [ "$expected_invocations" -le 0 ]; then
            return 0
        fi
        if [ ! -f "$clean_attempt_reporter" ] || ! command -v node >/dev/null 2>&1; then
            return 0
        fi
        node "$clean_attempt_reporter" --aggregate "$expected_invocations" "${attempt_reports[@]}" || true
    }

    # Record only the files enact requests (all selected files when no list is supplied).
    test_name_args=()
    if [ -n "${ENACT_JEST_TEST_NAME_PATTERN:-}" ]; then
        test_name_args=(--testNamePattern "$ENACT_JEST_TEST_NAME_PATTERN")
    fi
    # Each traced file gets its own jest and map; the remaining files run together below.
    # Service setup is shared by the whole shard rather than repeated per recorded file.
    if [ "$suite" = jest ] && [ "$#" -gt 0 ] && [ -n "${ENACT_FOOTPRINT_DIR:-}" ] &&
        [ "$(uname -s)" = Linux ]; then
        warm_jest_haste_indexes "$@" >/dev/null
        status=0 n=0 rest=()
        # jest's reporter saying, in enact's attribution record ($ENACT_SKIPS_FILE: `enact handbook
        # scoping`, "Recorder contract"), whether the run skipped tests of its file (a
        # `test.skip`/`test.todo`/`describe.skip`; the trace sees only what decided the skip):
        # the footprint lands marked as skipped here. Written here, not shipped beside this
        # script: a new file in showcase/ ages the footprints of the tests listing it.
        reporter="$(mktemp -d)/jest_attribution.cjs"
        cleanup_dirs+=("$(dirname "$reporter")")
        cat >"$reporter" <<'JEST_REPORTER'
const fs = require('node:fs');
// A test result's statuses that ran nothing: skipped, todo, or left out (`.only` elsewhere).
const SKIPPED = new Set(['pending', 'todo', 'skipped', 'disabled']);
function compileTestNamePattern(globalConfig) {
  const raw =
    globalConfig && typeof globalConfig.testNamePattern === 'string'
      ? globalConfig.testNamePattern
      : '';
  if (!raw) return null;
  try {
    return new RegExp(raw, 'i');
  } catch {
    return null;
  }
}
function isFilteredOutPending(test, pattern) {
  if (!pattern || !test || test.status !== 'pending') return false;
  if (typeof test.fullName !== 'string' || test.fullName.length === 0) return false;
  return !pattern.test(test.fullName);
}
module.exports = class EnactAttribution {
  constructor(globalConfig) {
    this.testNamePattern = compileTestNamePattern(globalConfig);
    this.zeroMatchFiles = [];
  }
  onTestResult(_test, result) {
    const out = process.env.ENACT_SKIPS_FILE;
    if (!out) return;
    const tests = Array.isArray(result.testResults) ? result.testResults : [];
    const statuses = tests.map((test) => test.status);
    const failed = result.testExecError != null || result.numFailingTests > 0 || statuses.includes('failed');
    const emptyResults = tests.length === 0;
    const inScopeTests = this.testNamePattern
      ? tests.filter((test) => !isFilteredOutPending(test, this.testNamePattern))
      : tests;
    const inScopeStatuses = inScopeTests.map((test) => test.status);
    const hasInScopeSkipped = inScopeStatuses.some((status) => SKIPPED.has(status));
    const hasInScopePassed = inScopeStatuses.some((status) => status === 'passed');
    const allFilteredOut =
      this.testNamePattern !== null && !emptyResults && inScopeTests.length === 0;
    if (!failed && this.testNamePattern !== null && (allFilteredOut || (emptyResults && result.skipped !== true))) {
      this.zeroMatchFiles.push(result.testFilePath);
    }
    const someSkipped =
      result.skipped === true || emptyResults || hasInScopeSkipped || allFilteredOut;
    const allSkipped =
      result.skipped === true ||
      emptyResults ||
      allFilteredOut ||
      (inScopeStatuses.length > 0 && inScopeStatuses.every((status) => SKIPPED.has(status))) ||
      (this.testNamePattern !== null && !hasInScopePassed && !emptyResults && !statuses.includes('failed'));
    const outcome = failed ? 'failed' : allSkipped ? 'skipped' : 'passed';
    fs.appendFileSync(out, `${JSON.stringify({ target: result.testFilePath, outcome, skipped: someSkipped, reads: [] })}\n`);
  }
  getLastError() {
    if (this.zeroMatchFiles.length > 0) {
      return new Error(
        `EnactAttribution: testNamePattern matched zero in-scope tests in: ${this.zeroMatchFiles.join(', ')}`
      );
    }
    return undefined;
  }
};
JEST_REPORTER
        for target in "$@"; do
            test=$(realpath -ms --relative-to=.. "$target")
            if [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ] && ! rg -qxF -- "$test" "$ENACT_FOOTPRINT_TARGETS"; then
                rest+=("$target")
                continue
            fi
            n=$((n + 1))
            lane=parallel
            [[ "$target" != *.serial.test.ts ]] || lane=serial
            expected_invocations=$((expected_invocations + 1))
            attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
            attempt_reports+=("$attempt_report")
            # The footprint uses the repository path; jest receives its normalized absolute path.
            echo "🎙️  tracing $test (the $lane lane) for enact's reach map"
            # The lane's script ends in an array option (--testPathIgnorePatterns): --reporters
            # is one too, and --ci ends it.
            set_now_ms _t0_ms
            if [ "$JEST_DIRECT_READY" = true ]; then
                junit_name="${JEST_JUNIT_OUTPUT_NAME:-}"
                junit_name="${junit_name%.xml}-${lane}.xml"
                build_jest_lane_cmd "$lane" true
                echo "$lane ${SHARD_INDEX:-1}/${SHARD_COUNT:-1}"
                ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
                JEST_JUNIT_OUTPUT_NAME="$junit_name" \
                    "${ENACT_EXE:-enact}" trace run --node-functions --outcomes --require-skips-report --shared-tmpdir --no-fingerprint \
                    --reach-file "$ENACT_FOOTPRINT_DIR/nodejs-traced-$n.json" -t "$test" -- \
                    ./node_modules/.bin/jest "${JEST_LANE_CMD[@]}" "${base_reporters[@]}" "--reporters=$reporter" --ci ${ENACT_TEST_VERBOSE:+--verbose} "${test_name_args[@]}" "$target" || status=1
            else
                ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
                    "${ENACT_EXE:-enact}" trace run --node-functions --outcomes --require-skips-report --shared-tmpdir --no-fingerprint \
                    --reach-file "$ENACT_FOOTPRINT_DIR/nodejs-traced-$n.json" -t "$test" -- \
                    pnpm run "test:$lane" "${base_reporters[@]}" "--reporters=$reporter" --ci ${ENACT_TEST_VERBOSE:+--verbose} "${test_name_args[@]}" "$target" || status=1
            fi
            set_now_ms _t1_ms
            printf '__ENACT_TARGET_MS__\t%s\t%d\n' "$test" "$((_t1_ms - _t0_ms))"
        done
        if [ "${#rest[@]}" -eq 0 ]; then
            emit_clean_attempt_marker_if_verified
            exit "$status"
        fi
        set -- "${rest[@]}"
        NODEJS_LANES=""
        for target in "$@"; do
            lane=parallel
            [[ "$target" != *.serial.test.ts ]] || lane=serial
            [[ " $NODEJS_LANES " == *" $lane "* ]] || NODEJS_LANES="$NODEJS_LANES $lane"
        done
    else
        status=0
    fi
    # The scripts end in --testPathIgnorePatterns, an array option: paths given right after it
    # are more patterns to ignore, and the lane runs every other file. A flag first ends the
    # array (--ci, as on CI's runners: missing snapshots fail rather than being written).
    # ENACT_TEST_VERBOSE: each test's line (`✓`/`✕`), which enact reads into per-test outcomes.
    if [[ " $NODEJS_LANES " == *" parallel "* ]]; then
        expected_invocations=$((expected_invocations + 1))
        attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
        attempt_reports+=("$attempt_report")
        ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
            run_jest_lane parallel "${base_reporters[@]}" --ci ${ENACT_TEST_VERBOSE:+--verbose} "${test_name_args[@]}" "$@" || { rc=$?; [ "$status" -ne 0 ] || status=$rc; }
    fi
    # Both lanes run; the first failure is the status. No --passWithNoTests: a lane that runs
    # has files (every shard of the suite draws some, and a targeted run lists them).
    if [[ " $NODEJS_LANES " == *" serial "* ]]; then
        expected_invocations=$((expected_invocations + 1))
        attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
        attempt_reports+=("$attempt_report")
        ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
            run_jest_lane serial "${base_reporters[@]}" --ci ${ENACT_TEST_VERBOSE:+--verbose} "${test_name_args[@]}" "$@" || { rc=$?; [ "$status" -ne 0 ] || status=$rc; }
    fi
    emit_clean_attempt_marker_if_verified
    exit "$status"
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

shard="shard${shard_index}"
[ "$suite" = jest ] || shard="rust_e2e"

# The Django schema: ci-nodejs.yml restores a schema dump into test_posthog. This clones the
# backend's migrated template instead, under the service slot's name: the tests write and truncate it,
# and test_posthog is the template itself.
django_db="test_posthog_nodejs_slot${ENACT_SERVICE_SLOT:-$shard_index}"
[ "$suite" = jest ] || django_db="test_posthog_nodejs_rust_e2e"
with_templates fresh_django_clone "$django_db"
export NODEJS_DJANGO_DATABASE_URL="postgres://${PGUSER}:${PGPASSWORD:-posthog}@${PGHOST}:${PGPORT}/$django_db"
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=3072}"
unset PYTEST_XDIST_WORKER TOX_PARALLEL_ENV

# A managed node prepare already installed this checkout; do not reinstall or take its
# node-modules lock in every shard. Manual runs keep the same store as managed installs.
# The shards build one dist: one at a time (exclusive.sh).
# turbo.json's build keys its cache on SHARD_INDEX and SHARD_COUNT (CI's shards are machines of
# their own): with them each shard missed it and rebuilt @posthog/hogvm (`rm -rf dist` first)
# under the jest of a shard already running ("Cannot find module '@posthog/hogvm'"). Without
# them the first shard builds and the others restore its cached outputs.
if [[ ! "${ENACT_PREPARED:-}" =~ (^|,)[[:space:]]*node[[:space:]]*(,|$) ]]; then
    showcase/scripts/exclusive.sh node-modules pnpm --filter=@posthog/nodejs... install --frozen-lockfile \
        --prefer-offline --store-dir "${ENACT_PNPM_STORE:-$PWD/.enact/state/pnpm-store}"
fi
showcase/scripts/build_hogvm.sh
_has_prebuilt_addons() {
    [ -f rust/common/hogvm/node/index.node ] \
        && [ -f rust/replay-anonymizer-node/index.node ] \
        && [ -f rust/replay-anonymizer-node/dist/index.js ] \
        && [ -f rust/ai-research/replay-core-v4-node/index.node ]
}
case "${ENACT_COMPONENT:-}" in
    nodejs_logs | nodejs_base | nodejs_ingestion_core | nodejs_ingestion)
        # Pure JS/TS lanes: neither build native Rust napi addons nor use @posthog/replay-headless.
        ;;
    nodejs_servers | nodejs_cdp | nodejs_cdp_quarantine_core | nodejs_cdp_quarantine_hog)
        # Uses native Rust napi addons (via nodejs_addons:build or native_addon_cache.py) but never @posthog/replay-headless.
        if _has_prebuilt_addons; then
            echo "native addons prebuilt (nodejs_addons:build output hit)"
        elif [ -f showcase/scripts/native_addon_cache.py ]; then
            showcase/scripts/exclusive.sh nodejs-build python3 showcase/scripts/native_addon_cache.py ensure
        else
            showcase/scripts/exclusive.sh nodejs-build env -u SHARD_INDEX -u SHARD_COUNT bin/turbo --filter=@posthog/nodejs prepare
        fi
        ;;
    *)
        if _has_prebuilt_addons; then
            echo "native addons prebuilt (nodejs_addons:build output hit)"
        elif [ -f showcase/scripts/native_addon_cache.py ]; then
            showcase/scripts/exclusive.sh nodejs-build python3 showcase/scripts/native_addon_cache.py ensure
        elif [ "${ENACT_REPLAY_HEADLESS_MANAGED:-0}" = "1" ]; then
            echo "native addons missing and showcase/scripts/native_addon_cache.py unavailable with ENACT_REPLAY_HEADLESS_MANAGED=1 (refusing turbo prepare fallback)" >&2
            exit 1
        else
            showcase/scripts/exclusive.sh nodejs-build env -u SHARD_INDEX -u SHARD_COUNT bin/turbo --filter=@posthog/nodejs prepare
            rm -f common/replay-headless/dist/.enact-build-key
        fi
        if [ "${ENACT_REPLAY_HEADLESS_MANAGED:-0}" = "1" ]; then
            for out in common/replay-headless/dist/player.html common/replay-headless/dist/protocol.js; do
                [ -e "$out" ] || { echo "missing required replay-headless output: $out" >&2; exit 1; }
            done
            echo "replay-headless prebuilt (replay_headless:build output hit)"
        else
            showcase/scripts/build_replay_headless.sh
        fi
        ;;
esac

# The lanes that run. Without arguments both, each its shard of the suite: every shard of the
# three draws files of both. Arguments may match one lane's files only, so a lane runs when
# jest lists a file of it (--listTests, after --shard), and arguments that match none in
# either lane fail the run: a run given tests that ran none is no pass.
# The job passes its selected test files (paths from the checkout's root) as arguments; a run
# by hand gives arguments, or test files through enact (`enact run --shard
# nodejs_servers:test:1/1=<file>,...`), listed one per line in $ENACT_TARGETS_FILE when no argument does.
lanes="parallel serial"
if [ "$suite" = rust-ingestion-e2e ]; then
    # Source the Rust CI build settings AFTER `native_addon_cache.py ensure` so
    # `CARGO_PROFILE_DEV_DEBUG=0` and target linker/flag overrides do not fork
    # the release native-addon manifest digests from the shared ABI cache, while
    # still sharing the workspace target dir for `ingestion-consumer` below and
    # in the service-instance re-exec.
    # shellcheck source=rust_ci_env.sh
    source showcase/scripts/rust_ci_env.sh
    # ci-nodejs.yml's pre-build (ingestion-worker-proto's build script runs protoc): the test's
    # `cargo run` then starts the consumer at once, within its readiness wait.
    lanes=""
    (cd rust && cargo build -p ingestion-consumer)
elif [ "$#" -gt 0 ]; then
    lanes=""
    nodejs_root="$(cd nodejs && pwd -P)"
    load_jest_lane_args "$nodejs_root"
    if [ "$explicit_files" = true ] && classify_explicit_lanes "$nodejs_root" "$@"; then
        :
    else
        lanes=""
        for lane in parallel serial; do
            listed=$(cd nodejs && run_jest_lane "$lane" --silent --ci --listTests "$@") || {
                echo "✗ run_nodejs_tests.sh: jest couldn't list the $lane lane's tests for: $*" >&2
                exit 1
            }
            [[ "$listed" == *.test.ts* ]] && lanes="$lanes $lane"
        done
        export ENACT_JEST_INDEX_WARMED=1
    fi
    if [ -z "$lanes" ]; then
        echo "✗ run_nodejs_tests.sh: no test of either lane matches: $*" >&2
        exit 1
    fi
fi

# Resolve the environment CUE file for both primary-lock scoping and nested service fallback.
resolve_env_file() {
    if [ -n "${ENACT_ENVIRONMENT_FILE:-}" ]; then
        printf '%s\n' "$ENACT_ENVIRONMENT_FILE"
    elif [ -f ".enact/env/nodejs/enve.cue" ]; then
        printf '%s\n' ".enact/env/nodejs/enve.cue"
    elif [ -f ".enact/env/nodejs-rust/enve.cue" ]; then
        printf '%s\n' ".enact/env/nodejs-rust/enve.cue"
    fi
}

# Resolve the primary-instance lock path scoped by ENVE_INSTANCE and resolved env_dir.
# Never unlink an flock file; the kernel releases LOCK_EX when the holder exits or dies.
primary_lock_path() {
    local lock_root="$1"
    local instance="$2"
    local env_file="$3"
    python3 - "$lock_root" "$instance" "$env_file" <<'PY'
import hashlib, os, sys
lock_root, instance, env_file = sys.argv[1:4]
env_dir = os.path.realpath(os.path.dirname(env_file) if env_file else "unknown")
safe_inst = "".join(c if c.isalnum() or c in "._-" else "_" for c in instance)
digest = hashlib.sha256(env_dir.encode("utf-8")).hexdigest()[:12]
tag = os.path.basename(env_dir) or "root"
safe_tag = "".join(c if c.isalnum() or c in "._-" else "_" for c in tag)
print(os.path.join(lock_root, f"{safe_inst}.{safe_tag}-{digest}.primary.lock"))
PY
}

# Acquire a non-blocking process-lifetime flock on <lock_path> (works on both macOS and Linux
# without relying on GNU flock(1)) and durably claim <current_gen> in the sibling
# <lock_base>.primary.gen sidecar before executing <cmd...>.
# When acquired and claimed, marks <acquired_marker>, clears O_CLOEXEC on the lock fd, and
# execs <cmd...> directly so the kernel keeps LOCK_EX held across <cmd> and any surviving
# child/descendant (no wrapper process, no signal-forwarding race).
# The .primary.gen claim is never cleared on exit, error, or signal, so each service
# generation enters the primary stack at most once.
# When busy, invalid, already claimed, or unreadable/corrupt, closes the fd, leaves
# <acquired_marker> absent, and exits 0 so the fallback `enve run` never inherits the lock
# fd or collides on exit codes.
try_run_with_primary_lock() {
    local lock_path="$1"
    local acquired_marker="$2"
    local current_gen="$3"
    shift 3
    mkdir -p "$(dirname "$lock_path")"
    python3 - "$lock_path" "$acquired_marker" "$current_gen" "$@" <<'PY'
import errno, fcntl, os, re, sys, tempfile

GEN_RE = re.compile(r"[A-Za-z0-9._:-]+")

lock_path, marker, current_gen = sys.argv[1], sys.argv[2], sys.argv[3]
cmd = sys.argv[4:]
if lock_path.endswith(".primary.lock"):
    claim_path = lock_path[: -len(".primary.lock")] + ".primary.gen"
else:
    claim_path = lock_path + ".gen"

fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    os.close(fd)
    sys.exit(0)

def fail_closed() -> None:
    os.close(fd)
    sys.exit(0)

if not GEN_RE.fullmatch(current_gen):
    fail_closed()

claimed = None
try:
    with open(claim_path, "rb") as cf:
        raw = cf.read()
    text = raw.decode("utf-8")
    if text.endswith("\n"):
        text = text[:-1]
    if not GEN_RE.fullmatch(text):
        fail_closed()
    claimed = text
except FileNotFoundError:
    claimed = None
except (OSError, UnicodeDecodeError):
    fail_closed()

if claimed == current_gen:
    fail_closed()

parent_dir = os.path.dirname(claim_path) or "."
tmp_fd = None
tmp_path = None
try:
    tmp_fd, tmp_path = tempfile.mkstemp(prefix=".primary.gen.tmp.", dir=parent_dir)
    payload = (current_gen + "\n").encode("utf-8")
    view = memoryview(payload)
    written = 0
    while written < len(payload):
        n = os.write(tmp_fd, view[written:])
        if n <= 0:
            raise OSError(errno.EIO, "short write")
        written += n
    os.fsync(tmp_fd)
    os.close(tmp_fd)
    tmp_fd = None
    os.replace(tmp_path, claim_path)
    tmp_path = None
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    dir_fd = os.open(parent_dir, dir_flags)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
except OSError:
    if tmp_fd is not None:
        try:
            os.close(tmp_fd)
        except OSError:
            pass
    if tmp_path is not None:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    fail_closed()

# Move lock fd out of low fds (especially 3/4 used for nested service log redirection).
hi = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 64)
os.close(fd)
with open(marker, "w") as mf:
    mf.write(str(os.getpid()))
os.set_inheritable(hi, True)
os.execvp(cmd[0], cmd)
PY
}

# Reuse enact's already-booted service stack when available (always true on single-job CI
# containers, and for the first consumer of a given ENACT_SERVICE_GENERATION locally). A
# non-blocking process-lifetime flock scoped by (ENVE_INSTANCE, env_dir) paired with a durable
# .primary.gen sidecar ensures distinct env_dirs (e.g. nodejs vs nodejs-dynamodb) do not
# contend, live holders (and their surviving children) cannot be displaced, each generation
# is claimed at most once (even after exit or SIGKILL), and subsequent or concurrent shards
# fall back to their own isolated nested enve service instance instead of colliding on
# posthog_test / test_cyclotron_node / Kafka group1.
if [ -n "${ENACT_SERVICES_ACTIVE:-}" ] && [ -n "${ENVE_INSTANCE:-}" ] && [ -n "${ENACT_SERVICE_GENERATION:-}" ] && [ -n "${CLICKHOUSE_TCP_PORT:-}" ] && [ -n "${KAFKA_HOSTS:-}" ]; then
    lock_env_file="$(resolve_env_file)"
    primary_lock="$(primary_lock_path "$PWD/.enact/state/nodejs" "$ENVE_INSTANCE" "$lock_env_file")"
    acquired_marker="$(mktemp)"
    rm -f "$acquired_marker"
    status=0
    try_run_with_primary_lock "$primary_lock" "$acquired_marker" "$ENACT_SERVICE_GENERATION" \
        env NODEJS_SHARD_INSTANCE="$ENVE_INSTANCE" NODEJS_LANES="$lanes" NODEJS_SUITE="$suite" \
        bash -c 'echo "[$1] reusing enact service instance $2 (0s nested service boot)" >&2; shift 2; exec bash showcase/scripts/run_nodejs_tests.sh "$@"' _ "$shard" "$ENVE_INSTANCE" "$@" || status=$?
    if [ -f "$acquired_marker" ]; then
        rm -f "$acquired_marker"
        exit "$status"
    fi
fi

# The shard's instance: the run's (enact's enact-<n>, else enve's default) and the shard's
# service slot, which no other running shard of the run holds.
# Fresh, as a CI runner's services (enve starts from empty data unless --keep-data): a
# previous run's topics, groups and tables once hid missing ones (the Kafka engine's
# unsuffixed topics).
instance="${ENVE_INSTANCE:-default}-nodejs${ENACT_SERVICE_SLOT:-$shard_index}"
[ "$suite" = jest ] || instance="${ENVE_INSTANCE:-default}-rust-e2e${ENACT_SERVICE_SLOT:-1}"
log="$PWD/.enact/state/nodejs/$instance.services.log"
mkdir -p "$(dirname "$log")"
echo "[$shard] jest in service instance $instance (its services' log: $log)" >&2
status=0
isolation_flag=()
if [ "${ENACT_NO_ISOLATE:-}" = 1 ] || [ "${ENACT_NO_ISOLATE:-}" = true ] || [ -n "${ENACT_SERVICES_ACTIVE:-}" ]; then
    isolation_flag=(--isolation=host)
fi
env_flag=()
resolved_env_file="$(resolve_env_file)"
if [ -n "$resolved_env_file" ]; then
    env_flag=(-f "$resolved_env_file")
fi
case "${ENACT_COMPONENT:-}" in
    nodejs_ingestion)
        nodejs_services="postgres,redis,clickhouse,kafka,seaweedfs-open"
        ;;
    nodejs_replay)
        nodejs_services="postgres,redis,clickhouse,kafka,seaweedfs,seaweedfs-open,dynamodb"
        ;;
    nodejs_cdp|nodejs_cdp_quarantine_hog|nodejs_cdp_quarantine_core)
        nodejs_services="postgres,redis,clickhouse,kafka,seaweedfs,valkey-cluster,maildev"
        ;;
    nodejs_servers)
        nodejs_services="postgres,redis,clickhouse,kafka,seaweedfs,seaweedfs-open,valkey-cluster,maildev"
        ;;
    nodejs_logs|nodejs_ingestion_core)
        nodejs_services="postgres,redis,clickhouse,kafka"
        ;;
    *)
        nodejs_services="postgres,redis,clickhouse,kafka,seaweedfs,seaweedfs-open,valkey-cluster,dynamodb,maildev"
        ;;
esac
NODEJS_SHARD_INSTANCE="$instance" NODEJS_LANES="$lanes" NODEJS_SUITE="$suite" NODEJS_NESTED_FDS=1 \
    enve run ${env_flag[@]+"${env_flag[@]}"} --locked ${isolation_flag[@]+"${isolation_flag[@]}"} --instance "$instance" --wait=10m --no-deps --with-services="$nodejs_services" \
    -- bash showcase/scripts/run_nodejs_tests.sh "$@" 3>&1 4>&2 >"$log" 2>&1 || status=$?
if [ "$status" -ne 0 ]; then
    echo "[$shard] failed ($status); complete instance $instance service log: $log" >&2
    echo "[$shard] first 40 lines:" >&2
    head -n 40 "$log" >&2 || true
    echo "[$shard] first diagnostic lines (up to 40):" >&2
    awk 'tolower($0) ~ /(^|[^[:alpha:]])(error|fatal|panic|failed|denied|refused)([^[:alpha:]]|$)/ {
        print NR ": " $0
        if (++shown == 40) exit
    }' "$log" >&2 || true
    echo "[$shard] last 40 lines:" >&2
    tail -n 40 "$log" >&2 || true
fi
exit "$status"

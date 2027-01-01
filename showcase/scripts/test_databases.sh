#!/usr/bin/env bash
# Per-worker test databases on the shared enve Postgres and ClickHouse.
#
# Every pytest worker (a test shard or the repo-invariants audit) gets its
# own clone of the migrated templates, so workers never share a database and
# never touch the templates while they run:
#   test_posthog          -> test_posthog_<worker>          (Django)
#   test_posthog_persons  -> test_posthog_<worker>_persons  (sqlx persons)
#   test_posthog_<worker>_<product>                          (fresh: products/db_routing.yaml)
#   test_dagster_<worker>                                    (fresh)
#   ClickHouse posthog_test_<worker>                         (fresh)
# The worker's database is posthog_<worker> (DATABASE_URL, and PGDATABASE, which the
# product databases' names start with), so Django's test databases are the clones' names;
# PostHog's settings derive the ClickHouse name from PYTEST_XDIST_WORKER.
#
# The templates are built once, by the first worker to arrive, under a file
# lock; later workers wait for the lock and then for the templates to be free.
# Source this file and call prepare_worker_databases <worker>.

_lock_key_segment() {
    local value="$1"
    # Replace anything outside [A-Za-z0-9.] with '_' so '-' remains an
    # unambiguous field separator and filenames are safe across platforms.
    value="${value//[^A-Za-z0-9.]/_}"
    printf '%s' "${value:-default}"
}

test_db_lock_path() {
    if [ -n "${ENACT_TEST_DB_LOCK:-}" ]; then
        printf '%s\n' "$ENACT_TEST_DB_LOCK"
        return 0
    fi
    local raw_host="${PGHOST:-}" pg_host pg_port
    case "$raw_host" in
        ""|"127.0.0.1"|"localhost"|"LOCALHOST")
            pg_host="127.0.0.1"
            ;;
        *)
            pg_host=$(_lock_key_segment "$raw_host")
            ;;
    esac
    pg_port=$(_lock_key_segment "${PGPORT:-5432}")
    printf '.enact/state/test-databases/pg-%s-%s.lock\n' "$pg_host" "$pg_port"
}

template_key_lock_path() {
    printf '%s/locks/v3/%s/publish.lock\n' "${SNAPSHOT_ROOT%/}" "$TEMPLATE_KEY"
}

TEMPLATE_DB="test_posthog"
TEMPLATE_PERSONS_DB="test_posthog_persons"
# A cheap database-backed test whose session setup creates and migrates the
# templates (Django, persons via sqlx, ClickHouse schema).
TEMPLATE_BOOTSTRAP_TEST="${ENACT_TEMPLATE_BOOTSTRAP_TEST:-posthog/test/test_survey_question_ids.py::TestSurveyQuestionIds::test_questions_get_ids_on_creation}"

pg() { psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -v ON_ERROR_STOP=1 -qtA "$@"; }

database_exists() { [ "$(pg -d postgres -c "SELECT 1 FROM pg_database WHERE datname = '$1'")" = "1" ]; }

SNAPSHOT_ROOT="${ENACT_TEMPLATE_SNAPSHOT_DIR:-${HOME}/.cache/enact/snapshots}"
PROTECTED_SNAPSHOT_ROOT="${ENACT_PROTECTED_SNAPSHOT_DIR:-${HOME%/}/.cache/enact/snapshots}"

pg_template() {
    local sub=$1
    shift
    ENACT_ENVIRONMENT_FILE=".enact/env/py/enve.cue" python3 showcase/scripts/template_inputs.py "$sub" "$@"
}

current_template_key() {
    local server_version
    server_version=$(pg -d postgres -c 'SHOW server_version_num') || return 1
    pg_template key "$server_version" "$TEMPLATE_BOOTSTRAP_TEST"
}

configure_template_cache() {
    TEMPLATE_KEY=$(current_template_key) || return 1
    [[ "$TEMPLATE_KEY" =~ ^[a-f0-9]{64}$ ]] || return 1
    TEMPLATE_FORMAT="enact-test-template-v3:$TEMPLATE_KEY"
    SNAPSHOT_DIR="$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY"
}

validate_template_inputs() {
    [ "$(current_template_key)" = "$TEMPLATE_KEY" ] || {
        echo "Template inputs changed during setup. Rerun the backend command." >&2
        return 1
    }
}

template_schema_ready() {
    [ "$(pg -d "$TEMPLATE_DB" -c "SELECT to_regclass('public.posthog_organization') IS NOT NULL")" = t ] \
        && [ "$(pg -d "$TEMPLATE_PERSONS_DB" -c "SELECT to_regclass('public.posthog_person') IS NOT NULL")" = t ]
}

template_ready() {
    [ "$(pg -d postgres -c "SELECT count(*) FROM pg_database WHERE datname IN ('$TEMPLATE_DB', '$TEMPLATE_PERSONS_DB') AND shobj_description(oid, 'pg_database') = '$TEMPLATE_FORMAT'")" = 2 ] \
        && template_schema_ready
}

mark_templates_ready() {
    template_schema_ready || return 1
    pg -d postgres -c "COMMENT ON DATABASE $TEMPLATE_DB IS '$TEMPLATE_FORMAT';" >/dev/null || return 1
    pg -d postgres -c "COMMENT ON DATABASE $TEMPLATE_PERSONS_DB IS '$TEMPLATE_FORMAT';" >/dev/null
}

reset_templates() {
    local db
    wait_templates_free || return 1
    for db in "$TEMPLATE_DB" "$TEMPLATE_PERSONS_DB"; do
        pg -d postgres -c "DROP DATABASE IF EXISTS $db;" >/dev/null || return 1
        pg -d postgres -c "CREATE DATABASE $db;" >/dev/null || return 1
    done
}

sync_sqlx_migrations() {
    local target_db="${1:-$TEMPLATE_PERSONS_DB}"
    # PG* variables preserve credentials without interpolating them into a URL.
    DATABASE_URL="postgresql:///$target_db" sqlx migrate run --source rust/persons_migrations
}

snapshot_manifest() { # [format]: the dump's own key's, by default this key's
    local server_version
    server_version=$(pg -d postgres -c 'SHOW server_version_num') || return 1
    printf '%s pg%s\n' "${1:-$TEMPLATE_FORMAT}" "$((server_version / 10000))"
    sha256sum postgres.dump persons.dump migrations.json
}

# Restores a saved dump pair (<key dir>/<generation>) into fresh templates, once its
# manifest shows it intact and made on this Postgres major.
restore_generation() { # <directory> <format>
    local expected actual
    expected=$(cat "$1/manifest") || return 1
    actual=$(cd "$1" && snapshot_manifest "$2") || return 1
    if [ "$expected" != "$actual" ]; then
        echo "Test database snapshot $1 is incompatible or corrupt. Remove its key directory's current-v3 and rerun to rebuild it." >&2
        return 1
    fi
    reset_templates || return 1
    pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TEMPLATE_DB" --no-owner --no-acl --exit-on-error "$1/postgres.dump" || return 1
    pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TEMPLATE_PERSONS_DB" --no-owner --no-acl --exit-on-error "$1/persons.dump"
}

snapshot_generation_bytes() { # <gen_dir>
    local gen_dir="$1"
    cat "$gen_dir/manifest" "$gen_dir/postgres.dump" "$gen_dir/persons.dump" "$gen_dir/migrations.json" 2>/dev/null \
        | wc -c | tr -d '[:space:]'
}

# Refresh mtime on a verified key directory and its active generation markers so
# host GC (`gha-cache-gc`) sees fresh usage without adding files or altering dumps.
touch_v3_generation_activity() { # <key_dir> <generation>
    local key_dir="$1" gen="$2" path touched=0
    for path in "$key_dir/current-v3" "$key_dir/$gen/manifest" "$key_dir/$gen" "$key_dir"; do
        [ -e "$path" ] || continue
        if touch -c "$path" 2>/dev/null; then
            touched=1
        fi
    done
    if [ "$touched" -eq 0 ]; then
        echo "Test database activity refresh skipped: key=${key_dir##*/}" >&2
    fi
    return 0
}

_canonical_dir_path() { # <path>
    local p="${1%/}"
    if [ -d "$p" ]; then
        (cd "$p" 2>/dev/null && pwd -P) || printf '%s\n' "$p"
    else
        printf '%s\n' "$p"
    fi
}

# When local host `pg-templates/v3/<key>` is missing (e.g. after host GC), verify
# the Actions/protected `backend-templates` snapshot (`~/.cache/enact/snapshots/v3/<key>`)
# for exact template format/schema, Postgres runtime major, and both dump checksums,
# then populate `$SNAPSHOT_DIR` atomically.
rehydrate_from_protected_snapshots() {
    REHYDRATE_REASON="not_attempted"
    local prot_root="${ENACT_PROTECTED_SNAPSHOT_DIR:-${PROTECTED_SNAPSHOT_ROOT:-${HOME%/}/.cache/enact/snapshots}}"
    if [ -z "$prot_root" ]; then
        REHYDRATE_REASON="no_protected_root"
        return 1
    fi
    local local_canon prot_canon
    local_canon=$(_canonical_dir_path "$SNAPSHOT_ROOT")
    prot_canon=$(_canonical_dir_path "$prot_root")
    if [ "$local_canon" = "$prot_canon" ]; then
        REHYDRATE_REASON="same_root"
        return 1
    fi

    local prot_key_dir="${prot_root%/}/v3/$TEMPLATE_KEY"
    if [ ! -f "$prot_key_dir/current-v3" ] || [ -L "$prot_key_dir/current-v3" ]; then
        REHYDRATE_REASON="not_found"
        return 1
    fi
    local gen
    gen=$(cat "$prot_key_dir/current-v3" 2>/dev/null || true)
    if [[ ! "$gen" =~ ^v3\.[a-zA-Z0-9]{8}$ ]] || [ ! -d "$prot_key_dir/$gen" ] || [ -L "$prot_key_dir/$gen" ]; then
        REHYDRATE_REASON="invalid_generation"
        echo "Test database protected rehydration rejected: key=$TEMPLATE_KEY source=$prot_key_dir reason=$REHYDRATE_REASON" >&2
        return 1
    fi
    local fname
    for fname in manifest postgres.dump persons.dump migrations.json; do
        if [ ! -s "$prot_key_dir/$gen/$fname" ] || [ -L "$prot_key_dir/$gen/$fname" ]; then
            REHYDRATE_REASON="missing_or_empty_files"
            echo "Test database protected rehydration rejected: key=$TEMPLATE_KEY gen=$gen source=$prot_key_dir reason=$REHYDRATE_REASON file=$fname" >&2
            return 1
        fi
    done

    local expected actual
    expected=$(cat "$prot_key_dir/$gen/manifest" 2>/dev/null) || {
        REHYDRATE_REASON="manifest_read_error"
        echo "Test database protected rehydration rejected: key=$TEMPLATE_KEY gen=$gen source=$prot_key_dir reason=$REHYDRATE_REASON" >&2
        return 1
    }
    actual=$(cd "$prot_key_dir/$gen" && snapshot_manifest "$TEMPLATE_FORMAT") || {
        REHYDRATE_REASON="manifest_verify_error"
        echo "Test database protected rehydration rejected: key=$TEMPLATE_KEY gen=$gen source=$prot_key_dir reason=$REHYDRATE_REASON" >&2
        return 1
    }
    if [ "$expected" != "$actual" ]; then
        REHYDRATE_REASON="manifest_mismatch"
        echo "Test database protected rehydration rejected: key=$TEMPLATE_KEY gen=$gen source=$prot_key_dir reason=$REHYDRATE_REASON" >&2
        return 1
    fi

    mkdir -p "$SNAPSHOT_DIR" || {
        REHYDRATE_REASON="local_mkdir_failed"
        return 1
    }
    local stage_dir pointer
    stage_dir=$(mktemp -d "$SNAPSHOT_DIR/.rehydrate.XXXXXXXX") || {
        REHYDRATE_REASON="stage_mkdir_failed"
        return 1
    }
    pointer="$SNAPSHOT_DIR/$gen.pointer.$$"
    for fname in manifest postgres.dump persons.dump migrations.json; do
        if ! cp -p "$prot_key_dir/$gen/$fname" "$stage_dir/$fname"; then
            rm -rf "$stage_dir"
            REHYDRATE_REASON="copy_failed"
            return 1
        fi
    done
    rm -rf "${SNAPSHOT_DIR:?}/$gen"
    if ! mv "$stage_dir" "$SNAPSHOT_DIR/$gen"; then
        rm -rf "$stage_dir"
        REHYDRATE_REASON="stage_rename_failed"
        return 1
    fi
    if ! printf '%s\n' "$gen" > "$pointer"; then
        rm -f "$pointer"
        REHYDRATE_REASON="pointer_write_failed"
        return 1
    fi
    if ! mv -f "$pointer" "$SNAPSHOT_DIR/current-v3"; then
        rm -f "$pointer"
        REHYDRATE_REASON="pointer_rename_failed"
        return 1
    fi
    touch_v3_generation_activity "$SNAPSHOT_DIR" "$gen"
    local bytes
    bytes=$(snapshot_generation_bytes "$SNAPSHOT_DIR/$gen")
    REHYDRATE_REASON="local_miss_protected_hit"
    echo "Test database cache rehydrated: key=$TEMPLATE_KEY gen=$gen bytes=${bytes:-0} source=$prot_key_dir reason=$REHYDRATE_REASON" >&2
    return 0
}

restore_from_snapshots() {
    local generation bytes
    [ -f "$SNAPSHOT_DIR/current-v3" ] || return 1
    generation=$(cat "$SNAPSHOT_DIR/current-v3") || return 1
    [[ "$generation" =~ ^v3\.[a-zA-Z0-9]{8}$ ]] || return 1
    restore_generation "$SNAPSHOT_DIR/$generation" "$TEMPLATE_FORMAT" || return 1
    sync_sqlx_migrations || return 1
    mark_templates_ready || return 1
    touch_v3_generation_activity "$SNAPSHOT_DIR" "$generation"
    bytes=$(snapshot_generation_bytes "$SNAPSHOT_DIR/$generation")
    echo "Test database cache hit: $TEMPLATE_KEY (gen=$generation bytes=${bytes:-0})" >&2
}

dump_snapshots() (
    local directory pointer previous
    validate_template_inputs || return 1
    template_ready || { echo "Test database templates are unverified. Run backend setup before taking a snapshot." >&2; return 1; }
    sync_sqlx_migrations || return 1
    mkdir -p "$SNAPSHOT_DIR" || return 1
    previous=$(cat "$SNAPSHOT_DIR/current-v3" 2>/dev/null || true)
    directory=$(mktemp -d "$SNAPSHOT_DIR/v3.XXXXXXXX") || return 1
    pointer="$directory.pointer"
    trap 'rm -f "$pointer"; rm -rf "$directory"' EXIT
    pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -Fc -d "$TEMPLATE_DB" -f "$directory/postgres.dump" || return 1
    pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -Fc -d "$TEMPLATE_PERSONS_DB" -f "$directory/persons.dump" || return 1
    # What a later key's miss checks before topping this dump up (`pg-template base`).
    pg_template migrations > "$directory/migrations.json" || return 1
    (cd "$directory" && snapshot_manifest > manifest) || return 1
    printf '%s\n' "${directory##*/}" > "$pointer" || return 1
    # Readers see either complete pair; failed writes leave the previous pair intact.
    mv "$pointer" "$SNAPSHOT_DIR/current-v3" || return 1
    trap - EXIT
    if [[ "$previous" =~ ^v3\.[a-zA-Z0-9]{8}$ ]]; then rm -rf "${SNAPSHOT_DIR:?}/$previous"; fi
    echo "Test database cache saved: $TEMPLATE_KEY" >&2
)

# Runs the bootstrap test, whose session setup migrates the templates: from nothing with
# --create-db, else (keepdb) only the migrations they lack.
# The server ends a session idle in a transaction for 5 minutes (enve.cue, as upstream's
# docker-compose.dev.yml CI runs). Building from nothing (~3060 migrations, 10-45 min) left a
# connection that long on a loaded VM: postgres ended it and the bootstrap failed creating
# posthog_externaldatadestination. Upstream's CI restores a schema dump instead. The
# bootstrap's own sessions run without the limit (PGOPTIONS, libpq's); the tests keep it.
run_bootstrap_test() { # [--create-db]
    PGOPTIONS="${PGOPTIONS:+$PGOPTIONS }-c idle_in_transaction_session_timeout=0" \
        env -u PYTEST_XDIST_WORKER -u TOX_PARALLEL_ENV -u CLICKHOUSE_DATABASE \
        python3 showcase/scripts/backend_runtime.py exec uv run --no-sync python -m pytest \
        "$@" --reuse-db -p no:cacheprovider -o pythonhashseed=0 --import-mode=importlib -q \
        "$TEMPLATE_BOOTSTRAP_TEST" >&2
}

# A cold build runs minutes without output: say before it starts how long it took last time
# on this machine (the snapshot root is the machine's), else the usual.
COLD_BUILD_SECONDS_FILE="$SNAPSHOT_ROOT/v3/cold-build-seconds"
cold_build_estimate() {
    local last
    last=$(cat "$COLD_BUILD_SECONDS_FILE" 2>/dev/null) || last=
    if [[ "$last" =~ ^[0-9]+$ ]]; then
        echo "the last one here took $((last / 60)) min $((last % 60)) s"
    else
        echo "about 8 min on an M-series Mac, 10-45 min on a loaded VM"
    fi
}

# Builds the templates from no dump: every migration, timed for cold_build_estimate.
cold_build() {
    local started=$SECONDS mig_count
    mig_count=$(pg_template migrations | python3 -c 'import json, sys; d = json.load(sys.stdin); print(len(d["migrations"] if isinstance(d, dict) and "migrations" in d else d))')
    echo "Building the test database templates from all ${mig_count} migrations: $(cold_build_estimate)." >&2
    reset_templates || return 1
    sync_sqlx_migrations || return 1
    run_bootstrap_test --create-db || return 1
    mkdir -p "${COLD_BUILD_SECONDS_FILE%/*}" && echo "$((SECONDS - started))" > "$COLD_BUILD_SECONDS_FILE"
}

# Stage a cross-key base generation into a private temp directory without taking
# a second per-key lock, verify its manifest and SHA-256s strictly inside that
# private copy, and restore from it.
# Returns:
#   0 = restored successfully from the private copy
#   2 = source generation vanished, was invalid, or failed verification (retry lookup once)
#   1 = restore itself failed (e.g. Postgres / pg_restore error)
_restore_base_from_private_copy() ( # <base_gen_dir>
    local base="$1" private_root private_dir fname base_format expected actual
    private_root="$SNAPSHOT_ROOT/tmp"
    if mkdir -p "$private_root" 2>/dev/null; then
        # Best-effort prune of abandoned base-copy dirs older than 1 day (leaves active runs intact).
        find "$private_root" -maxdepth 1 -type d -name 'base-copy.*' -mtime +0 -exec rm -rf -- {} + 2>/dev/null || true
        private_dir=$(mktemp -d "$private_root/base-copy.XXXXXXXX") || return 2
    else
        private_dir=$(mktemp -d) || return 2
    fi
    trap '[ -n "${private_dir:-}" ] && rm -rf "$private_dir"' EXIT
    for fname in manifest postgres.dump persons.dump migrations.json; do
        if [ ! -f "$base/$fname" ] || [ -L "$base/$fname" ]; then
            echo "Test database base snapshot vanished or invalid: $base/$fname" >&2
            return 2
        fi
        # Prefer hard links (shared inode survives source retirement with zero copy cost;
        # works on both macOS and Linux) and fall back to cp -p across devices.
        if ! ln "$base/$fname" "$private_dir/$fname" 2>/dev/null; then
            if ! cp -p "$base/$fname" "$private_dir/$fname" 2>/dev/null; then
                echo "Test database base snapshot copy failed: $base/$fname" >&2
                return 2
            fi
        fi
    done
    base_format=$(head -n1 "$private_dir/manifest" 2>/dev/null | cut -d' ' -f1)
    if [ -z "$base_format" ]; then
        echo "Test database base snapshot manifest unreadable: $base" >&2
        return 2
    fi
    expected=$(cat "$private_dir/manifest" 2>/dev/null) || return 2
    actual=$(cd "$private_dir" && snapshot_manifest "$base_format") || return 2
    if [ "$expected" != "$actual" ]; then
        echo "Test database base snapshot $base failed verification in private copy." >&2
        return 2
    fi
    reset_templates || return 1
    pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TEMPLATE_DB" --no-owner --no-acl --exit-on-error "$private_dir/postgres.dump" || return 1
    pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TEMPLATE_PERSONS_DB" --no-owner --no-acl --exit-on-error "$private_dir/persons.dump" || return 1
)

bootstrap_templates() {
    local base="" attempt rc=0 restored_base=""
    if [ -e "$SNAPSHOT_DIR/current-v3" ]; then
        restore_from_snapshots
        return $?
    fi
    if rehydrate_from_protected_snapshots; then
        restore_from_snapshots
        return $?
    fi
    # A miss tops up the newest dump the checkout's migrations extend, as upstream's CI
    # tops up its newest schema dump: minutes for a new migration, not a full rebuild.
    # Never acquire a second per-key lock; stage a private copy and retry lookup once
    # if the source generation vanishes or fails verification during concurrent retirement.
    for attempt in 1 2; do
        if ! base=$(pg_template base "$SNAPSHOT_ROOT/v3") || [ -z "$base" ]; then
            break
        fi
        rc=0
        _restore_base_from_private_copy "$base" || rc=$?
        if [ "$rc" -eq 0 ]; then
            restored_base="$base"
            break
        fi
        if [ "$rc" -eq 2 ] && [ "$attempt" -eq 1 ]; then
            echo "Test database base snapshot $base vanished or failed verification; retrying base lookup once." >&2
            continue
        fi
        break
    done
    if [ -n "$restored_base" ]; then
        echo "Test database cache miss: $TEMPLATE_KEY; migrating $restored_base forward (rehydrate=${REHYDRATE_REASON:-unknown})." >&2
        sync_sqlx_migrations || return 1
        if ! run_bootstrap_test; then
            # The dump's setup already ran (persons tables moved out of test_posthog): a
            # migration it can't take forward still builds, from nothing.
            echo "Migrating $restored_base forward failed." >&2
            cold_build || return 1
        fi
    else
        echo "Test database cache miss: $TEMPLATE_KEY; no dump to migrate forward (rehydrate=${REHYDRATE_REASON:-unknown})." >&2
        # Service startup can restore legacy dumps, so table existence is not provenance.
        cold_build || return 1
    fi
    sync_sqlx_migrations || return 1
    validate_template_inputs || return 1
    mark_templates_ready || return 1
    dump_snapshots
}

# Wait until nothing is connected to the templates; CREATE DATABASE ... TEMPLATE
# refuses a template that has sessions.
wait_templates_free() {
    local deadline=$((SECONDS + ${ENACT_TEMPLATE_FREE_TIMEOUT:-120}))
    while :; do
        local sessions
        sessions=$(pg -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname IN ('$TEMPLATE_DB', '$TEMPLATE_PERSONS_DB')") || return 1
        [ "${sessions:-0}" = "0" ] && return 0
        if [ "$SECONDS" -ge "$deadline" ]; then
            echo "Test database templates still have $sessions sessions after ${ENACT_TEMPLATE_FREE_TIMEOUT:-120}s" >&2
            return 1
        fi
        sleep 1
    done
}

clone_database() { # <name> <template>
    database_exists "$1" || pg -d postgres -c "CREATE DATABASE $1 TEMPLATE $2;" >/dev/null
}

# Runs <command...> once the migrated templates are ready, holding the locks that keep other
# workers from building, restoring or cloning them meanwhile.
with_templates() { # <command...>
    local db_lock
    db_lock=$(test_db_lock_path) || return 1
    mkdir -p "$(dirname "$db_lock")" || return 1
    (
        flock 9 || exit 1
        mkdir -p "$SNAPSHOT_ROOT" || exit 1
        exec 8>>"$SNAPSHOT_ROOT/templates.lock"
        flock 8 || exit 1
        configure_template_cache || exit 1
        if ! template_ready; then bootstrap_templates || exit 1; fi
        sync_sqlx_migrations || exit 1
        wait_templates_free || exit 1
        "$@"
    ) 9>>"$db_lock"
}

# A fresh clone of the migrated Django template (call through with_templates).
fresh_django_clone() { # <name>
    [[ "$1" =~ ^test_[a-z0-9_]{1,50}$ ]] || { echo "Invalid test database name: $1" >&2; return 1; }
    pg -d postgres -c "DROP DATABASE IF EXISTS $1 WITH (FORCE);" >/dev/null || return 1
    clone_database "$1" "$TEMPLATE_DB"
}

# The product databases (products/db_routing.yaml). Django creates their test databases
# from the models (no migrations: data_stores.py), under the worker's name.
product_databases() {
    sed -n 's/^ *database: *\([a-z0-9_]*\) *$/\1/p' products/db_routing.yaml 2>/dev/null | sort -u
}

# enve run exports static default ENVE_SERVICE_*_PORT values for every service in enve.cue
# even when enact's service-reach pruning skips launching clickhouse or kafka for a shard.
# Probe localhost TCP reachability so pruned services are skipped cleanly instead of failing
# with Connection refused.
_service_port_open() { # <port>
    local port="${1:-}"
    [[ "$port" =~ ^[0-9]+$ ]] && (exec 3<>/dev/tcp/127.0.0.1/"$port") 2>/dev/null
}

_clickhouse_active() {
    [ -n "${ENVE_SERVICE_CLICKHOUSE_PORT:-}" ] && _service_port_open "${CLICKHOUSE_TCP_PORT:-}"
}

_kafka_active() {
    [ -n "${ENVE_SERVICE_KAFKA_PORT:-}" ] \
        && [ "${KAFKA_HOSTS:-}" != "127.0.0.1:" ] \
        && [ "${ENACT_COMPONENT:-}" != "dagster" ] \
        && _service_port_open "${ENVE_SERVICE_KAFKA_PORT}"
}

# enact lists the services it launched for this shard in ENACT_LAUNCHED_SERVICES; a launched
# Kafka whose broker refuses connections must fail the prep, not silently skip topic creation.
_kafka_launched() {
    [[ ",${ENACT_LAUNCHED_SERVICES:-}," == *,kafka,* ]]
}

# `setup_test_environment --only-clickhouse` always creates the Kafka engine tables, which poll
# their broker until dropped. Dagster declares no Kafka and its conftest builds the ClickHouse
# schema without them, as upstream does, so its xdist workers skip this prep.
_xdist_clickhouse_prep_wanted() {
    [ "${ENACT_COMPONENT:-}" != "dagster" ] && _clickhouse_active
}

clone_worker_databases() { # <worker>
    local posthog_db="test_posthog_$1" db
    # Every run starts from fresh clones and an empty ClickHouse database,
    # as upstream jobs start from fresh containers.
    for db in "posthog_$1" "${posthog_db}_persons" "test_dagster_$1" $(product_databases | sed "s/^/${posthog_db}_/"); do
        pg -d postgres -c "DROP DATABASE IF EXISTS $db WITH (FORCE);" >/dev/null || return 1
    done
    if _clickhouse_active; then
        clickhouse-client --port "${CLICKHOUSE_TCP_PORT:?the env ClickHouse native port}" -q "DROP DATABASE IF EXISTS posthog_test_$1 SYNC;" >/dev/null || return 1
    fi
    fresh_django_clone "$posthog_db" || return 1
    clone_database "${posthog_db}_persons" "$TEMPLATE_PERSONS_DB" || return 1
    # The worker's own database (export_worker_database), empty as upstream's posthog is:
    # tests that write outside Django's test database connect to it (batch_exports'
    # postgres destination).
    pg -d postgres -c "CREATE DATABASE posthog_$1;" >/dev/null || return 1
    pg -d postgres -c "CREATE DATABASE test_dagster_$1;" >/dev/null || return 1
    if _clickhouse_active; then
        clickhouse-client --port "${CLICKHOUSE_TCP_PORT:?the env ClickHouse native port}" -q "CREATE DATABASE IF NOT EXISTS posthog_test_$1;" >/dev/null
    fi
}

# The worker's database: Django's default (DATABASE_URL), and PGDATABASE, from which
# data_stores.py names the product databases. Their test databases are then
# test_posthog_<worker>[_<product>], the names conftest.py's setup points the product
# aliases at. (pytest-django's TOX_PARALLEL_ENV suffix named them
# test_posthog_<product>_<worker>: the tests reached a database nobody created.)
export_worker_database() { # <worker>
    export PGDATABASE="posthog_$1"
    export DATABASE_URL="postgres://${PGUSER}:${PGPASSWORD:-$PGUSER}@${PGHOST}:${PGPORT}/posthog_$1"
}

# The worker name of a job's shard: <component>_<job>_shard<N>. The jobs of one run share
# its services (one instance per run or slot, not per job), so base:test's shard 1 and
# products:test's shard 1 running at once must not both be "shard1". Lower-case, [a-z0-9_]
# only, and at most WORKER_NAME_MAX: Postgres cuts identifiers at 63 bytes, and the longest
# is test_posthog_<worker>_<product> (13 + 1 + 23 for warehouse_sources_queue). A longer
# component and job keep a prefix and a hash of the whole, so names stay distinct.
WORKER_NAME_MAX=26
test_worker_name() { # <component> <job> <shard>
    local scope="${1}_${2}" suffix="shard${3}" hash
    [ -n "$1$2" ] || { echo "$suffix"; return; }
    scope=$(printf '%s' "$scope" | tr 'A-Z' 'a-z')
    scope="${scope//[^a-z0-9_]/_}"
    if [ $(( ${#scope} + 1 + ${#suffix} )) -gt "$WORKER_NAME_MAX" ]; then
        hash=$(printf '%s' "$scope" | sha256sum) || return 1
        scope="${scope:0:$(( WORKER_NAME_MAX - ${#suffix} - 8 ))}_${hash:0:6}"
    fi
    echo "${scope}_${suffix}"
}

# Exports the worker's environment and creates its databases. Fails loudly.
prepare_worker_databases() { # <worker>
    local worker="$1"
    local persons_db="test_posthog_${worker}_persons"
    local dagster_db="test_dagster_${worker}"
    local ch_db="posthog_test_${worker}"

    [[ "$worker" =~ ^[a-z0-9_]+$ ]] && [ "${#worker}" -le "$WORKER_NAME_MAX" ] || {
        echo "Invalid test worker name: $worker" >&2
        return 1
    }
    with_templates clone_worker_databases "$worker" || return 1

    # Redis numbers its databases (enve.cue starts it with 48). The shard's number n, 1-15:
    # under enact its service slot (ENACT_SERVICE_SLOT), since two jobs' shard N run at once
    # on the run's Redis and their shard numbers would share one; outside enact the worker's
    # trailing number (digits in the component's or job's name are no part of it). Its tests
    # take database 16+n and its AI-gateway tests, which flush theirs, 32+n: 0 and 1 are the
    # Node and Rust suites' (TEST_REDIS_URL and the "/1" feature-flags adds to it).
    local redis_n="${ENACT_SERVICE_SLOT:-}"
    if [ -z "$redis_n" ] && [[ "$worker" =~ ([0-9]+)$ ]]; then redis_n="${BASH_REMATCH[1]}"; fi
    if [ -n "$redis_n" ]; then
        [ "$redis_n" -ge 1 ] && [ "$redis_n" -le 15 ] || {
            echo "Redis has databases for shards 1-15, not $redis_n ($worker)" >&2
            return 1
        }
        export REDIS_URL="redis://${REDIS_HOST:-127.0.0.1}:${REDIS_PORT:?the env redis port}/$(( 16 + redis_n ))"
        export AI_GATEWAY_TEST_REDIS_DB=$(( 32 + redis_n ))
    fi

    if _kafka_active; then
        [ -f "showcase/scripts/create_test_kafka_topics.py" ] && [ -x ".venv/bin/python" ] || {
            echo "Kafka preparation requires showcase/scripts/create_test_kafka_topics.py and .venv/bin/python. Provision the backend environment and rerun." >&2
            return 1
        }
        .venv/bin/python showcase/scripts/create_test_kafka_topics.py --worker "$worker" || return 1
    fi

    export_worker_database "$worker"
    export PYTEST_XDIST_WORKER="$worker"
    export DAGSTER_TEST_POSTGRES_URL="postgresql://${PGUSER}:${PGUSER}@${PGHOST}:${PGPORT}/${dagster_db}"
    export PERSONS_DB_WRITER_URL="postgres://${PGUSER}:${PGUSER}@${PGHOST}:${PGPORT}/${persons_db}"
    export PERSONS_DATABASE_URL="postgres://${PGUSER}:${PGUSER}@${PGHOST}:${PGPORT}/${persons_db}"
    export CLICKHOUSE_DATABASE="$ch_db"
}

# Short base worker tag for pytest-xdist shards (<= 22 chars) so Postgres identifiers
# `test_posthog_<base>_gw<N>_<product>` (e.g. `_warehouse_sources_queue`, 24 chars)
# never exceed Postgres's 63-byte NAMEDATALEN limit (13 + 22 + 4 + 24 = 63).
XDIST_WORKER_BASE_MAX=22
test_xdist_base_name() { # <shard>
    local base="p_s${1:-1}"
    base=$(printf '%s' "$base" | tr 'A-Z' 'a-z')
    base="${base//[^a-z0-9_]/_}"
    if [ "${#base}" -gt "$XDIST_WORKER_BASE_MAX" ]; then
        base="${base:0:$XDIST_WORKER_BASE_MAX}"
    fi
    echo "$base"
}

clone_xdist_worker_databases() { # <base> <num_workers>
    local base="$1" num_workers="$2" i w ch_w posthog_db db
    pg -d postgres -c "DROP DATABASE IF EXISTS posthog_${base} WITH (FORCE);" >/dev/null || return 1
    pg -d postgres -c "CREATE DATABASE posthog_${base};" >/dev/null || return 1
    for ((i = 0; i < num_workers; i++)); do
        w="${base}_gw${i}"
        ch_w="gw${i}"
        posthog_db="test_posthog_${w}"
        for db in "posthog_${w}" "${posthog_db}_persons" "test_dagster_${w}" $(product_databases | sed "s/^/${posthog_db}_/"); do
            pg -d postgres -c "DROP DATABASE IF EXISTS $db WITH (FORCE);" >/dev/null || return 1
        done
        if _clickhouse_active; then
            clickhouse-client --port "${CLICKHOUSE_TCP_PORT:?the env ClickHouse native port}" -q "DROP DATABASE IF EXISTS posthog_test_${ch_w} SYNC;" >/dev/null || return 1
        fi
        fresh_django_clone "$posthog_db" || return 1
        clone_database "${posthog_db}_persons" "$TEMPLATE_PERSONS_DB" || return 1
        pg -d postgres -c "CREATE DATABASE posthog_${w};" >/dev/null || return 1
        pg -d postgres -c "CREATE DATABASE test_dagster_${w};" >/dev/null || return 1
        if _clickhouse_active; then
            clickhouse-client --port "${CLICKHOUSE_TCP_PORT:?the env ClickHouse native port}" -q "CREATE DATABASE IF NOT EXISTS posthog_test_${ch_w};" >/dev/null || return 1
        fi
    done
}

# Pre-provisions Postgres clones, Kafka topics, and ClickHouse schemas for pytest-xdist
# workers gw0..gw{N-1} on an isolated per-shard service stack.
prepare_xdist_worker_databases() { # <base> <num_workers>
    local base="$1" num_workers="$2"
    [[ "$base" =~ ^[a-z0-9_]+$ ]] && [ "${#base}" -le "$XDIST_WORKER_BASE_MAX" ] || {
        echo "Invalid xdist base worker name: $base" >&2
        return 1
    }
    [[ "$num_workers" =~ ^[0-9]+$ ]] && [ "$num_workers" -ge 1 ] && [ "$num_workers" -le 15 ] || {
        echo "Invalid xdist worker count: $num_workers" >&2
        return 1
    }
    with_templates clone_xdist_worker_databases "$base" "$num_workers" || return 1

    # Base Redis DBs 16 (app) and 32 (AI gateway); pytest_snapshot_worker.py shifts each
    # xdist worker gwN by +N (16+N and 32+N) at import time before django.setup().
    export REDIS_URL="redis://${REDIS_HOST:-127.0.0.1}:${REDIS_PORT:?the env redis port}/16"
    export AI_GATEWAY_TEST_REDIS_DB=32

    export_worker_database "$base"
    export ENACT_XDIST_BASE_WORKER="$base"
    unset PYTEST_XDIST_WORKER CLICKHOUSE_DATABASE PERSONS_DATABASE_URL PERSONS_DB_WRITER_URL DAGSTER_TEST_POSTGRES_URL

    if _kafka_launched && ! _service_port_open "${ENVE_SERVICE_KAFKA_PORT:-}"; then
        echo "Kafka was launched for this shard, but its broker on 127.0.0.1:${ENVE_SERVICE_KAFKA_PORT:-<unset>} refuses connections. Check the kafka service log." >&2
        return 1
    fi

    local pids=() i rc=0
    for ((i = 0; i < num_workers; i++)); do
        (
            if _kafka_active; then
                [ -f "showcase/scripts/create_test_kafka_topics.py" ] && [ -x ".venv/bin/python" ] || {
                    echo "Kafka preparation requires showcase/scripts/create_test_kafka_topics.py and .venv/bin/python. Provision the backend environment and rerun." >&2
                    exit 1
                }
                .venv/bin/python showcase/scripts/create_test_kafka_topics.py --worker "gw${i}" || exit 1
            fi
            if _xdist_clickhouse_prep_wanted && [ -x ".venv/bin/python" ] && [ -f "manage.py" ]; then
                PYTEST_XDIST_WORKER="gw${i}" CLICKHOUSE_DATABASE="posthog_test_gw${i}" \
                    TEST=1 .venv/bin/python manage.py setup_test_environment --only-clickhouse || exit 1
            fi
        ) &
        pids+=("$!")
    done
    local pid
    for pid in "${pids[@]}"; do
        wait "$pid" || rc=1
    done
    [ "$rc" -eq 0 ] || return 1
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    case "${1:-}" in
        snapshot|restore) ;;
        *)
            echo "Usage: $0 [snapshot|restore]" >&2
            exit 1
            ;;
    esac
    db_lock=$(test_db_lock_path) || exit 1
    mkdir -p "$(dirname "$db_lock")" || exit 1
    exec 9>>"$db_lock"
    flock 9 || exit 1
    configure_template_cache || exit 1
    key_lock=$(template_key_lock_path) || exit 1
    mkdir -p "$(dirname "$key_lock")" || exit 1
    exec 8>>"$key_lock"
    case "$1" in
        snapshot)
            flock -x 8 || exit 1
            dump_snapshots
            ;;
        restore)
            flock -s 8 || exit 1
            restore_from_snapshots
            ;;
    esac
fi

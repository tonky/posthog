#!/usr/bin/env bash
# Single-producer build script for the `test_db:template` job.
#
# Ensures `$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY` is populated (either via warm
# restore or cold migration bootstrap) and stages ONLY that active key into
# repo-relative `.enact/state/pg-templates/v3/$TEMPLATE_KEY/` so enact can
# publish it once and materialize it for all downstream backend/e2e shards.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# shellcheck source=snapshot_root.sh
source showcase/scripts/snapshot_root.sh
# shellcheck source=test_databases.sh
source showcase/scripts/test_databases.sh
# shellcheck source=template_lock.sh
source showcase/scripts/template_lock.sh

# On hosted runners where `$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY` missed (e.g. a new PG migration
# landed), best-effort restore the newest verified protected R2 `backend-templates` pack into
# disposable staging and promote only a strict migration ancestor (`pg_template base`) so
# `bootstrap_templates` tops up only the new migration instead of running a ~14m cold rebuild.
_prior_staged_key=""
if [ "${GITHUB_ACTIONS:-}" = "true" ] && [ -z "${ENACT_HOST_CACHE:-}" ] \
    && [ -n "${ENACT_CACHE_PUBLIC_URL:-}" ]; then
    if configure_template_cache 2>/dev/null && [ -n "${SNAPSHOT_DIR:-}" ] && [ ! -f "$SNAPSHOT_DIR/current-v3" ]; then
        _prior_dir="$(mktemp -d "${TMPDIR:-/tmp}/enact-pg-prior.XXXXXXXX")"
        trap 'rm -rf "$_prior_dir"' EXIT
        if "${ENACT_EXE:-${ENACT_BIN:-enact}}" ci cache-pack restore \
            --scope backend-templates \
            --short-os-arch \
            --require-inheritance-eligible \
            --expected-git-ref "refs/heads/${ENACT_DEFAULT_BRANCH:-enact}" \
            --expected-workflow "${ENACT_WARM_WORKFLOW:-posthog-platform - Warm Hosted Caches}" \
            --symlinks deny \
            --version "${ENACT_BACKEND_TEMPLATES_VERSION:-4}" \
            --link-target "$_prior_dir" >/dev/null 2>&1; then
            if _prior_base="$(pg_template base "$_prior_dir" 2>/dev/null)" && [ -d "$_prior_base" ]; then
                _prior_key="$(basename "$(dirname "$_prior_base")")"
                if [ -n "$_prior_key" ] && [ ! -e "$SNAPSHOT_ROOT/v3/$_prior_key" ]; then
                    mkdir -p "$SNAPSHOT_ROOT/v3"
                    mv "$(dirname "$_prior_base")" "$SNAPSHOT_ROOT/v3/$_prior_key"
                    if [ "$_prior_key" = "$TEMPLATE_KEY" ]; then
                        echo "build_test_db_template.sh: promoted exact-key prior R2 backend-templates snapshot $_prior_key (skipping cold rebuild)" >&2
                    else
                        _prior_staged_key="$_prior_key"
                        echo "build_test_db_template.sh: staged verified prior R2 backend-templates ancestor $_prior_key for incremental top-up" >&2
                    fi
                fi
            fi
        fi
        rm -rf "$_prior_dir"
        trap - EXIT
    fi
fi

with_templates true

configure_template_cache
if [ ! -f "$SNAPSHOT_DIR/current-v3" ]; then
    with_templates dump_snapshots
fi

# Keep `$SNAPSHOT_ROOT/v3` non-accumulating so R2 cache-pack save uploads only `$TEMPLATE_KEY`.
if [ -n "$_prior_staged_key" ] && [ "$_prior_staged_key" != "$TEMPLATE_KEY" ]; then
    rm -rf "${SNAPSHOT_ROOT:?}/v3/$_prior_staged_key"
fi

gen=$(cat "$SNAPSHOT_DIR/current-v3")
if [[ ! "$gen" =~ ^v3\.[a-zA-Z0-9]{8}$ ]] || [ ! -d "$SNAPSHOT_DIR/$gen" ]; then
    echo "✗ build_test_db_template.sh: invalid snapshot generation '$gen' in $SNAPSHOT_DIR" >&2
    exit 1
fi

out_root=".enact/state/pg-templates/v3"
out_dir="$out_root/$TEMPLATE_KEY"
rm -rf "$out_root"
mkdir -p "$out_dir"
cp -a "$SNAPSHOT_DIR/$gen" "$out_dir/$gen"
cp -a "$SNAPSHOT_DIR/current-v3" "$out_dir/current-v3"
template_seed_inputs_json > "$out_dir/seed-inputs.json"

# Export the ClickHouse `posthog_test` DDL schema once so Node.js test shards can apply it
# directly via `clickhouse-client --multiquery` without needing Python or `.venv`.
if [ -n "${CLICKHOUSE_TCP_PORT:-}" ]; then
    TEST=1 KAFKA_HOSTS="__ENACT_KAFKA_HOSTS__" \
        uv run --no-sync python manage.py setup_test_environment --only-clickhouse
    {
        echo "CREATE DATABASE IF NOT EXISTS posthog_test;"
        clickhouse-client --port "$CLICKHOUSE_TCP_PORT" --format TSVRaw -q "
            SELECT create_table_query || ';'
            FROM system.tables
            WHERE database = 'posthog_test'
            ORDER BY
                multiIf(
                    engine = 'Dictionary', 1,
                    engine = 'Kafka', 3,
                    engine IN ('MaterializedView', 'View', 'LiveView', 'WindowView'), 4,
                    2
                ),
                name
        "
    } > "$out_dir/clickhouse-schema.sql"
    echo "test_db:template exported ClickHouse DDL -> $out_dir/clickhouse-schema.sql ($(wc -l < "$out_dir/clickhouse-schema.sql") lines)" >&2
fi

# PostHog's modules, compiled once for all backend shards. They only save time, so a failure here
# must not cost the template.
if ! TEST=1 uv run --no-sync python showcase/scripts/compiled_modules.py pack "$out_dir/compiled-modules.tar"; then
    echo "test_db:template: no compiled modules this time; each test process compiles its own" >&2
    rm -f "$out_dir/compiled-modules.tar"
fi

echo "test_db:template published TEMPLATE_KEY=$TEMPLATE_KEY ($gen) -> $out_dir" >&2

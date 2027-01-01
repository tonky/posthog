#!/usr/bin/env bash
# Per-key publish.lock / flock -s shared-read lock split for PostHog v3
# database templates, wired outside test_databases.sh so test_databases.sh
# stays byte-identical and existing pg-template keys (v3) do not invalidate.
#
# Source this file immediately AFTER test_databases.sh. It overrides
# with_templates() to replace the coarse global exclusive lock
# ($SNAPSHOT_ROOT/templates.lock) with:
#   1. Per-Postgres-instance exclusive lock (resolved by test_db_lock_path()
#      from canonical PGHOST + PGPORT, or verbatim ENACT_TEST_DB_LOCK, fd 9)
#      protecting that server instance's template databases.
#   2. Per-key lock ($SNAPSHOT_ROOT/locks/v3/$TEMPLATE_KEY/publish.lock, fd 8),
#      always acquired strictly after fd 9 and kept outside $SNAPSHOT_ROOT/v3/
#      so `enact helper pg-template verify` and hosted actions/cache archives
#      only see clean <key>/{current-v3,v3.*} entries:
#        - Warm consumers acquire a shared lock (`flock -s 8`) so multiple
#          concurrent warm restores for the same key run in parallel without
#          serialization.
#        - Cold producers release the shared lock, acquire an exclusive lock
#          (`flock -x 8`) on that key's `publish.lock`, and double-check
#          `$SNAPSHOT_DIR/current-v3` before building. If a racing producer
#          published the key while waiting, we downgrade to `flock -s 8` and
#          restore instead of duplicating the cold build.
#        - Direct `with_templates dump_snapshots` calls hold `flock -x 8`
#          across the dump (reusing fd 8 if already held exclusively from a
#          cold build) so a dump on one Postgres instance never races with a
#          restore on another Postgres instance for the same key.
#        - Readers/writers on different keys lock different `publish.lock`
#          files and never block each other.
#        - fd 8 is closed immediately after snapshot restore/publish (or after
#          dump_snapshots completes), before clone callbacks run.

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

# Atomically seed `<dest_dir>` from repo-relative `.enact/state/pg-templates/v3/<key>`
# materialized by `test_db:template`. Never touches `live-v1/` or `ch-v1/`.
_seed_artifact_key() {
    local key="$1" dest_dir="$2"
    local artifact_dir=".enact/state/pg-templates/v3/$key"
    [ -f "$artifact_dir/current-v3" ] && [ ! -L "$artifact_dir/current-v3" ] || return 1
    local gen
    gen=$(cat "$artifact_dir/current-v3") || return 1
    [[ "$gen" =~ ^v3\.[a-zA-Z0-9]{8}$ ]] || return 1
    [ -d "$artifact_dir/$gen" ] && [ ! -L "$artifact_dir/$gen" ] || return 1
    local fname
    for fname in manifest postgres.dump persons.dump migrations.json; do
        [ -s "$artifact_dir/$gen/$fname" ] && [ ! -L "$artifact_dir/$gen/$fname" ] || return 1
    done
    local expected actual
    expected=$(cat "$artifact_dir/$gen/manifest" 2>/dev/null) || return 1
    actual=$(cd "$artifact_dir/$gen" && snapshot_manifest "enact-test-template-v3:$key") || return 1
    if [ "$expected" != "$actual" ]; then
        echo "test_db:template consumer rejected artifact TEMPLATE_KEY=$key ($gen) (manifest mismatch)" >&2
        return 1
    fi
    mkdir -p "$dest_dir" || return 1
    local stage_dir pointer
    stage_dir=$(mktemp -d "$dest_dir/.seed.XXXXXXXX") || return 1
    pointer="$dest_dir/$gen.pointer.$$"
    if ! cp -a "$artifact_dir/$gen/." "$stage_dir/"; then
        rm -rf "$stage_dir"
        return 1
    fi
    rm -rf "${dest_dir:?}/$gen"
    if ! mv "$stage_dir" "$dest_dir/$gen"; then
        rm -rf "$stage_dir"
        return 1
    fi
    if ! printf '%s\n' "$gen" > "$pointer"; then
        rm -f "$pointer"
        return 1
    fi
    if ! mv -f "$pointer" "$dest_dir/current-v3"; then
        rm -f "$pointer"
        return 1
    fi
    echo "test_db:template consumer seeded TEMPLATE_KEY=$key ($gen) from $artifact_dir" >&2
    return 0
}

# Atomically seed `$SNAPSHOT_DIR` from repo-relative `.enact/state/pg-templates/v3/$TEMPLATE_KEY`
# materialized by `test_db:template`. Must be called while holding `flock -x 8` on `publish.lock`.
seed_snapshot_from_artifact() {
    [ "${ENACT_STRICT_PROTECTED_REHYDRATE:-0}" = "1" ] && return 1
    _seed_artifact_key "$TEMPLATE_KEY" "$SNAPSHOT_DIR"
}

# Versioned (v2) portable compatibility manifest for cross-host and cross-architecture
# (`aarch64` <-> `x86_64`) sibling seeding of `arch_independent: true` pg_dump templates.
# Captures portable `platform.python_version()`, Postgres/sqlx versions, migration digest,
# relevant env vars, and schema/lock file digests while omitting arch-specific Nix store paths.
template_seed_inputs_json() {
    local server_version sqlx_ver mig_sha
    server_version=$(pg -d postgres -c 'SHOW server_version_num') || return 1
    sqlx_ver=$(sqlx --version 2>/dev/null) || return 1
    mig_sha=$(pg_template migrations | sha256sum | awk '{print $1}') || return 1
    TEMPLATE_SEED_SERVER_VERSION="$server_version" \
    TEMPLATE_SEED_SQLX_VERSION="$sqlx_ver" \
    TEMPLATE_SEED_MIGRATIONS_SHA256="$mig_sha" \
    TEMPLATE_SEED_BOOTSTRAP_TEST="${TEMPLATE_BOOTSTRAP_TEST:-}" \
    python3 - <<'PY'
import hashlib, json, os, pathlib, platform, sys

sys.path.insert(0, str(pathlib.Path("showcase/scripts").resolve()))
import template_inputs

extra_lock_files = [
    ".enact/env/py/enve.cue",
    ".enact/env/py/enve.lock",
    "uv.lock",
    "posthog/management/commands/setup_test_environment.py",
]
schema_files = sorted(set(extra_lock_files) | set(template_inputs.list_schema_files(pathlib.Path.cwd())))
file_hashes = {}
for rel in schema_files:
    p = pathlib.Path(rel)
    file_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None

# Omit arch-specific Nix store paths (`python_store_rel`) and compiler build banners
# (`sys.version`) so `arch_independent: true` pg_dump snapshots produced on ARM64
# (`mac1`) are safely accepted by X64 (`ibp8`/`l7`/hosted) consumers whenever the
# Python minor/patch version, Postgres/sqlx versions, locks, migrations, and env match.
payload = {
    "version": 2,
    "python_version": platform.python_version(),
    "server_version": os.environ["TEMPLATE_SEED_SERVER_VERSION"].strip(),
    "sqlx_version": os.environ["TEMPLATE_SEED_SQLX_VERSION"].strip(),
    "bootstrap_test": os.environ["TEMPLATE_SEED_BOOTSTRAP_TEST"],
    "migrations_sha256": os.environ["TEMPLATE_SEED_MIGRATIONS_SHA256"].strip(),
    "env": {
        k: os.environ.get(k)
        for k in ("CI", "DJANGO_SETTINGS_MODULE", "ENACT_TEMPLATE_BOOTSTRAP_TEST")
    },
    "files": file_hashes,
}
print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
PY
}

# On exact-key miss (e.g. x86_64 consumer reusing an aarch64 `test_db:template`
# `arch_independent: true` pg_dump artifact), promote a verified sibling key from
# `.enact/state/pg-templates/v3/*` directly into `$SNAPSHOT_DIR` (`$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY`)
# when BOTH:
#   1. Its v2 `seed-inputs.json` matches the consumer's `template_seed_inputs_json` identically
#      (Postgres/Python/sqlx versions, uv.lock/enve.lock, migrations_sha256, schema files, env).
#   2. Its `manifest` verifies against `snapshot_manifest "enact-test-template-v3:$key"`
#      (Postgres major version and SHA-256 of postgres.dump, persons.dump, migrations.json).
# Re-stamps `manifest` with `$TEMPLATE_FORMAT` so `restore_from_snapshots` gets an immediate
# 0s cache hit instead of running `bootstrap_templates` forward migration.
# Must be called while holding `flock -x 8` on `publish.lock`.
seed_snapshot_from_verified_sibling() {
    [ "${ENACT_STRICT_PROTECTED_REHYDRATE:-0}" = "1" ] && return 1
    local artifact_root=".enact/state/pg-templates/v3"
    [ -d "$artifact_root" ] || return 1
    local expected_inputs
    expected_inputs=$(template_seed_inputs_json) || return 1
    [ -n "$expected_inputs" ] || return 1
    local entry key sibling_inputs gen fname missing expected_manifest actual_manifest stage_dir pointer
    for entry in "$artifact_root"/*; do
        [ -d "$entry" ] || continue
        key=$(basename "$entry")
        [ "$key" = "$TEMPLATE_KEY" ] && continue
        if [ ! -s "$entry/seed-inputs.json" ]; then
            echo "test_db:template consumer skipped sibling TEMPLATE_KEY=$key (missing seed-inputs.json)" >&2
            continue
        fi
        sibling_inputs=$(cat "$entry/seed-inputs.json") || continue
        if [ "$sibling_inputs" != "$expected_inputs" ]; then
            echo "test_db:template consumer rejected sibling TEMPLATE_KEY=$key (seed-inputs.json mismatch)" >&2
            continue
        fi
        [ -f "$entry/current-v3" ] || continue
        gen=$(cat "$entry/current-v3") || continue
        [[ "$gen" =~ ^v3\.[a-zA-Z0-9]{8}$ ]] || continue
        [ -d "$entry/$gen" ] || continue
        missing=0
        for fname in manifest postgres.dump persons.dump migrations.json; do
            if [ ! -s "$entry/$gen/$fname" ]; then
                missing=1
                break
            fi
        done
        [ "$missing" -eq 0 ] || continue
        expected_manifest=$(cat "$entry/$gen/manifest") || continue
        actual_manifest=$(cd "$entry/$gen" && snapshot_manifest "enact-test-template-v3:$key") || continue
        if [ "$expected_manifest" != "$actual_manifest" ]; then
            echo "test_db:template consumer rejected sibling TEMPLATE_KEY=$key (manifest mismatch)" >&2
            continue
        fi
        mkdir -p "$SNAPSHOT_DIR" || return 1
        stage_dir=$(mktemp -d "$SNAPSHOT_DIR/.seed.XXXXXXXX") || return 1
        pointer="$SNAPSHOT_DIR/$gen.pointer.$$"
        if ! cp -a "$entry/$gen/postgres.dump" "$entry/$gen/persons.dump" "$entry/$gen/migrations.json" "$stage_dir/"; then
            rm -rf "$stage_dir"
            return 1
        fi
        if ! (cd "$stage_dir" && snapshot_manifest "$TEMPLATE_FORMAT") > "$stage_dir/manifest"; then
            rm -rf "$stage_dir"
            return 1
        fi
        rm -rf "${SNAPSHOT_DIR:?}/$gen"
        if ! mv "$stage_dir" "$SNAPSHOT_DIR/$gen"; then
            rm -rf "$stage_dir"
            return 1
        fi
        if ! printf '%s\n' "$gen" > "$pointer"; then
            rm -f "$pointer"
            return 1
        fi
        if ! mv -f "$pointer" "$SNAPSHOT_DIR/current-v3"; then
            rm -f "$pointer"
            return 1
        fi
        echo "test_db:template consumer promoted verified sibling TEMPLATE_KEY=$key -> $TEMPLATE_KEY ($gen) from $entry" >&2
        return 0
    done
    return 1
}

with_templates() { # <command...>
    local db_lock
    db_lock=$(test_db_lock_path) || return 1
    mkdir -p "$(dirname "$db_lock")" || return 1
    (
        flock 9 || exit 1
        configure_template_cache || exit 1
        local key_lock_held=""
        if ! template_ready; then
            local key_lock
            key_lock=$(template_key_lock_path) || exit 1
            mkdir -p "$(dirname "$key_lock")" || exit 1
            exec 8>>"$key_lock"
            flock -s 8 || exit 1
            key_lock_held="s"
            if [ -f "$SNAPSHOT_DIR/current-v3" ]; then
                restore_from_snapshots || exit 1
            else
                # Release shared lock before taking exclusive publish lock to avoid
                # upgrade deadlock when two cold producers miss simultaneously.
                flock -u 8 || exit 1
                flock -x 8 || exit 1
                key_lock_held="x"
                if [ -f "$SNAPSHOT_DIR/current-v3" ]; then
                    # A racing producer published this key while we waited: downgrade
                    # to shared so concurrent warm readers proceed in parallel.
                    flock -s 8 || exit 1
                    key_lock_held="s"
                    restore_from_snapshots || exit 1
                elif seed_snapshot_from_artifact; then
                    # Seeded $SNAPSHOT_DIR from test_db:template's artifact: downgrade
                    # to shared so concurrent warm readers proceed in parallel.
                    flock -s 8 || exit 1
                    key_lock_held="s"
                    restore_from_snapshots || exit 1
                elif seed_snapshot_from_verified_sibling; then
                    # Promoted a verified cross-arch/cross-host sibling artifact directly
                    # into $SNAPSHOT_DIR: downgrade to shared and restore (0s forward migration).
                    flock -s 8 || exit 1
                    key_lock_held="s"
                    restore_from_snapshots || exit 1
                elif rehydrate_from_protected_snapshots; then
                    # Rehydrated $SNAPSHOT_DIR from protected backend-templates snapshot:
                    # downgrade to shared so concurrent warm readers proceed in parallel.
                    flock -s 8 || exit 1
                    key_lock_held="s"
                    restore_from_snapshots || exit 1
                else
                    bootstrap_templates || exit 1
                fi
            fi
            if [ "${1:-}" != "dump_snapshots" ] || [ "$key_lock_held" != "x" ]; then
                exec 8>&-
                key_lock_held=""
            fi
        fi
        sync_sqlx_migrations || exit 1
        wait_templates_free || exit 1
        if [ "${1:-}" = "dump_snapshots" ] && [ "$key_lock_held" != "x" ]; then
            local dump_key_lock
            dump_key_lock=$(template_key_lock_path) || exit 1
            mkdir -p "$(dirname "$dump_key_lock")" || exit 1
            exec 8>>"$dump_key_lock"
            flock -x 8 || exit 1
            key_lock_held="x"
        fi
        local rc=0
        "$@" || rc=$?
        if [ -n "$key_lock_held" ]; then
            exec 8>&-
        fi
        exit "$rc"
    ) 9>>"$db_lock"
}

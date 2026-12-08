#!/usr/bin/env bash
# Whole-repository pytest guards, as upstream's "Repo checks" job runs them.
# Runs on its own database clones so it never touches the templates or the
# test shards that run at the same time.
set -euo pipefail
export PATH="$PWD/bin:$PATH"
reuse=()
# Same probe as run_sharded_pytest.sh: the harness starts services around the
# run, so the runner's ENACT_SERVICES_ACTIVE flag says nothing about them.
export PGHOST="${PGHOST:-127.0.0.2}" PGUSER="${PGUSER:-posthog}" PGPASSWORD="${PGPASSWORD:-posthog}"
if [ -n "${PGPORT:-}" ] && pg_isready -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -q; then
    if [ -f "$(dirname "${BASH_SOURCE[0]}")/snapshot_root.sh" ]; then
        # shellcheck source=snapshot_root.sh
        source "$(dirname "${BASH_SOURCE[0]}")/snapshot_root.sh"
    fi
    # shellcheck source=test_databases.sh
    source "$(dirname "${BASH_SOURCE[0]}")/test_databases.sh"
    if [ -f "$(dirname "${BASH_SOURCE[0]}")/template_lock.sh" ]; then
        # shellcheck source=template_lock.sh
        source "$(dirname "${BASH_SOURCE[0]}")/template_lock.sh"
    fi
    # The digits pick the worker's Redis database, past the shards' 1..8.
    prepare_worker_databases "audit9"
    reuse=(--reuse-db)
fi
NUM_WORKERS="${PYTEST_NUM_WORKERS:-$(nproc 2>/dev/null || echo 2)}"
# The import budget times django.setup() in child processes: beside the other workers it
# measured their load. It runs after them, on its own, as upstream runs the directory (one
# process, no xdist).
timed=posthog/test/repo_invariants/test_startup_import_budget.py::test_no_new_heavy_imports_at_setup
budget_file=posthog/test/repo_invariants/test_startup_import_budget.py

targets=()
for arg in "$@"; do
    if [[ "$arg" == @* ]]; then
        tfile="${arg#@}"
        while IFS= read -r line || [ -n "$line" ]; do
            [ -n "$line" ] && targets+=("$line")
        done <"$tfile"
    elif [ -n "$arg" ]; then
        targets+=("$arg")
    fi
done
if [ "${#targets[@]}" -eq 0 ]; then
    targets=("posthog/test/repo_invariants")
fi

run_timed=0
has_dir=0
for t in "${targets[@]}"; do
    if [ -d "$t" ]; then
        has_dir=1
        run_timed=1
    elif [ "$t" = "$budget_file" ] || [ "$t" = "$timed" ]; then
        run_timed=1
    fi
done

pytest() {
    # The backend runtime is installed before the run (ci.cue's toolchain.python.install).
    env -u E2E_TESTING python3 showcase/scripts/backend_runtime.py exec uv run --no-sync python -m pytest \
        -v --rootdir="$PWD" -p no:cacheprovider -o pythonhashseed=0 ${reuse[@]+"${reuse[@]}"} "$@"
}

if [ "$has_dir" -eq 0 ] && [ "${#targets[@]}" -eq 1 ]; then
    if [ "$run_timed" -eq 1 ]; then
        pytest "${targets[@]}" --deselect "$timed"
        pytest "$timed"
    else
        pytest "${targets[@]}"
    fi
else
    if [ "$has_dir" -eq 0 ] && [ "${#targets[@]}" -lt "$NUM_WORKERS" ]; then
        NUM_WORKERS="${#targets[@]}"
    fi
    if [ "$run_timed" -eq 1 ]; then
        pytest -n "$NUM_WORKERS" "${targets[@]}" --deselect "$timed"
        pytest "$timed"
    else
        pytest -n "$NUM_WORKERS" "${targets[@]}"
    fi
fi

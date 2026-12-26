#!/usr/bin/env bash
set -euo pipefail

# Match Depot's Canvas setup only on the shard exercising the Node builder.
if [[ $1 == @ ]]; then
    set -- products/{messaging,canvas,pulse,streamlit_apps,today,reminders,notifications,field_notes}/backend
fi
needs_builder() {
    if [[ $1 == @* ]]; then
        grep -Eq '^products/canvas/backend/tests/test_cloud_builder\.py(::|$)' "${1#@}"
    else
        [[ $* == *products/canvas/backend* ]]
    fi
}
if needs_builder "$@"; then
    npm ci --ignore-scripts --omit=dev --no-audit --no-fund --prefix products/canvas/packages/canvas_builder
fi
exec bash showcase/scripts/run_sharded_pytest.sh "$@"

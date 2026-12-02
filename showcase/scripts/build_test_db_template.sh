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

with_templates true

configure_template_cache
if [ ! -f "$SNAPSHOT_DIR/current-v3" ]; then
    with_templates dump_snapshots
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
echo "test_db:template published TEMPLATE_KEY=$TEMPLATE_KEY ($gen) -> $out_dir" >&2

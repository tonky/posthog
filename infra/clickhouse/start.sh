#!/usr/bin/env bash
# The clickhouse service's command (enve.cue), in the checkout with the instance's $DATA_DIR:
# renders config.xml's @DATA_DIR@ and @ROOT@ (a named instance's data dir lies deeper than
# .enve/data), lays this platform's profile overrides over upstream's users, and starts the
# server. Platform choices live here, not in enve.cue's command.
#
# ClickHouse's Poco::Glob walks every ancestor directory of config, users, UDF XML, and data
# paths from / down. Because $DATA_DIR lives under the checkout (.enve/instances/...), passing
# checkout-rooted paths causes ClickHouse to list the repo root (dir:.), invalidating every
# ClickHouse-dependent test whenever any top-level file is added or removed. Staging a tiny
# config/symlink dir under $TMPDIR (data -> $DATA_DIR on disk, plus symlinks to the checkout
# XMLs and user_scripts) keeps actual data on disk in $DATA_DIR, preserves direct file-read
# reach on the XMLs, and eliminates repo-root/subdir dir listings from clickhouse-server.
set -euo pipefail
data=${DATA_DIR:?DATA_DIR is the instance data dir enve gives a service}
root=$PWD

sed -e "s|@DATA_DIR@|$data|g" -e "s|@ROOT@|$root|g" "$data/config.template.xml" > "$data/config.xml"
# Upstream's users and profiles (docker/clickhouse/users-dev.xml, which compose mounts as
# users.xml), through a link in the data dir: ClickHouse merges the users.d/ beside a users
# file over it, so overrides go to the data dir and the checkout stays upstream's.
ln -sfn "$root/docker/clickhouse/users-dev.xml" "$data/users.xml"
rm -rf "$data/users.d"
mkdir -p "$data/users.d"
cp "infra/clickhouse/users.d/memory.xml" "$data/users.d/"
platform=$(uname -s | tr '[:upper:]' '[:lower:]')
if [ -f "infra/clickhouse/users.d/$platform.xml" ]; then
    cp "infra/clickhouse/users.d/$platform.xml" "$data/users.d/"
fi

# Mirror only the config/symlink entrypoints outside $root so Poco::Glob never lists repo root.
cfg_id=$(printf '%s' "$data" | cksum | awk '{print $1 "-" $2}')
tmp_root="${TMPDIR:-/tmp}"
cfg="${tmp_root%/}/enact-ch-cfg-${cfg_id}"
mkdir -p "$cfg"
ln -sfn "$data" "$cfg/data"
ln -sfn "$root/docker/clickhouse/users-dev.xml" "$cfg/users.xml"
rm -rf "$cfg/users.d"
mkdir -p "$cfg/users.d"
cp "$data/users.d/"*.xml "$cfg/users.d/"
ln -sfn "$root/docker/clickhouse/user_defined_function.xml" "$cfg/user_defined_function.xml"
ln -sfn "$root/posthog/user_scripts/latest_user_defined_function.xml" "$cfg/latest_user_defined_function.xml"
ln -sfn "$root/posthog/user_scripts" "$cfg/user_scripts"
sed -e "s|@ROOT@/docker/clickhouse/user_defined_function.xml|$cfg/user_defined_function.xml|g" \
    -e "s|@ROOT@/posthog/user_scripts/latest_user_defined_function.xml|$cfg/latest_user_defined_function.xml|g" \
    -e "s|@ROOT@/posthog/user_scripts/|$cfg/user_scripts/|g" \
    -e "s|@DATA_DIR@/users.xml|$cfg/users.xml|g" \
    -e "s|@DATA_DIR@|$cfg/data|g" \
    -e "s|@ROOT@|$root|g" \
    "$data/config.template.xml" > "$cfg/config.xml"

export MALLOC_CONF="${MALLOC_CONF:-dirty_decay_ms:1000,muzzy_decay_ms:1000}"
cd "$cfg"
exec clickhouse-server --config-file="$cfg/config.xml"

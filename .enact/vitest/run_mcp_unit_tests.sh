#!/usr/bin/env bash
# Prepare and run PostHog MCP unit tests (`mcp:test`) with `globalSetup: []`.
#
# Why: upstream `services/mcp/vitest.config.mts` runs `tests/global-setup.ts`
# (`pnpm exec tsx scripts/copy-instructions.ts`) inside Vitest's shared main
# process, which causes all 220 unit tests to record `guidelines.md` and
# `parser_recipe_examples.yaml`. Running `copy-instructions.ts` here before
# tracing and overriding only `globalSetup: []` lets `vitest-attribution.mjs`
# credit `services/mcp/shared/*` exclusively to the unit tests that import them.
#
# Safety & concurrency invariants (fail-closed):
# 1. Upstream `services/mcp/tests/global-setup.ts` and `services/mcp/vitest.config.mts`
#    must match their pinned SHA-256 digests so upstream changes to global setup or
#    Vitest config can never be silently bypassed.
# 2. Shared-checkout concurrency (`comp_mcp` runs 4 shards that may share a local
#    checkout, each with its own per-shard `TMPDIR`): preparation is serialized ONLY
#    around copying/verification via a checkout-scoped `fcntl.flock` stored under
#    `.enact/state/locks/mcp-shared-prep.{lock,stamp}` (matching `build_once.sh:17`,
#    ignored via `.git/info/exclude`) and keyed by the SHA-256 digests of both source
#    prompts, `copy-instructions.ts`, and this wrapper.
#    - Reuse fast path: if the stamp matches AND both destinations exist, are
#      non-empty, and match the current source SHA-256 digests, nothing is unlinked
#      and `copy-instructions.ts` is skipped, eliminating reader/writer unlink races.
#    - Prepare path: stale stamp and destinations are removed before invoking
#      `copy-instructions.ts`, both outputs are verified non-empty and hash-matched
#      before atomically writing the stamp (or cleaned up on any failure).
#    - Lock is ALWAYS released before `exec vitest.sh` so shards overlap freely and
#      all verification reads happen outside `enact trace run`.
#
# Usage:
#   run_mcp_unit_tests.sh --check-pins [repo_root]
#   run_mcp_unit_tests.sh [relative_test_targets...]   (run from services/mcp)
set -euo pipefail

PINNED_GLOBAL_SETUP_SHA256="e474f6f3ad8d78348449307dfe6e7e81f94f045ebe71cbc900dfeb28732ff606"
PINNED_VITEST_CONFIG_SHA256="36dc5322fca811c98266c22c09b58f5b023d9d1e7ea025867710df7274472a41"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
repo="$(cd "${here}/../.." && pwd -P)"
wrapper="${here}/$(basename "${BASH_SOURCE[0]}")"

sha256_file() {
    local path="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$path" | awk '{print $1}'
    else
        shasum -a 256 "$path" | awk '{print $1}'
    fi
}

check_one_pin() {
    local root="$1"
    local rel="$2"
    local expected="$3"
    local full="${root}/${rel}"
    if [ ! -f "$full" ]; then
        echo "✗ run_mcp_unit_tests.sh: pinned upstream file missing: ${rel} (expected sha256=${expected})" >&2
        return 1
    fi
    local actual
    actual="$(sha256_file "$full")"
    if [ "$actual" != "$expected" ]; then
        echo "✗ run_mcp_unit_tests.sh: upstream drift detected in ${rel}" >&2
        echo "  expected sha256: ${expected}" >&2
        echo "  actual   sha256: ${actual}" >&2
        echo "  Inspect the upstream change, update .enact/vitest/run_mcp_unit_tests.sh + .enact/vitest/mcp.noglobal.config.mts if needed, and re-pin." >&2
        return 1
    fi
}

check_upstream_pins() {
    local root="${1:-$repo}"
    local ok=0
    check_one_pin "$root" "services/mcp/tests/global-setup.ts" "$PINNED_GLOBAL_SETUP_SHA256" || ok=1
    check_one_pin "$root" "services/mcp/vitest.config.mts" "$PINNED_VITEST_CONFIG_SHA256" || ok=1
    return "$ok"
}

if [ "${1:-}" = "--check-pins" ]; then
    check_upstream_pins "${2:-$repo}"
    exit $?
fi

# 1. Fail closed on upstream drift before acquiring lock or invoking vitest.
check_upstream_pins "$repo"

# 2. Prepare shared prompt files once per checkout under a short checkout-scoped lock
#    at `.enact/state/locks/mcp-shared-prep.{lock,stamp}` (matching `build_once.sh:17`);
#    lock is released when python exits before vitest.sh.
python3 -I -X utf8 - "$repo" "$wrapper" <<'PY'
import fcntl
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
wrapper = Path(sys.argv[2]).resolve()
mcp_dir = repo / "services/mcp"
copier = mcp_dir / "scripts/copy-instructions.ts"

pairs = (
    (
        repo / "products/posthog_ai/skills/querying-posthog-data/references/guidelines.md",
        mcp_dir / "shared/guidelines.md",
    ),
    (
        repo / "products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
        mcp_dir / "shared/parser_recipe_examples.yaml",
    ),
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_nonempty(path: Path, label: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        print(f"✗ run_mcp_unit_tests.sh: required {label} missing or empty: {path}", file=sys.stderr)
        sys.exit(1)


for src, _ in pairs:
    ensure_nonempty(src, "source prompt")
ensure_nonempty(copier, "copier script")

src_hashes = [(src, dst, sha256_file(src)) for src, dst in pairs]
expected_key = ":".join(
    ["v1"]
    + [h for _, _, h in src_hashes]
    + [sha256_file(copier), sha256_file(wrapper)]
)

lock_dir = repo / ".enact/state/locks"
lock_dir.mkdir(parents=True, exist_ok=True)
lock_path = lock_dir / "mcp-shared-prep.lock"
stamp_path = lock_dir / "mcp-shared-prep.stamp"


def outputs_valid() -> bool:
    for _, dst, want_hash in src_hashes:
        try:
            if not dst.is_file() or dst.stat().st_size == 0:
                return False
            if sha256_file(dst) != want_hash:
                return False
        except OSError:
            return False
    return True


def clear_stale() -> None:
    stamp_path.unlink(missing_ok=True)
    for _, dst, _ in src_hashes:
        dst.unlink(missing_ok=True)


with lock_path.open("a+b") as lock_f:
    fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
    try:
        current_stamp = ""
        if stamp_path.is_file():
            try:
                current_stamp = stamp_path.read_text(encoding="utf-8").strip()
            except OSError:
                current_stamp = ""

        # Reuse fast path: matching stamp AND verified non-empty hash-matched outputs.
        # Do NOT unlink or re-run copy-instructions.ts so concurrent readers never see ENOENT.
        if current_stamp == expected_key and outputs_valid():
            sys.exit(0)

        # Prepare path: clear stale stamp & outputs so a failed/no-op copy cannot leave stale data.
        clear_stale()

        proc = subprocess.run(
            ["pnpm", "exec", "tsx", "scripts/copy-instructions.ts"],
            cwd=str(mcp_dir),
        )
        if proc.returncode != 0:
            clear_stale()
            sys.exit(proc.returncode)

        for src, dst, want_hash in src_hashes:
            if not dst.is_file() or dst.stat().st_size == 0:
                print(
                    f"✗ run_mcp_unit_tests.sh: copy-instructions.ts did not produce non-empty {dst}",
                    file=sys.stderr,
                )
                clear_stale()
                sys.exit(1)
            actual_hash = sha256_file(dst)
            if actual_hash != want_hash:
                print(
                    f"✗ run_mcp_unit_tests.sh: copied file mismatch for {dst} (src={want_hash} dst={actual_hash})",
                    file=sys.stderr,
                )
                clear_stale()
                sys.exit(1)

        fd, tmp_name = tempfile.mkstemp(prefix=".prep.stamp.", dir=str(lock_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tf:
                tf.write(expected_key + "\n")
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_name, stamp_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    finally:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
PY

# 3. Execute Vitest via enact's recorder wrapper with `globalSetup: []` (lock released).
exec "${repo}/.enact/vitest/vitest.sh" run \
    --config "${repo}/.enact/vitest/mcp.noglobal.config.mts" \
    --project unit \
    --testTimeout=30000 \
    "$@"

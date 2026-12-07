#!/usr/bin/env bash
# Non-blocking parallel boot-surface shadow measurement helper (Step 2c: 065-opus / 074-sol / 083-sol / 092-sol).
# Modes:
#   --check-only : evaluate single-product Python eligibility (checking both old & new rename paths)
#                  before `uv sync` and write eligibility.json.
#   --confirm    : Step 3 equality-only boot-surface confirmation producer (`gate_boot_surface.rs`).
#                  Dumps `HEAD^1` and `HEAD` in the locked Python environment and writes the
#                  provenance-bound `BootSurfaceConfirmationArtifact` JSON (schema_version=1) to
#                  `$ENACT_BOOT_SURFACE_CONFIRMATION_OUT`. Fails closed on any dump error.
#   (default)    : run compact head boot-surface dump (~608 KiB gzipped) and ALWAYS emit report.json
#                  (including nonzero exit code, tree/parent provenance, and raw+gzip sha256 digests).
set -euo pipefail

SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="${BOOT_SURFACE_SHADOW_OUT:-.enact/state/boot-surface-shadow}"
BASE_REF="${BOOT_SURFACE_BASE_REF:-}"
FORCE="${BOOT_SURFACE_SHADOW_FORCE:-0}"
CHECK_ONLY=0
CONFIRM_MODE=0
if [ "${1:-}" = "--check-only" ]; then
    CHECK_ONLY=1
elif [ "${1:-}" = "--confirm" ]; then
    CONFIRM_MODE=1
fi

if [ "$CONFIRM_MODE" = "1" ]; then
    CONFIRM_OUT="${ENACT_BOOT_SURFACE_CONFIRMATION_OUT:?ENACT_BOOT_SURFACE_CONFIRMATION_OUT must be set}"
    mkdir -p "$(dirname "$CONFIRM_OUT")" "$OUT_DIR"
    export PYTHONHASHSEED=0
    export PYTHONDONTWRITEBYTECODE=1

    # Provision Python venv when not already present (e.g. fresh confirmation job checkout).
    if [ ! -x ".venv/bin/python" ] && [ -z "${ENACT_BOOT_SURFACE_DUMPER_BIN:-}" ]; then
        if [ -f "$SCRIPTS_DIR/setup.sh" ]; then
            bash "$SCRIPTS_DIR/setup.sh" backend
        else
            uv sync --frozen --dev --no-install-package pytest-split
        fi
    fi

    PY_RUNNER="${ENACT_BOOT_SURFACE_DUMPER_BIN:-$PWD/.venv/bin/python}"
    if [ ! -x "$PY_RUNNER" ]; then
        PY_RUNNER="$(command -v python3)"
    fi
    DUMPER_SCRIPT="${ENACT_BOOT_SURFACE_DUMPER_SCRIPT:-$SCRIPTS_DIR/boot_surface_dump.py}"

    CONFIRM_TMP="$(mktemp -d "${TMPDIR:-/tmp}/enact-boot-confirm.XXXXXX")"
    BASE_WT="$CONFIRM_TMP/base-wt"
    cleanup_confirm() {
        if [ -d "$BASE_WT" ]; then
            git worktree remove --force "$BASE_WT" >/dev/null 2>&1 || true
        fi
        rm -rf "$CONFIRM_TMP" || true
    }
    trap cleanup_confirm EXIT

    HEAD_COMPACT="$CONFIRM_TMP/head.compact.json"
    HEAD_META="$CONFIRM_TMP/head.compact.meta.json"
    BASE_COMPACT="$CONFIRM_TMP/base.compact.json"
    BASE_META="$CONFIRM_TMP/base.compact.meta.json"

    "$PY_RUNNER" "$DUMPER_SCRIPT" --compact-hashes --out "$HEAD_COMPACT" --meta "$HEAD_META"
    git worktree add --detach --quiet "$BASE_WT" 'HEAD^1'
    (cd "$BASE_WT" && "$PY_RUNNER" "$DUMPER_SCRIPT" --compact-hashes --out "$BASE_COMPACT" --meta "$BASE_META")

    python3 - "$BASE_COMPACT" "$BASE_META" "$HEAD_COMPACT" "$HEAD_META" "$CONFIRM_OUT" <<'PYEOF'
import hashlib, json, os, subprocess, sys
from pathlib import Path

base_compact_p, base_meta_p, head_compact_p, head_meta_p, out_p = (Path(a) for a in sys.argv[1:6])

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def git_out(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()

base_meta = json.loads(base_meta_p.read_text(encoding="utf-8")) if base_meta_p.is_file() else {}
head_meta = json.loads(head_meta_p.read_text(encoding="utf-8")) if head_meta_p.is_file() else {}
if base_meta.get("errors") or head_meta.get("errors"):
    raise SystemExit(f"boot-surface dump reported errors: base={base_meta.get('errors')} head={head_meta.get('errors')}")

base_digest = f"sha256:{sha256_file(base_compact_p)}"
head_digest = f"sha256:{sha256_file(head_compact_p)}"
equal = base_digest == head_digest

base_per = base_meta.get("per_surface_sha256") or {}
head_per = head_meta.get("per_surface_sha256") or {}
changed_surfaces = sorted(
    k for k in (set(base_per) | set(head_per)) if base_per.get(k) != head_per.get(k)
)
if not equal and not changed_surfaces:
    changed_surfaces = ["boot_surface"]

parents_parts = git_out("rev-list", "--parents", "-n", "1", "HEAD").split()
tested_parents = parents_parts[1:] if len(parents_parts) > 1 else []
base_tree_sha = os.environ.get("ENACT_BOOT_SURFACE_BASE_TREE_SHA") or git_out("rev-parse", "HEAD^1^{tree}")
tested_tree_sha = os.environ.get("ENACT_BOOT_SURFACE_TESTED_TREE_SHA") or git_out("rev-parse", "HEAD^{tree}")

locked_env_digest = os.environ.get("ENACT_BOOT_SURFACE_LOCKED_ENV_DIGEST", "").strip()
if not locked_env_digest:
    locked_env_file = Path(os.environ.get("ENACT_BOOT_SURFACE_LOCKED_ENV_FILE", "enve.lock"))
    if not locked_env_file.is_file():
        raise SystemExit(f"locked env file not found: {locked_env_file}")
    locked_env_digest = f"sha256:{sha256_file(locked_env_file)}"

payload = {
    "schema_version": 1,
    "run_id": int(os.environ["ENACT_BOOT_SURFACE_RUN_ID"]),
    "run_attempt": int(os.environ.get("ENACT_BOOT_SURFACE_RUN_ATTEMPT", "1")),
    "provenance": {
        "protected_base_tree_sha": base_tree_sha,
        "tested_merge_tree_sha": tested_tree_sha,
        "tested_parents": tested_parents,
        "dumper_schema_version": os.environ["ENACT_BOOT_SURFACE_DUMPER_SCHEMA_VERSION"],
        "locked_env_digest": locked_env_digest,
        "fixture_profile": os.environ["ENACT_BOOT_SURFACE_FIXTURE_PROFILE"],
    },
    "base_digest": base_digest,
    "head_digest": head_digest,
    "equal": equal,
    "changed_surfaces": changed_surfaces,
}
tmp = out_p.with_name(f".{out_p.name}.tmp.{os.getpid()}")
tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
tmp.replace(out_p)
print(
    f"BOOT_SURFACE_CONFIRMATION equal={str(equal).lower()} "
    f"base={base_digest[:19]} head={head_digest[:19]} changed={changed_surfaces}"
)
PYEOF
    exit 0
fi

mkdir -p "$OUT_DIR"

# 1. Single-product Python PR eligibility check (065-opus Option 2 + 092-sol rename check)
ELIGIBILITY_JSON="$OUT_DIR/eligibility.json"
python3 - "$BASE_REF" "$FORCE" "$ELIGIBILITY_JSON" << 'PYEOF'
import json, subprocess, sys
from pathlib import Path

base_ref, force_str, out_path = sys.argv[1], sys.argv[2], Path(sys.argv[3])
touched_paths: list[str] = []
if base_ref:
    res = subprocess.run(
        ["git", "diff", "--name-status", "-M", f"{base_ref}...HEAD"],
        capture_output=True, text=True, check=False,
    )
    if res.returncode != 0:
        # Shallow depth-2 merge checkout fallback if base_ref drifted from HEAD^1 on a re-run.
        has_second_parent = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD^2"],
            capture_output=True, text=True, check=False,
        ).returncode == 0
        if has_second_parent:
            res = subprocess.run(
                ["git", "diff", "--name-status", "-M", "HEAD^1", "HEAD"],
                capture_output=True, text=True, check=False,
            )
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            status = parts[0]
            # For renames/copies (R*, C*), check BOTH old and new paths (092-sol)
            if (status.startswith("R") or status.startswith("C")) and len(parts) >= 3:
                touched_paths.extend([parts[1].strip(), parts[2].strip()])
            elif len(parts) >= 2:
                touched_paths.append(parts[1].strip())

products = set()
non_product_files = []
for f in touched_paths:
    segs = f.split("/")
    if len(segs) >= 3 and segs[0] == "products" and f.endswith(".py"):
        products.add(segs[1])
    else:
        non_product_files.append(f)

eligible = (len(products) == 1 and len(non_product_files) == 0 and len(touched_paths) > 0)
forced = force_str in ("1", "true", "yes")
run_dump = eligible or forced
payload = {
    "eligible_single_product_python": eligible,
    "forced": forced,
    "run_dump": run_dump,
    "product": next(iter(products)) if len(products) == 1 else None,
    "products_touched": sorted(products),
    "non_product_files": non_product_files[:20],
    "touched_path_count": len(touched_paths),
}
out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps(payload, sort_keys=True))
PYEOF

RUN_DUMP="$(python3 -c 'import json, sys; print("1" if json.load(open(sys.argv[1]))["run_dump"] else "0")' "$ELIGIBILITY_JSON")"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "run_dump=$RUN_DUMP" >> "$GITHUB_OUTPUT"
fi

if [ "$CHECK_ONLY" = "1" ]; then
    exit 0
fi

if [ "$RUN_DUMP" != "1" ]; then
    echo "boot-surface-shadow: skipped (PR is not single-product Python; required CI unchanged)"
    exit 0
fi

# 2. Run compact head boot-surface dump (always emit report.json even on nonzero exit per 092-sol)
COMPACT_OUT="$OUT_DIR/head.compact.json"
META_OUT="$OUT_DIR/head.compact.meta.json"
GZ_OUT="$OUT_DIR/head.compact.json.gz"
DUMP_LOG="$OUT_DIR/dump.stderr.log"

export PYTHONHASHSEED=0
export PYTHONDONTWRITEBYTECODE=1

T0="$(python3 -c 'import time; print(f"{time.time():.3f}")')"
set +e
if [ -x ".venv/bin/python" ]; then
    .venv/bin/python "$SCRIPTS_DIR/boot_surface_dump.py" --compact-hashes --out "$COMPACT_OUT" --meta "$META_OUT" 2>"$DUMP_LOG"
    DUMP_RC=$?
else
    python3 "$SCRIPTS_DIR/boot_surface_dump.py" --compact-hashes --out "$COMPACT_OUT" --meta "$META_OUT" 2>"$DUMP_LOG"
    DUMP_RC=$?
fi
set -e
T1="$(python3 -c 'import time; print(f"{time.time():.3f}")')"

if [ -f "$COMPACT_OUT" ]; then
    gzip -6 -c "$COMPACT_OUT" > "$GZ_OUT"
fi

# 3. Always emit structured shadow report with provenance, profile, timings, and raw+gzip sha256
python3 - "$ELIGIBILITY_JSON" "$META_OUT" "$COMPACT_OUT" "$GZ_OUT" "$T0" "$T1" "$DUMP_RC" "$BASE_REF" "$OUT_DIR/report.json" << 'PYEOF'
import hashlib, json, os, platform, subprocess, sys
from pathlib import Path

elig = json.loads(Path(sys.argv[1]).read_text())
meta_path = Path(sys.argv[2])
compact_path = Path(sys.argv[3])
gz_path = Path(sys.argv[4])
t0, t1 = float(sys.argv[5]), float(sys.argv[6])
dump_rc = int(sys.argv[7])
base_ref = sys.argv[8] or None
out_path = Path(sys.argv[9])

def git_out(*args: str) -> str | None:
    res = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None

def sha256_file(p: Path) -> str | None:
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

parents_line = git_out("rev-list", "--parents", "-n", "1", "HEAD") or ""
parents_parts = parents_line.split()
head_sha = parents_parts[0] if parents_parts else git_out("rev-parse", "HEAD")
parents = parents_parts[1:] if len(parents_parts) > 1 else []
tested_tree_sha = git_out("rev-parse", "HEAD^{tree}")

meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
compact = json.loads(compact_path.read_text()) if compact_path.is_file() else {}
urls_surf = compact.get("surfaces", {}).get("urls", {})
gz_bytes = gz_path.stat().st_size if gz_path.is_file() else 0
status = "ok" if (dump_rc == 0 and not meta.get("errors") and compact_path.is_file()) else "incomplete_or_error"

report = {
    "schema_version": 2,
    "mode": "decision_only_shadow",
    "status": status,
    "dump_exit_code": dump_rc,
    "required_ci_unchanged": True,
    "provenance": {
        "head_sha": head_sha,
        "tested_tree_sha": tested_tree_sha,
        "parents": parents,
        "protected_base_sha": base_ref,
    },
    "profile": {
        "python": meta.get("python") or platform.python_version(),
        "os": platform.system(),
        "arch": platform.machine(),
        "settings_module": os.environ.get("DJANGO_SETTINGS_MODULE", "posthog.settings"),
    },
    "eligibility": elig,
    "timings": {
        "pr_updated_to_step_start_s_estimate": float(os.environ.get("BOOT_SHADOW_PR_UPDATED_DELTA_S", "-1")),
        "checkout_s": float(os.environ.get("BOOT_SHADOW_CHECKOUT_S", "-1")),
        "uv_sync_s": float(os.environ.get("BOOT_SHADOW_UV_SYNC_S", "-1")),
        "compact_head_dump_wall_s": round(t1 - t0, 3),
        "dump_phases": meta.get("timings", {}),
    },
    "peak_rss_mib": meta.get("peak_rss_mib"),
    "sizes": {
        "compact_uncompressed_bytes": meta.get("bytes"),
        "compact_gzip_bytes": gz_bytes,
    },
    "digests": {
        "compact_raw_sha256": sha256_file(compact_path),
        "compact_gzip_sha256": sha256_file(gz_path),
        "per_surface_sha256": meta.get("per_surface_sha256", {}),
        "urls_canonical_keys_digest": urls_surf.get("canonical_keys_digest"),
        "urls_ordered_resolution_digest": urls_surf.get("ordered_resolution_digest"),
    },
    "errors": meta.get("errors", {}),
}
out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(
    f"BOOT_SURFACE_SHADOW_REPORT status={status} rc={dump_rc} dump={report['timings']['compact_head_dump_wall_s']}s "
    f"rss={report['peak_rss_mib']}MiB gz={gz_bytes}B "
    f"urls_keys={str(urls_surf.get('canonical_keys_digest'))[:12]} "
    f"urls_order={str(urls_surf.get('ordered_resolution_digest'))[:12]}"
)
PYEOF

exit "$DUMP_RC"

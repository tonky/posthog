#!/usr/bin/env bash
# Stage pre-built Rust binaries for live PostHog suites (e2e, mcp_integration) without
# sourcing live_posthog.sh's service-runtime helpers in `services: false` build jobs.

# <command...> in rust/ with rust_ci_env.sh's build settings: the Rust jobs sharing its target
# dir build with them.
live_in_rust() { (set -euo pipefail; source showcase/scripts/rust_ci_env.sh && cd rust && "$@"); }

live_stage_rust() { # <stage_dir> <package[:bin]...>
    (
        set -euo pipefail
        if [ "$#" -lt 2 ]; then
            echo "live_stage_rust: usage: live_stage_rust <stage_dir> <package[:bin]...>" >&2
            exit 1
        fi
        stage_dir="$1"
        shift
        specs=("$@")
        args=()
        seen_pkgs=" "
        built_args=()
        selected_roots=()
        spec="" pkg="" bin=""
        root=""
        profile=""
        src_bin=""
        tmp_dir=""
        staged=0

        # Fail closed: remove any stale manifest or target binaries before building so a
        # subsequent error can never leave a poisoned stage behind. Preserve sibling
        # subdirectories such as hogvm-ts-dist/.
        rm -f "$stage_dir/built-from.json"
        for spec in "${specs[@]}"; do
            pkg="${spec%%:*}"
            bin="${spec#*:}"
            rm -f "$stage_dir/$bin"
            case "$seen_pkgs" in
                *" $pkg "*) ;;
                *) seen_pkgs+="$pkg "; args+=(-p "$pkg") ;;
            esac
        done

        tmp_dir="$(mktemp -d)"
        cleanup() {
            rm -rf "$tmp_dir"
            if [ "$staged" -ne 1 ]; then
                rm -f "$stage_dir/built-from.json"
                for spec in "${specs[@]}"; do
                    rm -f "$stage_dir/${spec#*:}"
                done
            fi
        }
        trap cleanup EXIT

        profile="$(live_in_rust rust_no_assertions)"
        [ -n "$profile" ] || { echo "live_stage_rust: rust_no_assertions returned empty profile path" >&2; exit 1; }
        build=(env -u REDIS_URL cargo build "${args[@]}" --config "$profile")
        live_in_rust "${build[@]}"

        src_bin="$(live_in_rust cargo metadata --no-deps --format-version 1 | jq -r .target_directory)/debug"
        [ -n "$src_bin" ] && [ "$src_bin" != "null/debug" ] || {
            echo "live_stage_rust: failed to resolve cargo target_directory" >&2
            exit 1
        }

        live_in_rust "${build[@]}" --message-format json >"$tmp_dir/artifacts.jsonl"
        (cd rust && cargo metadata --format-version 1 >"$tmp_dir/metadata.json")
        for spec in "${specs[@]}"; do
            pkg="${spec%%:*}"
            bin="${spec#*:}"
            root="$(jq -r --arg p "$pkg" --arg b "$bin" '.workspace_members as $members | .packages[]
                | select(.name == $p and (.id | IN($members[]))) | .targets[]
                | select(.name == $b and (.kind | index("bin"))) | .src_path' "$tmp_dir/metadata.json")"
            [ -n "$root" ] || { echo "live_stage_rust: $pkg builds no binary named $bin" >&2; exit 1; }
            built_args+=(--built-from "$root")
            selected_roots+=("$root")
        done

        repo_root="$PWD"
        if [ -L rust ]; then
            repo_root="$(dirname "$(realpath rust)")"
        fi
        printf '{"shared":{"files":[],"recorders":[]},"targets":{}}\n' >"$tmp_dir/seed.json"
        mkdir -p "$tmp_dir/out"
        python3 .enact/recorders/rust_footprint.py --repo "$repo_root" --artifacts "$tmp_dir/artifacts.jsonl" \
            --metadata "$tmp_dir/metadata.json" --recorder "rust_footprint.py/3" --out "$tmp_dir/out" \
            "${built_args[@]}" "$tmp_dir/seed.json"

        # Verify evidence boundary before publishing: every selected binary root must appear
        # as a built binary artifact in artifacts.jsonl AND be represented with resolved inputs
        # in the generated manifest (cargo-footprint can otherwise exit 0 with an empty seed).
        python3 - "$PWD" "$tmp_dir/artifacts.jsonl" "$tmp_dir/out/seed.json" "rust_footprint.py/3" "${selected_roots[@]}" <<'PY'
import json
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
repo_candidates = [repo]
rust_dir = Path(sys.argv[1]) / "rust"
if rust_dir.is_symlink():
    rust_parent = rust_dir.resolve().parent
    if rust_parent not in repo_candidates:
        repo_candidates.append(rust_parent)
artifacts_path = Path(sys.argv[2])
manifest_path = Path(sys.argv[3])
expected_recorder = sys.argv[4]
raw_roots = sys.argv[5:]

def to_rel(path_str: str) -> str:
    p = Path(path_str)
    if not p.is_absolute():
        return p.as_posix()
    rp = p.resolve()
    for base in repo_candidates:
        try:
            return rp.relative_to(base).as_posix()
        except ValueError:
            pass
    return rp.relative_to(repo).as_posix()

expected_roots = [to_rel(r) for r in raw_roots]

artifact_roots: set[str] = set()
for line in artifacts_path.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    if msg.get("reason") != "compiler-artifact":
        continue
    if (msg.get("profile") or {}).get("test", False):
        continue
    target = msg.get("target") or {}
    kinds = target.get("kind") or []
    exe = msg.get("executable")
    src_path = target.get("src_path")
    if "bin" in kinds and isinstance(exe, str) and exe and isinstance(src_path, str) and src_path:
        try:
            artifact_roots.add(to_rel(src_path))
        except ValueError:
            pass

missing_artifacts = [r for r in expected_roots if r not in artifact_roots]
if missing_artifacts:
    sys.stderr.write(
        "live_stage_rust: cargo artifacts missing built binary record(s) for: "
        + ", ".join(missing_artifacts)
        + "\n"
    )
    sys.exit(1)

if not manifest_path.is_file() or manifest_path.stat().st_size == 0:
    sys.stderr.write(f"live_stage_rust: footprint manifest missing or empty: {manifest_path}\n")
    sys.exit(1)

try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except json.JSONDecodeError as exc:
    sys.stderr.write(f"live_stage_rust: footprint manifest invalid JSON: {exc}\n")
    sys.exit(1)

shared = manifest.get("shared") if isinstance(manifest, dict) else None
if not isinstance(shared, dict):
    sys.stderr.write("live_stage_rust: footprint manifest missing 'shared' object\n")
    sys.exit(1)

recorders = shared.get("recorders")
if not isinstance(recorders, list) or expected_recorder not in recorders:
    sys.stderr.write(
        f"live_stage_rust: footprint manifest missing recorder {expected_recorder!r} in shared.recorders\n"
    )
    sys.exit(1)

files = shared.get("files")
if not isinstance(files, list) or not files:
    sys.stderr.write("live_stage_rust: footprint manifest has empty shared.files (unresolved inputs)\n")
    sys.exit(1)

file_set = {f for f in files if isinstance(f, str)}
missing_manifest = [r for r in expected_roots if r not in file_set]
if missing_manifest:
    sys.stderr.write(
        "live_stage_rust: footprint manifest shared.files missing binary root(s): "
        + ", ".join(missing_manifest)
        + "\n"
    )
    sys.exit(1)
PY

        mkdir -p "$stage_dir"
        for spec in "${specs[@]}"; do
            bin="${spec#*:}"
            if [ ! -f "$src_bin/$bin" ] || [ ! -s "$src_bin/$bin" ]; then
                echo "live_stage_rust: expected built binary missing or empty: $src_bin/$bin" >&2
                exit 1
            fi
            cp -f "$src_bin/$bin" "$stage_dir/$bin"
            chmod +x "$stage_dir/$bin"
            # Strip remaining symbol tables ONLY from the staged artifact copies (never mutating
            # $src_bin in CARGO_TARGET_DIR) to shrink the ~141 MiB e2e_build artifact downloaded
            # by every E2E shard.
            if command -v strip >/dev/null 2>&1; then
                strip --strip-unneeded "$stage_dir/$bin" 2>/dev/null || strip "$stage_dir/$bin" 2>/dev/null || true
            fi
        done
        if [ ! -f "$tmp_dir/out/seed.json" ] || [ ! -s "$tmp_dir/out/seed.json" ]; then
            echo "live_stage_rust: footprint manifest missing or empty: $tmp_dir/out/seed.json" >&2
            exit 1
        fi
        cp -f "$tmp_dir/out/seed.json" "$stage_dir/built-from.json"

        # Final fail-closed validation of all staged outputs before exiting 0.
        for spec in "${specs[@]}"; do
            bin="${spec#*:}"
            if [ ! -f "$stage_dir/$bin" ] || [ ! -s "$stage_dir/$bin" ] || [ ! -x "$stage_dir/$bin" ]; then
                echo "live_stage_rust: staged binary invalid (missing, empty, or not executable): $stage_dir/$bin" >&2
                exit 1
            fi
        done
        if [ ! -f "$stage_dir/built-from.json" ] || [ ! -s "$stage_dir/built-from.json" ]; then
            echo "live_stage_rust: staged built-from.json missing or empty: $stage_dir/built-from.json" >&2
            exit 1
        fi

        staged=1
    )
}

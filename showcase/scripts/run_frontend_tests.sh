#!/usr/bin/env bash
# Runs @posthog/frontend Jest tests, tracing each requested target individually when
# recording (`ENACT_FOOTPRINT_DIR` on Linux) using `jest-attribution.cjs` for skip tracking.
# Passes target lists via a Jest `--filter` module reading `$ENACT_JEST_TARGETS_FILE` and
# invokes Jest directly (without `pnpm --filter exec`) so large shards never hit `ARG_MAX`
# or echo hundreds of paths on failure.
set -euo pipefail
orig_cwd="$PWD"
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
repo="$PWD"
frontend_dir="$repo/frontend"

resolve_from_orig() {
    local p="$1"
    if [[ -n "$p" && "$p" != /* ]]; then
        echo "$orig_cwd/$p"
    else
        echo "$p"
    fi
}

resolve_target_rel() {
    local t="$1"
    if [[ "$t" == /* ]]; then
        realpath -ms --relative-to="$repo" "$t"
    elif [ -e "$repo/$t" ]; then
        realpath -ms --relative-to="$repo" "$repo/$t"
    else
        realpath -ms --relative-to="$repo" "$orig_cwd/$t"
    fi
}

[ -z "${ENACT_FOOTPRINT_DIR:-}" ] || ENACT_FOOTPRINT_DIR="$(resolve_from_orig "$ENACT_FOOTPRINT_DIR")"
[ -z "${ENACT_RECORDERS_DIR:-}" ] || ENACT_RECORDERS_DIR="$(resolve_from_orig "$ENACT_RECORDERS_DIR")"
[ -z "${ENACT_FOOTPRINT_TARGETS:-}" ] || ENACT_FOOTPRINT_TARGETS="$(resolve_from_orig "$ENACT_FOOTPRINT_TARGETS")"
if [ -n "${ENACT_EXE:-}" ] && [[ "$ENACT_EXE" == */* ]]; then
    ENACT_EXE="$(resolve_from_orig "$ENACT_EXE")"
fi

read_targets_file() {
    local file="$1"
    if [[ "$file" != /* && ! -f "$file" && -f "$orig_cwd/$file" ]]; then
        file="$orig_cwd/$file"
    fi
    if [ ! -f "$file" ]; then
        echo "✗ run_frontend_tests.sh: targets file not found: $file" >&2
        exit 1
    fi
    targets=()
    while IFS= read -r target || [ -n "$target" ]; do
        if [[ "$target" =~ [^[:space:]] ]]; then targets+=("$target"); fi
    done < "$file"
}

if [ "$#" -eq 1 ] && [[ "$1" == @* ]]; then
    targets_file="${1#@}"
    shift
    if [ -n "$targets_file" ]; then
        read_targets_file "$targets_file"
        set -- ${targets[@]+"${targets[@]}"}
    fi
elif [ "$#" -eq 0 ] && [ -n "${ENACT_TARGETS_FILE:-}" ] && [ -f "$ENACT_TARGETS_FILE" ]; then
    read_targets_file "$ENACT_TARGETS_FILE"
    set -- ${targets[@]+"${targets[@]}"}
fi

jest_path="$frontend_dir/node_modules/.bin:$repo/node_modules/.bin:$PATH"
# Invoking jest.js directly (so we can pass `node --stack-size=2048`) bypasses pnpm's
# `.bin/jest` shell shim, which normally exports `NODE_PATH` for cross-workspace imports
# (`products/*/frontend/**/*.test.tsx` importing `@testing-library/jest-dom` etc. from
# `frontend/node_modules`). Export the same `NODE_PATH` explicitly.
export NODE_PATH="$frontend_dir/node_modules:$repo/node_modules/.pnpm/node_modules:$repo/node_modules${NODE_PATH:+:$NODE_PATH}"
if [ -f "$frontend_dir/node_modules/jest/bin/jest.js" ]; then
    jest_cmd=(node --stack-size=2048 "$frontend_dir/node_modules/jest/bin/jest.js")
elif [ -f "$repo/node_modules/jest/bin/jest.js" ]; then
    jest_cmd=(node --stack-size=2048 "$repo/node_modules/jest/bin/jest.js")
elif [ -x "$frontend_dir/node_modules/.bin/jest" ]; then
    jest_cmd=("$frontend_dir/node_modules/.bin/jest")
elif [ -x "$repo/node_modules/.bin/jest" ]; then
    jest_cmd=("$repo/node_modules/.bin/jest")
else
    jest_cmd=(jest)
fi

tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/enact-frontend-jest.XXXXXX")
cleanup_tmp() {
    [ -n "$tmp_dir" ] && rm -rf "$tmp_dir" || true
}
trap cleanup_tmp EXIT

clean_attempt_reporter="$repo/showcase/scripts/jest_clean_attempt_reporter.cjs"
attempt_report_dir="$tmp_dir/attempt-reports"
mkdir -p "$attempt_report_dir"
expected_invocations=0
attempt_reports=()
base_reporters=(--reporters=default)
if [ -n "${JEST_JUNIT_OUTPUT_DIR:-}" ]; then
    base_reporters+=(--reporters=jest-junit)
fi
if [ -f "$clean_attempt_reporter" ]; then
    base_reporters+=("--reporters=$clean_attempt_reporter")
fi
emit_clean_attempt_marker_if_verified() {
    if [ "$status" -ne 0 ] || [ "$expected_invocations" -le 0 ]; then
        return 0
    fi
    if [ ! -f "$clean_attempt_reporter" ] || ! command -v node >/dev/null 2>&1; then
        return 0
    fi
    node "$clean_attempt_reporter" --aggregate "$expected_invocations" "${attempt_reports[@]}" || true
}

jest_filter_js=""
jest_targets_list=""
prepare_jest_filter() {
    jest_filter_js="$tmp_dir/jest-target-filter.cjs"
    if [ ! -f "$jest_filter_js" ]; then
        cat > "$jest_filter_js" <<'EOF'
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const repoRaw = process.env.ENACT_JEST_REPO_ROOT || process.cwd();
let repo = repoRaw;
try { repo = fs.realpathSync(repoRaw); } catch {}
const raw = fs.readFileSync(process.env.ENACT_JEST_TARGETS_FILE, 'utf8');
const wantedFiles = new Map();
const wantedDirs = [];
const missing = [];
for (const line of raw.split(/\r?\n/)) {
  const trimmed = line.trim();
  if (!trimmed) continue;
  const abs = path.isAbsolute(trimmed) ? trimmed : path.resolve(repo, trimmed);
  if (!fs.existsSync(abs)) {
    missing.push(trimmed);
    continue;
  }
  let real = abs;
  try { real = fs.realpathSync(abs); } catch {}
  let isDir = false;
  try { isDir = fs.statSync(real).isDirectory(); } catch {}
  if (isDir) {
    const p1 = abs.endsWith(path.sep) ? abs : abs + path.sep;
    const p2 = real.endsWith(path.sep) ? real : real + path.sep;
    wantedDirs.push({ label: trimmed, prefixes: p1 === p2 ? [p1] : [p1, p2] });
  } else {
    wantedFiles.set(abs, trimmed);
    wantedFiles.set(real, trimmed);
  }
}
if (missing.length > 0) {
  throw new Error(`ENACT_JEST_TARGETS_FILE contains missing target(s): ${missing.join(', ')}`);
}
module.exports = async (testPaths) => {
  const allLabels = new Set([...wantedFiles.values(), ...wantedDirs.map((d) => d.label)]);
  const matchedLabels = new Set();
  const matchedPaths = new Set();
  if (wantedDirs.length > 0) {
    // Canonicalize every candidate when any directory target is requested so symlinked
    // siblings and mixed file+directory labels are all evaluated accurately.
    for (const p of testPaths) {
      let real = p;
      try { real = fs.realpathSync(p); } catch {}
      if (wantedFiles.has(p)) {
        matchedLabels.add(wantedFiles.get(p));
        matchedPaths.add(p);
      }
      if (wantedFiles.has(real)) {
        matchedLabels.add(wantedFiles.get(real));
        matchedPaths.add(p);
      }
      for (const dir of wantedDirs) {
        if (dir.prefixes.some((d) => p.startsWith(d) || real.startsWith(d))) {
          matchedLabels.add(dir.label);
          matchedPaths.add(p);
        }
      }
    }
  } else {
    // Pass 1 (file-only fast path): match plain strings without calling fs.realpathSync
    // so recording a test does not open/stat every unrelated test discovered by Jest.
    for (const p of testPaths) {
      if (wantedFiles.has(p)) {
        matchedLabels.add(wantedFiles.get(p));
        matchedPaths.add(p);
      }
    }
    // Pass 2: fall back to fs.realpathSync only if a wanted target is still unmatched.
    if (matchedLabels.size < allLabels.size) {
      for (const p of testPaths) {
        let real = p;
        try { real = fs.realpathSync(p); } catch {}
        if (wantedFiles.has(real)) {
          matchedLabels.add(wantedFiles.get(real));
          matchedPaths.add(p);
        }
      }
    }
  }
  const unmatched = [];
  for (const label of allLabels) {
    if (!matchedLabels.has(label)) unmatched.push(label);
  }
  if (unmatched.length > 0) {
    throw new Error(`ENACT_JEST_TARGETS_FILE target(s) matched no Jest test suite: ${unmatched.join(', ')}`);
  }
  const filtered = testPaths
    .filter((p) => matchedPaths.has(p))
    .map((test) => ({ test }));
  return { filtered };
};
EOF
    fi
    jest_targets_list="$tmp_dir/targets.txt"
    : > "$jest_targets_list"
    local t
    for t in "$@"; do
        if [[ "$t" == /* ]]; then
            printf '%s\n' "$t" >> "$jest_targets_list"
        elif [ -e "$repo/$t" ]; then
            printf '%s\n' "$repo/$t" >> "$jest_targets_list"
        elif [ -e "$orig_cwd/$t" ]; then
            printf '%s\n' "$orig_cwd/$t" >> "$jest_targets_list"
        else
            printf '%s\n' "$t" >> "$jest_targets_list"
        fi
    done
}

# Exclude upstream date-bomb tests at the pinned commit:
# - evaluationBackfillsLogic: subtracts 7 days across US fall-back DST transition.
# - broadcastNotSent: hardcodes runCreatedAt='2026-11-12T15:49:00Z' vs 30-day SEND_RETENTION_DAYS (expired 2026-12-12).
pattern='^(?!(evaluationBackfillsLogic anchors a relative preset on the project timezone$|broadcastNotSent (opens a run that missed |opens a reader who picked |keeps the first view )))'
ignore_dirs='/products/([^/]+/(backend|dags|eval|evals|eval_harness|skills|opensearch|scout|stats|fixtures|management|observability|plan|adr|agent|scripts)|desktop|visual_review/cli)(/|$)'
ignore_cache='/([.]turbo|__pycache__)(/|$)'
jest_ignore=(
    "--modulePathIgnorePatterns=$ignore_dirs"
    "--modulePathIgnorePatterns=$ignore_cache"
    "--watchPathIgnorePatterns=$ignore_dirs"
    "--watchPathIgnorePatterns=$ignore_cache"
)
status=0

if [ -n "${ENACT_FOOTPRINT_DIR:-}" ] && [ "${ENACT_FRONTEND_FORCE_TRACE:-$(uname -s)}" = Linux ]; then
    if [ "$#" -eq 0 ]; then
        listed=$(cd "$frontend_dir" && PATH="$jest_path" CI=true "${jest_cmd[@]}" "${jest_ignore[@]}" --listTests) || exit 1
        while IFS= read -r target; do
            [[ "$target" != *.test.* && "$target" != *.spec.* ]] || set -- "$@" "$target"
        done <<< "$listed"
    fi
    reporter="${ENACT_RECORDERS_DIR:?ENACT_RECORDERS_DIR must be set}/js/jest-attribution.cjs"
    marker="${ENACT_RECORDERS_DIR:?ENACT_RECORDERS_DIR must be set}/js/jest-marker.cjs"
    if [ "${ENACT_JEST_BATCHED_MARKER:-0}" = "1" ]; then
        batched=()
        rest=()
        for target in "$@"; do
            test=$(resolve_target_rel "$target")
            if [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ] && ! rg -qxF -- "$test" "$ENACT_FOOTPRINT_TARGETS"; then
                rest+=("$repo/$test")
                continue
            fi
            batched+=("$repo/$test")
        done
        if [ "${#batched[@]}" -gt 0 ]; then
            attr_file="$ENACT_FOOTPRINT_DIR/frontend-batched-attribution.jsonl"
            base_cfg=""
            for candidate in jest.config.ts jest.config.js jest.config.cjs; do
                if [ -f "$frontend_dir/$candidate" ]; then
                    base_cfg="$frontend_dir/$candidate"
                    break
                fi
            done
            if [ -z "$base_cfg" ]; then
                echo "✗ run_frontend_tests.sh: no jest.config.{ts,js,cjs} found in $frontend_dir" >&2
                exit 1
            fi
            wrapper_cfg="$ENACT_FOOTPRINT_DIR/jest-batched-config.cjs"
            cat > "$wrapper_cfg" <<'EOF'
'use strict';
const { loadAndExtendJestConfig } = require(process.env.ENACT_JEST_MARKER);
module.exports = () => loadAndExtendJestConfig(
  process.env.ENACT_JEST_BASE_CONFIG,
  process.env.ENACT_JEST_MARKER,
  process.env.ENACT_JEST_ROOT_DIR,
);
EOF
            prepare_jest_filter "${batched[@]}"
            expected_invocations=$((expected_invocations + 1))
            attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
            attempt_reports+=("$attempt_report")
            echo "🎙️  tracing ${#batched[@]} frontend test(s) in batched marker mode"
            (cd "$frontend_dir" && PATH="$jest_path" CI=true \
                ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
                ENACT_JEST_MARKER="$marker" ENACT_JEST_BASE_CONFIG="$base_cfg" ENACT_JEST_ROOT_DIR="$frontend_dir" \
                ENACT_JEST_REPO_ROOT="$repo" ENACT_JEST_TARGETS_FILE="$jest_targets_list" \
                "${ENACT_EXE:-enact}" trace run --node-functions --outcomes --shared-tmpdir --no-fingerprint \
                --attribution "$attr_file" \
                --reach-file "$ENACT_FOOTPRINT_DIR/frontend-batched.json" -- \
                "${jest_cmd[@]}" "${jest_ignore[@]}" --no-cache --maxWorkers="${ENACT_JEST_RECORD_MAX_WORKERS:-2}" \
                --workerIdleMemoryLimit=1536MB --forceExit \
                "--config=$wrapper_cfg" \
                "--filter=$jest_filter_js" \
                "${base_reporters[@]}" "--reporters=$reporter" \
                --testNamePattern="$pattern" \
                ${ENACT_TEST_VERBOSE:+--verbose}) || status=1
        fi
        if [ "${#rest[@]}" -eq 0 ]; then
            emit_clean_attempt_marker_if_verified
            exit "$status"
        fi
        set -- "${rest[@]}"
    else
        max_auto="${ENACT_MAX_AUTO_TRACE_FILES:-40}"
        budget_sec="${ENACT_AUTO_TRACE_BUDGET_SEC:-25}"
        [[ "$budget_sec" =~ ^[0-9]+$ ]] || budget_sec=25
        n=0
        rest=()
        trace_targets=()
        trace_rels=()
        for target in "$@"; do
            test=$(resolve_target_rel "$target")
            if [ -n "${ENACT_FOOTPRINT_TARGETS:-}" ] && ! rg -qxF -- "$test" "$ENACT_FOOTPRINT_TARGETS"; then
                rest+=("$repo/$test")
                continue
            fi
            trace_targets+=("$target")
            trace_rels+=("$test")
        done
        # Fair deterministic recording order across runs under ENACT_RECORD=auto so the
        # same prefix of unrecorded files does not consume every shard's budget.
        rotation_seed="${ENACT_AUTO_TRACE_ROTATION_SEED:-${GITHUB_RUN_NUMBER:-0}}"
        if [ "${ENACT_RECORD:-}" = "auto" ] && [ "${#trace_targets[@]}" -gt 1 ] \
            && [[ "$rotation_seed" =~ ^[0-9]+$ ]] && [ "$rotation_seed" -gt 0 ]; then
            offset=$((rotation_seed % ${#trace_targets[@]}))
            if [ "$offset" -gt 0 ]; then
                trace_targets=("${trace_targets[@]:$offset}" "${trace_targets[@]:0:$offset}")
                trace_rels=("${trace_rels[@]:$offset}" "${trace_rels[@]:0:$offset}")
            fi
        fi
        trace_start=$SECONDS
        budget_hit=0
        for ((i = 0; i < ${#trace_targets[@]}; i++)); do
            target="${trace_targets[$i]}"
            test="${trace_rels[$i]}"
            if [ "${ENACT_RECORD:-}" = "auto" ]; then
                if [ "$n" -ge "$max_auto" ]; then
                    rest+=("$target")
                    continue
                fi
                if [ "$budget_sec" -gt 0 ]; then
                    elapsed=$((SECONDS - trace_start))
                    if [ "$elapsed" -ge "$budget_sec" ]; then
                        if [ "$budget_hit" -eq 0 ]; then
                            echo "⏱️  auto-trace wall-time budget (${budget_sec}s) reached after ${n} file(s) (${elapsed}s elapsed); running remaining targets in batched Jest pass"
                            budget_hit=1
                        fi
                        rest+=("$target")
                        continue
                    fi
                fi
            fi
            n=$((n + 1))
            expected_invocations=$((expected_invocations + 1))
            attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
            attempt_reports+=("$attempt_report")
            echo "🎙️  tracing $test for enact's reach map"
            (cd "$frontend_dir" && PATH="$jest_path" CI=true \
                ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
                "${ENACT_EXE:-enact}" trace run --node-functions --outcomes --require-skips-report --shared-tmpdir --no-fingerprint \
                --reach-file "$ENACT_FOOTPRINT_DIR/frontend-traced-$n.json" -t "$test" -- \
                "${jest_cmd[@]}" "${jest_ignore[@]}" --runInBand --forceExit \
                "${base_reporters[@]}" "--reporters=$reporter" \
                --testNamePattern="$pattern" \
                ${ENACT_TEST_VERBOSE:+--verbose} "$repo/$test") || status=1
        done
        if [ "${#rest[@]}" -eq 0 ]; then
            emit_clean_attempt_marker_if_verified
            exit "$status"
        fi
        set -- "${rest[@]}"
    fi
fi

# Recycle Jest/jsdom workers at 768MB idle so 3 workers stay <= ~3.9 GiB inside c3m6g containers.
if [ "$#" -gt 0 ]; then
    prepare_jest_filter "$@"
    expected_invocations=$((expected_invocations + 1))
    attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
    attempt_reports+=("$attempt_report")
    (cd "$frontend_dir" && PATH="$jest_path" CI=true \
        ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
        ENACT_JEST_REPO_ROOT="$repo" ENACT_JEST_TARGETS_FILE="$jest_targets_list" \
        "${jest_cmd[@]}" "${jest_ignore[@]}" --maxWorkers=3 --workerIdleMemoryLimit=768MB --forceExit \
        "--filter=$jest_filter_js" \
        "${base_reporters[@]}" \
        --testNamePattern="$pattern" \
        ${ENACT_TEST_VERBOSE:+--verbose}) || { rc=$?; [ "$status" -ne 0 ] || status=$rc; }
else
    expected_invocations=$((expected_invocations + 1))
    attempt_report="$attempt_report_dir/invocation-${expected_invocations}.json"
    attempt_reports+=("$attempt_report")
    (cd "$frontend_dir" && PATH="$jest_path" CI=true \
        ENACT_JEST_ATTEMPT_REPORT="$attempt_report" \
        "${jest_cmd[@]}" "${jest_ignore[@]}" --maxWorkers=3 --workerIdleMemoryLimit=768MB --forceExit \
        "${base_reporters[@]}" \
        --testNamePattern="$pattern" \
        ${ENACT_TEST_VERBOSE:+--verbose}) || { rc=$?; [ "$status" -ne 0 ] || status=$rc; }
fi
emit_clean_attempt_marker_if_verified
exit "$status"

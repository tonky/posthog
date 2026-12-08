#!/usr/bin/env bash
set -euo pipefail

# Scoped & protected-branch Pyrefly 1.5.2 runner for PostHog Python backend.
# Replaces mypy while preserving django-stubs 6.1.2 compatibility and zero
# cross-run typecheck cache dependencies on the PR path.

PYREFLY_VERSION="1.5.2"
CONFIG_FILE="pyrefly.toml"
BASELINE_DIR=".enact/state/pyrefly-baseline"
BASELINE_FILE="${BASELINE_DIR}/baseline.json"
PYREFLY_VENV=".enact/state/pyrefly-venv"

MODE="auto" # auto | seed | pr
SCOPE="all"
ENFORCEMENT="${ENACT_PYREFLY_MODE:-blocking}" # blocking | advisory
RESOLVE_BASE_ONLY=0
CHANGED_FILES=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --seed)
            MODE="seed"
            shift
            ;;
        --advisory)
            ENFORCEMENT="advisory"
            shift
            ;;
        --blocking)
            ENFORCEMENT="blocking"
            shift
            ;;
        --resolve-base-only)
            RESOLVE_BASE_ONLY=1
            shift
            ;;
        --scope)
            SCOPE="${2:-all}"
            shift 2
            ;;
        --)
            shift
            CHANGED_FILES+=("$@")
            break
            ;;
        *)
            CHANGED_FILES+=("$1")
            shift
            ;;
    esac
done

ensure_pyrefly() {
    local stamp="${PYREFLY_VENV}/.version"
    if [[ -x "${PYREFLY_VENV}/bin/pyrefly" && -f "${stamp}" ]] && [[ "$(cat "${stamp}")" == "${PYREFLY_VERSION}" ]]; then
        return 0
    fi
    # Install pinned pyrefly==1.5.2 into an isolated tool venv without mutating
    # PostHog's uv.lock or .venv. Run uv pip install from a neutral temp dir with
    # --no-config so pyproject.toml's exclude-newer cutoff does not filter 1.5.2.
    local py_bin venv_abs
    py_bin="$(command -v python3)"
    mkdir -p "$(dirname "${PYREFLY_VENV}")"
    venv_abs="$(cd "$(dirname "${PYREFLY_VENV}")" && pwd)/$(basename "${PYREFLY_VENV}")"
    showcase/scripts/exclusive.sh pyrefly-venv bash -ec "
        if [[ -x '${venv_abs}/bin/pyrefly' && -f '${venv_abs}/.version' ]] && [[ \"\$(cat '${venv_abs}/.version')\" == '${PYREFLY_VERSION}' ]]; then
            exit 0
        fi
        rm -rf '${venv_abs}'
        uv venv --python '${py_bin}' '${venv_abs}'
        (cd /tmp && uv pip install --no-config --python '${venv_abs}/bin/python' 'pyrefly==${PYREFLY_VERSION}')
        printf '%s\n' '${PYREFLY_VERSION}' > '${venv_abs}/.version'
    "
}

extract_event_base_sha() {
    local event_path="${GITHUB_EVENT_PATH:-}"
    if [[ -z "${event_path}" || ! -r "${event_path}" ]]; then
        return 0
    fi
    python3 -c '
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
pr = data.get("pull_request")
if isinstance(pr, dict):
    base = pr.get("base")
    if isinstance(base, dict) and isinstance(base.get("sha"), str) and base["sha"].strip():
        print(base["sha"].strip())
        sys.exit(0)
' "${event_path}" 2>/dev/null || true
}

resolve_base_sha() {
    local candidate="${ENACT_BASE_SHA:-}"
    if [[ -z "${candidate}" ]]; then
        candidate="$(extract_event_base_sha)"
    fi
    if [[ -n "${candidate}" ]]; then
        # On cold --depth=1 checkouts the base commit is absent locally; fetch it
        # explicitly by immutable SHA so diff and detached base worktree work identically
        # on hosted cold checkouts and host-mirror checkouts (489-sol #1).
        if ! git cat-file -e "${candidate}^{commit}" 2>/dev/null; then
            echo "run_pyrefly.sh: fetching missing comparison base ${candidate} from origin (--depth=1)" >&2
            git fetch --no-tags --depth=1 origin "${candidate}" >&2 || true
        fi
        if git cat-file -e "${candidate}^{commit}" 2>/dev/null; then
            git merge-base "${candidate}" HEAD 2>/dev/null || git rev-parse "${candidate}^{commit}"
        else
            echo "${candidate}"
        fi
        return 0
    fi
    if [[ -n "${GITHUB_BASE_REF:-}" ]]; then
        local resolved=""
        resolved="$(git merge-base "origin/${GITHUB_BASE_REF}" HEAD 2>/dev/null || git merge-base "${GITHUB_BASE_REF}" HEAD 2>/dev/null || true)"
        if [[ -z "${resolved}" ]]; then
            echo "run_pyrefly.sh: fetching missing base ref ${GITHUB_BASE_REF} from origin (--depth=1)" >&2
            if git fetch --no-tags --depth=1 origin "${GITHUB_BASE_REF}" >&2; then
                resolved="$(git merge-base FETCH_HEAD HEAD 2>/dev/null || git rev-parse --verify "FETCH_HEAD^{commit}" 2>/dev/null || true)"
            fi
        fi
        if [[ -n "${resolved}" ]]; then
            echo "${resolved}"
        fi
        return 0
    fi
    return 0
}

if [[ "${RESOLVE_BASE_ONLY}" == "1" ]]; then
    resolve_base_sha
    exit 0
fi

ensure_pyrefly
PYREFLY_BIN="$(pwd)/${PYREFLY_VENV}/bin/pyrefly"

# Auto-detect protected-branch seed runs (push to default/protected branch or explicit seed).
if [[ "${MODE}" == "auto" ]]; then
    if [[ "${ENACT_SEED_CACHES:-}" == "true" || "${GITHUB_EVENT_NAME:-}" == "push" ]]; then
        MODE="seed"
    else
        MODE="pr"
    fi
fi

if [[ "${MODE}" == "seed" ]]; then
    HEAD_SHA="$(git rev-parse HEAD)"
    mkdir -p "${BASELINE_DIR}"
    echo "run_pyrefly.sh: seeding exact-base baseline at ${HEAD_SHA} (pyrefly ${PYREFLY_VERSION})" >&2
    # Pyrefly 1.5.2 --update-baseline writes a fresh sorted baseline JSON to a nonexistent
    # path even with 0 diagnostics, and exits 0 (0 errors) or 1 (errors recorded).
    # Write into a fresh nonexistent file inside a private temp dir and verify valid JSON
    # before atomically moving it into place (520-sol).
    SEED_TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pyrefly-seed.XXXXXX")"
    SEED_TMP_BASELINE="${SEED_TMP_DIR}/baseline.json"
    SEED_RC=0
    "${PYREFLY_BIN}" check -c "${CONFIG_FILE}" --progress-bar=no --summary=full \
        --baseline "${SEED_TMP_BASELINE}" --update-baseline --output-format omit-errors || SEED_RC=$?
    if [[ "${SEED_RC}" -ne 0 && "${SEED_RC}" -ne 1 ]]; then
        rm -rf "${SEED_TMP_DIR}"
        echo "run_pyrefly.sh: seed baseline generation failed with exit=${SEED_RC}" >&2
        exit "${SEED_RC}"
    fi
    if [[ ! -s "${SEED_TMP_BASELINE}" ]] || ! python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "${SEED_TMP_BASELINE}" 2>/dev/null; then
        rm -rf "${SEED_TMP_DIR}"
        echo "run_pyrefly.sh: seed baseline file missing or invalid JSON after exit=${SEED_RC}" >&2
        exit 2
    fi
    mv -f "${SEED_TMP_BASELINE}" "${BASELINE_FILE}"
    rm -rf "${SEED_TMP_DIR}"
    python3 showcase/scripts/pyrefly_scope.py write-meta \
        --config "${CONFIG_FILE}" \
        --baseline-dir "${BASELINE_DIR}" \
        --base-sha "${HEAD_SHA}" \
        --pyrefly-version "${PYREFLY_VERSION}" >/dev/null
    echo "run_pyrefly.sh: wrote ${BASELINE_FILE} + meta.json for ${HEAD_SHA}" >&2
    exit 0
fi

HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
BASE_SHA="$(resolve_base_sha)"
emit_verdict() {
    local verdict="$1"
    local rc="$2"
    local tmode="${3:-unknown}"
    local cmode="${4:-unknown}"
    echo "pyrefly_verdict=${verdict} rc=${rc} scope=${SCOPE} target_mode=${tmode} comparison=${cmode} enforcement=${ENFORCEMENT} base_sha=${BASE_SHA:-unset} head_sha=${HEAD_SHA}" >&2
}
if [[ -n "${BASE_SHA}" ]] && ! git cat-file -e "${BASE_SHA}^{commit}" 2>/dev/null; then
    echo "run_pyrefly.sh: comparison base commit ${BASE_SHA} is unavailable locally and could not be fetched from origin" >&2
    emit_verdict "infra_error" "2" "unknown" "missing_base"
    exit 2
fi
PLAN_ARGS=(
    plan
    --config "${CONFIG_FILE}"
    --baseline-dir "${BASELINE_DIR}"
    --pyrefly-version "${PYREFLY_VERSION}"
)
if [[ -n "${BASE_SHA}" ]]; then
    # Always union the authoritative repo diff (even when explicit argv like Dagster's
    # {changed_files} is passed) so deletions, renames, lockfile, and config changes remain visible (489-sol #2).
    PLAN_ARGS+=(--base-sha "${BASE_SHA}" --changed-from-git)
fi
if [[ ${#CHANGED_FILES[@]} -gt 0 ]]; then
    PLAN_ARGS+=("${CHANGED_FILES[@]}")
fi

PLAN_JSON="$(python3 showcase/scripts/pyrefly_scope.py "${PLAN_ARGS[@]}")"
PLAN_MODE="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["mode"])' "${PLAN_JSON}")"
TARGET_MODE="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["target_mode"])' "${PLAN_JSON}")"
PLAN_REASON="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["reason"])' "${PLAN_JSON}")"
COMPARISON_MODE="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("comparison_mode", ""))' "${PLAN_JSON}")"
ENV_CHANGED="$(python3 -c 'import json,sys; print("true" if json.loads(sys.argv[1]).get("env_changed") else "false")' "${PLAN_JSON}")"
ACTIVE_BASELINE="${BASELINE_FILE}"

echo "run_pyrefly.sh: scope=${SCOPE} enforcement=${ENFORCEMENT} mode=${PLAN_MODE} target_mode=${TARGET_MODE} comparison=${COMPARISON_MODE} env_changed=${ENV_CHANGED} reason=${PLAN_REASON}" >&2

if [[ "${PLAN_MODE}" == "noop" ]]; then
    emit_verdict "noop" "0" "${TARGET_MODE}" "${COMPARISON_MODE}"
    exit 0
fi

SCOPED_FILES=()
while IFS= read -r _f; do
    [[ -n "${_f}" ]] && SCOPED_FILES+=("${_f}")
done < <(python3 -c 'import json,sys
for f in json.loads(sys.argv[1])["files"]:
    print(f)
' "${PLAN_JSON}")

# If exact merge-base baseline is missing or stale (commit A != merge-base B),
# NEVER reuse a stale baseline and NEVER generate one from PR HEAD.
# Build an exact baseline at merge-base B in an isolated detached worktree; if B
# is unavailable in git history, fail loudly rather than dumping unbaselined noise.
TMP_WT=""
TMP_BASELINE_DIR=""
TMP_BASELINE=""
cleanup_tmp() {
    if [[ -n "${TMP_WT}" ]]; then
        git worktree remove --force "${TMP_WT}" 2>/dev/null || rm -rf "${TMP_WT}"
    fi
    if [[ -n "${TMP_BASELINE_DIR}" ]]; then
        rm -rf "${TMP_BASELINE_DIR}"
    elif [[ -n "${TMP_BASELINE}" ]]; then
        rm -f "${TMP_BASELINE}"
    fi
}
trap cleanup_tmp EXIT

if [[ "${PLAN_MODE}" == "need_base_baseline" ]]; then
    if [[ -z "${BASE_SHA}" ]] || ! git cat-file -e "${BASE_SHA}^{commit}" 2>/dev/null; then
        echo "run_pyrefly.sh: exact merge-base baseline unavailable (${PLAN_REASON}; base_sha=${BASE_SHA:-unset})" >&2
        emit_verdict "infra_error" "2" "${TARGET_MODE}" "missing_base"
        exit 2
    fi
    TMP_WT="$(mktemp -d "${TMPDIR:-/tmp}/pyrefly-base-wt.XXXXXX")"
    TMP_BASELINE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pyrefly-base-baseline.XXXXXX")"
    TMP_BASELINE="${TMP_BASELINE_DIR}/baseline.json"
    echo "run_pyrefly.sh: building exact merge-base baseline at ${BASE_SHA} in detached worktree (comparison=${COMPARISON_MODE})" >&2
    git worktree add --detach --quiet "${TMP_WT}" "${BASE_SHA}"
    if [[ "${ENV_CHANGED}" == "true" ]]; then
        # When lockfile/manifest changed, NEVER evaluate the base worktree under the
        # candidate .venv (that hides dependency stub regressions as false passes; 003-sol).
        # Provision or bind an isolated base venv, or fail closed with baseline_env_unavailable.
        if [[ -n "${ENACT_PYREFLY_BASE_VENV:-}" ]]; then
            if [[ ! -d "${ENACT_PYREFLY_BASE_VENV}" ]] || [[ ! -x "${ENACT_PYREFLY_BASE_VENV}/bin/python" && ! -x "${ENACT_PYREFLY_BASE_VENV}/bin/python3" ]]; then
                echo "run_pyrefly.sh: ENACT_PYREFLY_BASE_VENV='${ENACT_PYREFLY_BASE_VENV}' is invalid (missing executable bin/python)" >&2
                emit_verdict "infra_error" "2" "${TARGET_MODE}" "baseline_env_unavailable"
                exit 2
            fi
            BASE_VENV_ABS="$(cd "${ENACT_PYREFLY_BASE_VENV}" && pwd)"
            ln -s "${BASE_VENV_ABS}" "${TMP_WT}/.venv"
            echo "run_pyrefly.sh: using explicit base venv ${BASE_VENV_ABS} for changed-lock baseline at ${BASE_SHA}" >&2
        elif command -v uv >/dev/null 2>&1 && [[ -f "${TMP_WT}/pyproject.toml" && -f "${TMP_WT}/uv.lock" ]]; then
            BASE_PY_BIN="$(command -v python3)"
            UV_SYNC_ARGS=(sync --frozen --dev --python "${BASE_PY_BIN}")
            if grep -q 'name = "pytest-split"' "${TMP_WT}/uv.lock" 2>/dev/null; then
                UV_SYNC_ARGS+=(--no-install-package pytest-split)
            fi
            echo "run_pyrefly.sh: provisioning isolated base venv in ${TMP_WT}/.venv via uv sync for ${BASE_SHA}" >&2
            if ! (cd "${TMP_WT}" && env -u VIRTUAL_ENV UV_PROJECT_ENVIRONMENT="${TMP_WT}/.venv" uv "${UV_SYNC_ARGS[@]}" >&2) \
                || [[ ! -x "${TMP_WT}/.venv/bin/python" && ! -x "${TMP_WT}/.venv/bin/python3" ]]; then
                echo "run_pyrefly.sh: failed to provision isolated base environment for changed-lock comparison; refusing candidate-venv fallback" >&2
                emit_verdict "infra_error" "2" "${TARGET_MODE}" "baseline_env_unavailable"
                exit 2
            fi
        else
            echo "run_pyrefly.sh: cannot provision isolated base environment for changed-lock comparison (set ENACT_PYREFLY_BASE_VENV or provide a syncable base pyproject.toml + uv.lock); refusing candidate-venv fallback" >&2
            emit_verdict "infra_error" "2" "${TARGET_MODE}" "baseline_env_unavailable"
            exit 2
        fi
    else
        ln -s "$(pwd)/.venv" "${TMP_WT}/.venv"
    fi
    # Preserve BASE_SHA's own pyrefly.toml when it exists so config tightening in a PR
    # is never silently suppressed by comparing base under candidate config (489-sol #3).
    # Only stage candidate config on initial bootstrap PRs where BASE_SHA predates pyrefly.toml.
    if [[ ! -f "${TMP_WT}/${CONFIG_FILE}" ]]; then
        echo "run_pyrefly.sh: bootstrap comparison — base ${BASE_SHA} lacks ${CONFIG_FILE}; staging candidate ${CONFIG_FILE}" >&2
        cp -f "${CONFIG_FILE}" "${TMP_WT}/${CONFIG_FILE}"
    fi
    BASE_GEN_RC=0
    if [[ "${TARGET_MODE}" == "scoped" && ${#SCOPED_FILES[@]} -gt 0 ]]; then
        BASE_SCOPED=()
        for f in "${SCOPED_FILES[@]}"; do
            if [[ -f "${TMP_WT}/${f}" ]]; then
                BASE_SCOPED+=("${f}")
            fi
        done
        if [[ ${#BASE_SCOPED[@]} -gt 0 ]]; then
            (cd "${TMP_WT}" && "${PYREFLY_BIN}" check -c "${CONFIG_FILE}" --force-exclude --progress-bar=no \
                --baseline "${TMP_BASELINE}" --update-baseline --output-format omit-errors "${BASE_SCOPED[@]}") || BASE_GEN_RC=$?
        else
            # Explicitly known scoped case with zero base files (all changed files are newly added).
            printf '{"min_severity": "error", "errors": []}\n' > "${TMP_BASELINE}"
        fi
    else
        (cd "${TMP_WT}" && "${PYREFLY_BIN}" check -c "${CONFIG_FILE}" --progress-bar=no \
            --baseline "${TMP_BASELINE}" --update-baseline --output-format omit-errors) || BASE_GEN_RC=$?
    fi
    if [[ "${BASE_GEN_RC}" -ne 0 && "${BASE_GEN_RC}" -ne 1 ]]; then
        echo "run_pyrefly.sh: base baseline generation failed with exit=${BASE_GEN_RC}" >&2
        emit_verdict "infra_error" "${BASE_GEN_RC}" "${TARGET_MODE}" "${COMPARISON_MODE}"
        exit "${BASE_GEN_RC}"
    fi
    if [[ ! -s "${TMP_BASELINE}" ]] || ! python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "${TMP_BASELINE}" 2>/dev/null; then
        echo "run_pyrefly.sh: base baseline file missing or invalid JSON after exit=${BASE_GEN_RC}" >&2
        emit_verdict "infra_error" "2" "${TARGET_MODE}" "${COMPARISON_MODE}"
        exit 2
    fi
    ACTIVE_BASELINE="${TMP_BASELINE}"
fi

START_TS="$(date +%s)"
PYREFLY_RC=0
if [[ "${TARGET_MODE}" == "scoped" && ${#SCOPED_FILES[@]} -gt 0 ]]; then
    echo "run_pyrefly.sh: checking ${#SCOPED_FILES[@]} scoped file(s)" >&2
    "${PYREFLY_BIN}" check -c "${CONFIG_FILE}" --force-exclude --progress-bar=no --summary=full \
        --baseline "${ACTIVE_BASELINE}" "${SCOPED_FILES[@]}" || PYREFLY_RC=$?
else
    echo "run_pyrefly.sh: running full project check" >&2
    "${PYREFLY_BIN}" check -c "${CONFIG_FILE}" --progress-bar=no --summary=full \
        --baseline "${ACTIVE_BASELINE}" || PYREFLY_RC=$?
fi
ELAPSED_S="$(( $(date +%s) - START_TS ))"
echo "run_pyrefly.sh: pyrefly exit=${PYREFLY_RC} elapsed=${ELAPSED_S}s scope=${SCOPE} target_mode=${TARGET_MODE} comparison=${COMPARISON_MODE} enforcement=${ENFORCEMENT}" >&2

if [[ "${PYREFLY_RC}" -eq 0 ]]; then
    emit_verdict "pass" "0" "${TARGET_MODE}" "${COMPARISON_MODE}"
    exit 0
fi

# Pyrefly 1.5.2 exit codes: 1 = type errors found; 3 = infra error; 4 = required-version
# mismatch; 101 = Rust panic; 128+ = signal. Advisory mode ONLY converts rc=1 (type errors)
# to exit 0; all other non-zero exit codes remain fatal so crashes/infra errors are never
# masked or counted as clean passes (498-opus, 499-sol).
if [[ "${PYREFLY_RC}" -eq 1 ]]; then
    if [[ "${ENFORCEMENT}" == "advisory" ]]; then
        echo "run_pyrefly.sh: ADVISORY mode (ENACT_PYREFLY_MODE=advisory) — non-blocking pass despite pyrefly type errors (rc=1) until mirror false-red rate is measured (490-opus #2)" >&2
        emit_verdict "would_fail" "1" "${TARGET_MODE}" "${COMPARISON_MODE}"
        exit 0
    fi
    emit_verdict "fail" "1" "${TARGET_MODE}" "${COMPARISON_MODE}"
    exit 1
fi

emit_verdict "infra_error" "${PYREFLY_RC}" "${TARGET_MODE}" "${COMPARISON_MODE}"
exit "${PYREFLY_RC}"

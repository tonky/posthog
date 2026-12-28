#!/usr/bin/env bash
set -euo pipefail
case "${1:-frontend}" in
    frontend)
        pnpm --filter=@posthog/frontend... install --frozen-lockfile
        bin/turbo --filter=@posthog/frontend prepare
        pnpm --filter=@posthog/frontend build:products
        pnpm --filter=@posthog/frontend exec jest --version
        ;;
    backend|backend-e2e)
        # Standalone Python sub-projects (e.g. services/stripe-mock) manage their own uv.lock/.venv
        # and their sparse cone does not include posthog/settings; skip installing the 569-package root Django .venv.
        if [ ! -d "posthog/settings" ] && [ -f "services/stripe-mock/uv.lock" ]; then
            echo "setup.sh: skipping root uv sync for standalone Python sub-project (no posthog/settings)" >&2
            exit 0
        fi
        # The environment's interpreter, by path: uv's own discovery prefers a uv-managed
        # Python (~/.local/share/uv/python) and downloads one when none fits requires-python.
        # Bytecode compiled once here for `backend` (pytest runs set PYTHONDONTWRITEBYTECODE);
        # `backend-e2e` skips `--dev`, Python `playwright`, and `--compile-bytecode` for a
        # slimmer, faster E2E / live-server venv (`python-venv-e2e-seed`).
        SETUP_MODE="$1"
        PY_BIN="$(command -v python3)"
        VENV_CACHE=""
        CACHE_VENV_WRITE=0
        if [ "$SETUP_MODE" = "backend-e2e" ]; then
            VENV_CACHE_PREFIX="venv-e2e-v1-"
            # Keep Python `playwright` (used by Temporal image_exporter in trends.spec.ts),
            # while dropping `--dev` (~106 packages) and `--compile-bytecode` (~45K .pyc files).
            UV_SYNC_WARM_FLAGS=(--frozen --no-dev)
            UV_SYNC_COLD_FLAGS=(--frozen --no-dev)
        else
            VENV_CACHE_PREFIX="venv-v3-"
            UV_SYNC_WARM_FLAGS=(--frozen --dev --no-install-package pytest-split)
            UV_SYNC_COLD_FLAGS=(--frozen --dev --no-install-package pytest-split)
        fi
        PY_SKIP_DISTS_FILE=".enact/state/py-wheelhouse/.skipped-dists.txt"
        if [ -s "$PY_SKIP_DISTS_FILE" ]; then
            while IFS= read -r _skip_dist; do
                [ -n "$_skip_dist" ] || continue
                UV_SYNC_WARM_FLAGS+=(--no-install-package "$_skip_dist")
                UV_SYNC_COLD_FLAGS+=(--no-install-package "$_skip_dist")
            done < "$PY_SKIP_DISTS_FILE"
        fi
        prune_venv_cache() {
            mkdir -p "$UV_CACHE_DIR/locks" 2>/dev/null || true
            "$PY_BIN" - "$UV_CACHE_DIR" "$VENV_CACHE_PREFIX" "${VENV_CACHE:-}" <<'PY' 2>/dev/null || true
import fcntl, os, re, shutil, sys
from pathlib import Path

cache_dir = Path(sys.argv[1])
prefix = sys.argv[2]
keep_self = os.path.basename(sys.argv[3]) if sys.argv[3] else ""
locks_dir = cache_dir / "locks"
locks_dir.mkdir(parents=True, exist_ok=True)
legacy_re = re.compile(r"^venv-[0-9a-f]{16}$")


def try_remove_locked(name, expected_id, recheck_newest):
    lock_path = locks_dir / f"{name}.lock"
    try:
        lf = open(lock_path, "a+")
    except OSError:
        return
    try:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        target = cache_dir / name
        try:
            st = target.stat()
        except OSError:
            return
        if (st.st_dev, st.st_ino) != expected_id:
            return
        if recheck_newest:
            newest_five = {n for _, n, _ in list_entries()[:5]}
            if name in newest_five:
                return
        shutil.rmtree(target, ignore_errors=True)
    finally:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lf.close()


def list_entries():
    out = []
    for p in cache_dir.iterdir():
        if not p.name.startswith(prefix) or not p.is_dir() or p.is_symlink():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        out.append((st.st_mtime_ns, p.name, (st.st_dev, st.st_ino)))
    out.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return out


# Clean exact legacy `venv-<16-hex>` entries (never matching `venv-e2e-v1-*`).
for p in list(cache_dir.iterdir()):
    if p.is_symlink() or not p.is_dir():
        continue
    if not legacy_re.match(p.name) or p.name == keep_self:
        continue
    try:
        st = p.stat()
    except OSError:
        continue
    try_remove_locked(p.name, (st.st_dev, st.st_ino), recheck_newest=False)

initial = list_entries()
if len(initial) <= 5:
    sys.exit(0)

for _mtime, name, expected_id in initial[5:]:
    if name == keep_self:
        continue
    try_remove_locked(name, expected_id, recheck_newest=True)
PY
        }
        if [ -n "${UV_CACHE_DIR:-}" ] && { [ "${GITHUB_ACTIONS:-}" != "true" ] || [ -n "${ENACT_HOST_CACHE:-}" ]; }; then
            VENV_KEY="$({ printf '%s\n%s\n' "$SETUP_MODE" "$PY_BIN"; sha256sum uv.lock pyproject.toml 2>/dev/null || shasum -a 256 uv.lock pyproject.toml; if [ -s "$PY_SKIP_DISTS_FILE" ]; then sha256sum "$PY_SKIP_DISTS_FILE" 2>/dev/null || shasum -a 256 "$PY_SKIP_DISTS_FILE"; fi; } | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-16)"
            VENV_CACHE="${UV_CACHE_DIR}/${VENV_CACHE_PREFIX}${VENV_KEY}"
            CACHE_VENV_WRITE=1
            UV_WORK_BASE="${ENACT_UV_WORK_DIR:-$UV_CACHE_DIR/work}"
            mkdir -p "$UV_WORK_BASE"
            prune_venv_cache
            # On managed workers (`ENACT_HOST_CACHE`), lease-aware `cache-gc.sh` + entrypoint
            # own `uv/work/venv.*` cleanup; when `ENACT_UV_WORK_DIR` is set, the caller owns
            # its private scratch dir. Never blind-sweep active leased venvs on startup.
            if [ -z "${ENACT_HOST_CACHE:-}" ] && [ -z "${ENACT_UV_WORK_DIR:-}" ]; then
                find "$UV_CACHE_DIR/work" -mindepth 1 -maxdepth 1 -mmin +120 -type d \
                    -exec sh -c 'for d do [ -f "$d/.gha-job-lease" ] || rm -rf "$d"; done' _ {} + 2>/dev/null || true
            fi
        fi
        clone_tree() {
            rm -rf "$2"
            if [ "${RUNNER_ENVIRONMENT:-}" = "github-hosted" ] && [ -z "${ENACT_HOST_CACHE:-}" ]; then
                cp -a --reflink=always "$1" "$2" 2>/dev/null \
                    || { rm -rf "$2"; cp -al "$1" "$2" 2>/dev/null; } \
                    || { rm -rf "$2"; cp -a "$1" "$2"; }
            else
                cp -a --reflink=auto "$1" "$2" 2>/dev/null \
                    || { rm -rf "$2"; cp -a "$1" "$2"; }
            fi
        }
        restore_venv_seed() {
            rm -rf "$2"
            if [ "${RUNNER_ENVIRONMENT:-}" = "github-hosted" ] && [ -z "${ENACT_HOST_CACHE:-}" ] && [ -z "${ENACT_PYTHON_VENV_SEED_EXPORT:-}" ]; then
                mv "$1" "$2" 2>/dev/null && return 0
            fi
            clone_tree "$1" "$2"
        }
        write_venv_lease() {
            # Only managed CI workers (`ENACT_HOST_CACHE` + `GITHUB_ACTIONS=true`) have
            # entrypoint/cache-gc lease cleanup; unmanaged local runs rely on bounded `-mmin +120` expiry.
            if [ "${GITHUB_ACTIONS:-}" = "true" ] && [ -n "${ENACT_HOST_CACHE:-}" ]; then
                local lease_id="${GHA_JOB_LEASE_ID:-${HOSTNAME:-}}"
                [ -n "$lease_id" ] && printf 'container=%s\n' "$lease_id" > "$1/.gha-job-lease" 2>/dev/null || true
            fi
        }
        relink_venv_python() {
            local venv_dir="$1"
            if [ -d "$venv_dir/bin" ]; then
                ln -sfn "$PY_BIN" "$venv_dir/bin/python" 2>/dev/null || true
                ln -sfn "$PY_BIN" "$venv_dir/bin/python3" 2>/dev/null || true
                local py_major_minor
                py_major_minor="$("$PY_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
                [ -n "$py_major_minor" ] && ln -sfn "$PY_BIN" "$venv_dir/bin/python${py_major_minor}" 2>/dev/null || true
                # Rewrite hardcoded producer paths in cloned activate scripts on fresh inodes
                # so callers sourcing bin/activate (e.g. bin/hogli) resolve this consumer venv.
                "$PY_BIN" -c '
import os, re, sys
from pathlib import Path
venv_dir = sys.argv[1]
bin_dir = Path(venv_dir) / "bin"
patterns = {
    "activate": re.compile(r"^(VIRTUAL_ENV=)([\x27\"])/[^\x27\"]*\2", re.M),
    "activate.csh": re.compile(r"^(setenv VIRTUAL_ENV )([\x27\"])/[^\x27\"]*\2", re.M),
    "activate.fish": re.compile(r"^(set -gx VIRTUAL_ENV )([\x27\"])/[^\x27\"]*\2", re.M),
    "activate.nu": re.compile(r"^(\s*let virtual_env = )([\x27\"])/[^\x27\"]*\2", re.M),
    "activate_this.py": re.compile(r"^(base = )([\x27\"])/[^\x27\"]*\2", re.M),
}
for name, pat in patterns.items():
    p = bin_dir / name
    if not p.is_file() or p.is_symlink():
        continue
    text = p.read_text(encoding="utf-8", errors="surrogateescape")
    updated, count = pat.subn(lambda m: f"{m.group(1)}{m.group(2)}{venv_dir}{m.group(2)}", text)
    if count:
        tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
        tmp.write_text(updated, encoding="utf-8", errors="surrogateescape")
        os.chmod(tmp, p.stat().st_mode & 0o7777)
        tmp.replace(p)
' "$venv_dir" 2>/dev/null || true
            fi
            if [ -f "$venv_dir/pyvenv.cfg" ]; then
                local py_home
                py_home="$(dirname "$PY_BIN")"
                "$PY_BIN" -c '
import sys
from pathlib import Path
cfg, py_home = Path(sys.argv[1]), sys.argv[2]
lines = cfg.read_text().splitlines()
out = [f"home = {py_home}" if l.startswith("home = ") else l for l in lines]
tmp = cfg.with_suffix(".cfg.tmp")
tmp.write_text("\n".join(out) + "\n")
tmp.replace(cfg)
' "$venv_dir/pyvenv.cfg" "$py_home" 2>/dev/null || true
            fi
        }
        rewrite_venv_shebangs() {
            local venv_dir="$1" target_py="$2"
            "$PY_BIN" -c '
import os, sys
from pathlib import Path
bin_dir, py = Path(sys.argv[1]) / "bin", sys.argv[2]
if bin_dir.is_dir():
    shebang = f"#!{py}\n".encode()
    for p in bin_dir.iterdir():
        if p.name.startswith("python") or not p.is_file() or p.is_symlink():
            continue
        data = p.read_bytes()
        if data.startswith(b"#!") and b"python" in data.split(b"\n", 1)[0]:
            rest = data.split(b"\n", 1)[1] if b"\n" in data else b""
            tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
            tmp.write_bytes(shebang + rest)
            os.chmod(tmp, p.stat().st_mode & 0o7777)
            tmp.replace(p)
' "$venv_dir" "$target_py"
        }
        verify_venv_seed_manifest() {
            local seed_dir="$1"
            "$PY_BIN" -c '
import hashlib, json, platform, sys
from pathlib import Path

seed_dir = Path(sys.argv[1])
want_mode = sys.argv[2]
manifest_path = seed_dir / "seed-manifest.json"
venv_cfg = seed_dir / "venv" / "pyvenv.cfg"
if not manifest_path.is_file() or not venv_cfg.is_file():
    print("missing seed-manifest.json or venv/pyvenv.cfg", file=sys.stderr)
    sys.exit(1)
try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"invalid seed-manifest.json: {exc}", file=sys.stderr)
    sys.exit(1)
if not isinstance(manifest, dict) or manifest.get("version") != 1:
    print("unsupported seed manifest version", file=sys.stderr)
    sys.exit(1)

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

got_mode = manifest.get("mode", "backend")
if got_mode != want_mode:
    print(f"seed mode mismatch: got={got_mode!r} want={want_mode!r}", file=sys.stderr)
    sys.exit(1)

expected = {
    "os": platform.system().lower(),
    "arch": platform.machine().lower(),
    "python_version": platform.python_version(),
    "python_prefix": sys.base_prefix,
    "uv_lock_sha256": sha256_file(Path("uv.lock")),
    "pyproject_sha256": sha256_file(Path("pyproject.toml")),
}
for field, want in expected.items():
    got = manifest.get(field)
    if got != want:
        print(f"seed {field} mismatch: got={got!r} want={want!r}", file=sys.stderr)
        sys.exit(1)
' "$seed_dir" "$SETUP_MODE"
        }
        write_venv_seed_manifest() {
            local seed_dir="$1"
            "$PY_BIN" -c '
import hashlib, json, os, platform, sys
from pathlib import Path

seed_dir = Path(sys.argv[1])
py_bin = sys.argv[2]
setup_mode = sys.argv[3]

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

payload = {
    "version": 1,
    "mode": setup_mode,
    "os": platform.system().lower(),
    "arch": platform.machine().lower(),
    "python_version": platform.python_version(),
    "python_bin": py_bin,
    "python_prefix": sys.base_prefix,
    "uv_lock_sha256": sha256_file(Path("uv.lock")),
    "pyproject_sha256": sha256_file(Path("pyproject.toml")),
}
out = seed_dir / "seed-manifest.json"
tmp = seed_dir / f".seed-manifest.json.tmp.{os.getpid()}"
tmp.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
tmp.replace(out)
' "$seed_dir" "$PY_BIN" "$SETUP_MODE"
        }
        venv_cache_inode() {
            stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null || true
        }
        run_under_venv_lock() {
            local lock_mode="$1"
            shift
            mkdir -p "$UV_CACHE_DIR/locks" 2>/dev/null || true
            local lock_file="$UV_CACHE_DIR/locks/${VENV_CACHE##*/}.lock"
            local timing_out="${VENV_LOCK_TIMING_OUT:-}"
            "$PY_BIN" -c '
import fcntl, subprocess, sys, time
lock_file, mode, timing_out = sys.argv[1], sys.argv[2], sys.argv[3]
if mode == "sh":
    flag = fcntl.LOCK_SH
elif mode == "ex":
    flag = fcntl.LOCK_EX
else:
    raise ValueError(f"unsupported venv lock mode: {mode!r}")
t0 = time.monotonic()
with open(lock_file, "a+") as f:
    fcntl.flock(f.fileno(), flag)
    t1 = time.monotonic()
    rc = subprocess.call(sys.argv[4:], close_fds=True)
    t2 = time.monotonic()
if timing_out:
    with open(timing_out, "w", encoding="utf-8") as tf:
        tf.write(f"lock_wait_ms={int((t1 - t0) * 1000)}\nclone_ms={int((t2 - t1) * 1000)}\n")
sys.exit(rc)
' "$lock_file" "$lock_mode" "$timing_out" "$@"
        }
        # python-build-standalone records CC=clang in _sysconfigdata; point Linux sdist builds
        # (e.g. pywatchman on cold uv caches) at enve's gcc/g++.
        if [ "$(uname -s)" = Linux ] && [ -z "${CC:-}" ] && command -v gcc >/dev/null 2>&1; then
            export CC=gcc CXX=g++ LDSHARED="gcc -shared" LDCXXSHARED="g++ -shared"
        fi
        RESTORED=0
        CLONED_CACHE_INO=""
        if [ -n "${ENACT_PYTHON_VENV_SEED_DIR:-}" ] && [ ! -e .venv ]; then
            if verify_venv_seed_manifest "$ENACT_PYTHON_VENV_SEED_DIR"; then
                if restore_venv_seed "$ENACT_PYTHON_VENV_SEED_DIR/venv" .venv; then
                    relink_venv_python "$PWD/.venv"
                    rewrite_venv_shebangs "$PWD/.venv" "$PWD/.venv/bin/python3"
                    if uv run --no-sync python -c 'import grpc; from grpc._cython import cygrpc'; then
                        RESTORED=1
                        echo "setup.sh: restored verified python venv seed from $ENACT_PYTHON_VENV_SEED_DIR (skipped uv sync + bytecode compile)" >&2
                    else
                        echo "setup.sh: python venv seed smoke check failed; falling back to uv sync" >&2
                        rm -rf .venv
                    fi
                else
                    echo "setup.sh: python venv seed clone failed; falling back to uv sync" >&2
                    rm -rf .venv
                fi
            else
                echo "setup.sh: python venv seed rejected; falling back to uv sync" >&2
            fi
        fi
        find_relocated_editables() {
            local venv_dir="$1"
            "$PY_BIN" - "$venv_dir" "$PWD" <<'PY' 2>/dev/null || true
import glob, json, os, sys
from urllib.parse import unquote, urlparse

venv_dir, repo_root = sys.argv[1], os.path.realpath(sys.argv[2])
seen = set()
for p in sorted(glob.glob(os.path.join(venv_dir, "lib", "python*", "site-packages", "*.dist-info", "direct_url.json"))):
    try:
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        continue
    if not (isinstance(data.get("dir_info"), dict) and data["dir_info"].get("editable") is True):
        continue
    url = data.get("url") or ""
    parsed = urlparse(url)
    if parsed.scheme != "file":
        continue
    target = os.path.realpath(unquote(parsed.path))
    if target == repo_root or target.startswith(repo_root + os.sep):
        continue
    dist_info = os.path.dirname(p)
    name = ""
    meta = os.path.join(dist_info, "METADATA")
    if os.path.isfile(meta):
        with open(meta, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip()
                    break
                if line.strip() == "":
                    break
    if not name:
        stem = os.path.basename(dist_info)[:-len(".dist-info")]
        name = stem.split("-", 1)[0]
    if name and name not in seen:
        seen.add(name)
        print(name)
PY
        }
        if [ "$RESTORED" -eq 0 ] && [ "$SETUP_MODE" = "backend" ] && [ ! -e .venv ] && [ ! -s "${PY_SKIP_DISTS_FILE:-}" ] && [ -n "${ENACT_WARM_BASE:-}" ] && [ -f "$ENACT_WARM_BASE/repo/.venv/pyvenv.cfg" ] && [ -f "$ENACT_WARM_BASE/base-manifest.json" ]; then
            if "$PY_BIN" - "$ENACT_WARM_BASE/base-manifest.json" <<'PY' 2>/dev/null; then
import hashlib, json, os, platform, sys
manifest = json.load(open(sys.argv[1]))
digests = manifest.get("digests") or {}
for rel in ("uv.lock", "pyproject.toml", ".enact/env/py/enve.lock", "showcase/scripts/setup_python.sh", "showcase/scripts/backend_runtime.py"):
    exp = digests.get(rel)
    if not exp or not os.path.isfile(rel):
        sys.exit(1)
    h = hashlib.sha256()
    with open(rel, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != exp:
        sys.exit(1)
py_meta = manifest.get("python") or {}
if py_meta.get("os") != platform.system().lower() or py_meta.get("arch") != platform.machine() or py_meta.get("base_prefix") != sys.base_prefix:
    sys.exit(1)
PY
                WORK_VENV="$(mktemp -d "${UV_WORK_BASE:-/tmp}/venv.XXXXXX")"
                rm -rf "$WORK_VENV"
                if cp -a --reflink=auto "$ENACT_WARM_BASE/repo/.venv" "$WORK_VENV" 2>/dev/null; then
                    relink_venv_python "$WORK_VENV"
                    write_venv_lease "$WORK_VENV"
                    RELOC_ARGS=()
                    while IFS= read -r _pkg; do
                        [ -n "$_pkg" ] && RELOC_ARGS+=(--reinstall-package "$_pkg")
                    done < <(find_relocated_editables "$WORK_VENV")
                    rewrite_venv_shebangs "$WORK_VENV" "$PWD/.venv/bin/python3"
                    ln -sfn "$WORK_VENV" .venv
                    if uv sync "${UV_SYNC_WARM_FLAGS[@]}" ${RELOC_ARGS[@]+"${RELOC_ARGS[@]}"} --python "$PY_BIN" && uv run --no-sync python -c 'import grpc; from grpc._cython import cygrpc'; then
                        echo "setup.sh: seeded .venv from Btrfs warm-base $ENACT_WARM_BASE/repo/.venv" >&2
                        RESTORED=1
                    else
                        rm -rf "$WORK_VENV" .venv
                    fi
                else
                    rm -rf "$WORK_VENV"
                fi
            fi
        fi
        if [ "$RESTORED" -eq 0 ] && [ -n "$VENV_CACHE" ] && [ ! -e .venv ]; then
            WORK_VENV="$(mktemp -d "$UV_WORK_BASE/venv.XXXXXX")"
            CLONE_OK=0
            CLONE_TIMING="$WORK_VENV.timing"
            if VENV_LOCK_TIMING_OUT="$CLONE_TIMING" run_under_venv_lock sh bash -c '
                set -euo pipefail
                cache="$1"; dest="$2"; ino_file="$3"
                # Reader lock (LOCK_SH): never delete a broken cache here; treat missing
                # pyvenv.cfg as a clean miss and leave cleanup to the exclusive publish block.
                [ -f "$cache/pyvenv.cfg" ] || exit 1
                (stat -c "%d:%i" "$cache" 2>/dev/null || stat -f "%d:%i" "$cache" 2>/dev/null || true) > "$ino_file"
                rm -rf "$dest"
                cp -a --reflink=auto "$cache" "$dest" 2>/dev/null \
                    || { rm -rf "$dest"; cp -a "$cache" "$dest"; }
                touch "$cache" "$dest" 2>/dev/null || true
            ' _ "$VENV_CACHE" "$WORK_VENV" "$WORK_VENV.ino"; then
                CLONE_OK=1
                CLONED_CACHE_INO="$(cat "$WORK_VENV.ino" 2>/dev/null || true)"
            fi
            if [ -f "$CLONE_TIMING" ]; then
                _lock_wait_ms="$(awk -F= '$1=="lock_wait_ms"{print $2}' "$CLONE_TIMING" 2>/dev/null || true)"
                _clone_ms="$(awk -F= '$1=="clone_ms"{print $2}' "$CLONE_TIMING" 2>/dev/null || true)"
                echo "setup.sh: venv cache clone hit=$CLONE_OK lock_mode=sh lock_wait_ms=${_lock_wait_ms:-0} clone_ms=${_clone_ms:-0}" >&2
                rm -f "$CLONE_TIMING"
            fi
            rm -f "$WORK_VENV.ino"
            if [ "$CLONE_OK" -eq 1 ]; then
                relink_venv_python "$WORK_VENV"
                write_venv_lease "$WORK_VENV"
                RELOC_ARGS=()
                while IFS= read -r _pkg; do
                    [ -n "$_pkg" ] && RELOC_ARGS+=(--reinstall-package "$_pkg")
                done < <(find_relocated_editables "$WORK_VENV")
                # Rewrite cloned entrypoint shebangs on fresh inodes (`uv sync` skips rebuilding
                # unchanged third-party scripts such as `bin/pytest`) so they invoke this checkout.
                rewrite_venv_shebangs "$WORK_VENV" "$PWD/.venv/bin/python3"
                ln -sfn "$WORK_VENV" .venv
                if uv sync "${UV_SYNC_WARM_FLAGS[@]}" ${RELOC_ARGS[@]+"${RELOC_ARGS[@]}"} --python "$PY_BIN" && { [ "$SETUP_MODE" != "backend-e2e" ] || { _tm="$(grep -oE '"time-machine[^"]*"' pyproject.toml | tr -d '"' | head -1)"; [ -z "$_tm" ] || uv pip install --python "$PWD/.venv/bin/python3" "$_tm"; }; } && uv run --no-sync python -c 'import grpc; from grpc._cython import cygrpc'; then
                    RESTORED=1
                else
                    # Recheck cache identity under the per-key lock before evicting so a fresh
                    # replacement published by another worker is never deleted.
                    run_under_venv_lock ex bash -c '
                        cache="$1"; expected_ino="$2"
                        cur_ino="$(stat -c "%d:%i" "$cache" 2>/dev/null || stat -f "%d:%i" "$cache" 2>/dev/null || true)"
                        if [ -n "$expected_ino" ] && [ "$cur_ino" = "$expected_ino" ]; then
                            rm -rf "$cache" 2>/dev/null || true
                        fi
                    ' _ "$VENV_CACHE" "$CLONED_CACHE_INO"
                    rm -rf "$WORK_VENV" .venv
                fi
            else
                rm -rf "$WORK_VENV"
            fi
        fi
        if [ "$RESTORED" -eq 0 ]; then
            if [ -n "$VENV_CACHE" ] && [ ! -e .venv ]; then
                WORK_VENV="$(mktemp -d "$UV_WORK_BASE/venv.XXXXXX")"
                # Create the venv BEFORE writing `.gha-job-lease`: uv refuses to initialize
                # `.venv` over a non-empty directory that lacks a Python executable (exit 2).
                uv venv --relocatable --python "$PY_BIN" "$WORK_VENV"
                write_venv_lease "$WORK_VENV"
                ln -sfn "$WORK_VENV" .venv
            fi
            uv sync "${UV_SYNC_COLD_FLAGS[@]}" --python "$PY_BIN"
            if [ "$SETUP_MODE" = "backend-e2e" ]; then
                # posthog/test/playwright_setup_functions.py -> posthog/test/persons.py imports time_machine
                # (declared in [dependency-groups].dev). Install just this 35 KB pinned wheel.
                _tm="$(grep -oE '"time-machine[^"]*"' pyproject.toml | tr -d '"' | head -1 || true)"
                if [ -n "$_tm" ]; then
                    uv pip install --python "$PWD/.venv/bin/python3" "$_tm"
                fi
            fi
            uv run --no-sync python -c 'import grpc; from grpc._cython import cygrpc'
            if [ "$CACHE_VENV_WRITE" -eq 1 ] && [ -n "$VENV_CACHE" ]; then
                TMP_CACHE="$(mktemp -d "$UV_CACHE_DIR/venv-tmp.XXXXXX")"
                SRC_VENV="$(realpath .venv)"
                if clone_tree "$SRC_VENV" "$TMP_CACHE"; then
                    rm -f "$TMP_CACHE/.gha-job-lease"
                    run_under_venv_lock ex bash -c '
                        cache="$1"; staged="$2"
                        if [ -d "$cache" ] && [ ! -f "$cache/pyvenv.cfg" ]; then
                            rm -rf "$cache" 2>/dev/null || true
                        fi
                        if [ ! -f "$cache/pyvenv.cfg" ]; then
                            mv -T "$staged" "$cache" 2>/dev/null || { [ ! -d "$cache" ] && mv "$staged" "$cache" 2>/dev/null; } || rm -rf "$staged"
                        else
                            rm -rf "$staged"
                        fi
                    ' _ "$VENV_CACHE" "$TMP_CACHE"
                else
                    rm -rf "$TMP_CACHE"
                fi
                prune_venv_cache
            fi
        fi
        if [ -n "${ENACT_PYTHON_VENV_SEED_EXPORT:-}" ] && [ -e .venv ]; then
            mkdir -p "$ENACT_PYTHON_VENV_SEED_EXPORT"
            rm -rf "$ENACT_PYTHON_VENV_SEED_EXPORT/venv" "$ENACT_PYTHON_VENV_SEED_EXPORT/seed-manifest.json"
            SRC_VENV="$(realpath .venv)"
            if clone_tree "$SRC_VENV" "$ENACT_PYTHON_VENV_SEED_EXPORT/venv"; then
                rm -f "$ENACT_PYTHON_VENV_SEED_EXPORT/venv/.gha-job-lease"
                # Strip external interpreter symlinks (pointing into /nix/store or enve store)
                # so `cache-pack save --symlinks relative-within-root` packs cleanly;
                # `relink_venv_python` recreates python/python3/pythonX.Y on consumer restore.
                if [ -d "$ENACT_PYTHON_VENV_SEED_EXPORT/venv/bin" ]; then
                    find "$ENACT_PYTHON_VENV_SEED_EXPORT/venv/bin" -maxdepth 1 -type l -name 'python*' -delete 2>/dev/null || true
                fi
                write_venv_seed_manifest "$ENACT_PYTHON_VENV_SEED_EXPORT"
                echo "setup.sh: exported verified python venv seed ($SETUP_MODE) to $ENACT_PYTHON_VENV_SEED_EXPORT" >&2
            fi
        fi
        python3 showcase/scripts/backend_runtime.py record
        ;;
    e2e|playwright)
        pnpm --filter=@posthog/playwright... install --frozen-lockfile
        pnpm --filter=@posthog/playwright exec playwright install chromium
        # e2e:test's builds (build_e2e.sh), each when what it reads changed: built only when
        # frontend/dist/index.html was missing, a build of older sources was tested.
        pnpm --filter=@posthog/frontend... install --frozen-lockfile
        bash showcase/scripts/build_e2e.sh
        STATIC_PRECOMPRESS=0 python3 manage.py collectstatic --noinput --ignore '.enact-*'
        ;;
    all)
        bash showcase/scripts/setup.sh frontend
        bash showcase/scripts/setup.sh backend
        bash showcase/scripts/setup.sh e2e
        ;;
    *) echo 'usage: just setup [frontend|backend|e2e|all]' >&2; exit 64 ;;
esac

#!/usr/bin/env python3
"""Tier 1 + Tier 2 cache wrapper for `kea-typegen write --delete --use-cache`.

Tier 1 (rolling warm): pre-copies cached `*Type.ts` files from `.typegen/` into the
workspace before invoking `kea-typegen write --delete --use-cache`, collapsing the
cold 3-4 round fixpoint loop into a single verification pass on production edits.

Tier 2 (exact input-hash + complete output-manifest fast-path): hashes the inputs of
`tsconfig.kea-typegen.json` (excluding `**/*.{test,spec,stories}.*`, `**/__tests__/**`,
`**/__snapshots__/**`, `**/*.mdx`, `frontend/dist/**` EXCEPT literal entries listed in
`tsconfig.kea-typegen.json`'s `"files"` array) and binds them to an atomic
`.typegen/.output-manifest.json` recording `{input_hash, outputs: {rel_path: sha256}}`.
Fast-path skips `kea-typegen` ONLY when:
  1. `manifest.input_hash == current_hash`,
  2. every manifest output exists in `.typegen/` with exact matching SHA-256, and
  3. no extra/stale `*Type.ts` files exist in `.typegen/` or the working tree.
Any missing, extra, or digest-mismatched file falls through to Tier 1 warm codegen so
`kea-typegen write --delete --use-cache` repairs and rewrites the manifest cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath


CONFIG_FILES = (
    "tsconfig.json",
    "tsconfig.kea-typegen.json",
    ".kearc",
    "package.json",
    "pnpm-lock.yaml",
    "showcase/scripts/run_kea_typegen.py",
)

SCAN_ROOTS = (
    "frontend/src",
    "products",
    "common",
    "packages",
)

EXCLUDED_DIR_PARTS = frozenset({"__tests__", "__snapshots__", "node_modules", "dist"})
TYPE_SCAN_SKIP_DIRS = frozenset({"node_modules", "dist", ".git", ".typegen"})
MANIFEST_NAME = ".output-manifest.json"
MANIFEST_VERSION = 1


def _load_explicit_files(repo: Path) -> frozenset[str]:
    cfg_path = repo / "tsconfig.kea-typegen.json"
    if not cfg_path.is_file():
        return frozenset()
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    files = data.get("files") or []
    return frozenset(str(PurePosixPath(f)) for f in files if isinstance(f, str))


def is_excluded_path(rel_posix: str, explicit_files: frozenset[str]) -> bool:
    if rel_posix in explicit_files:
        return False
    p = PurePosixPath(rel_posix)
    name = p.name
    if name.endswith("Type.ts"):
        return True
    if rel_posix.startswith("frontend/dist/") or rel_posix.startswith("frontend/src/generated/"):
        return True
    if any(part in EXCLUDED_DIR_PARTS for part in p.parts[:-1]):
        return True
    if "/frontend/generated/" in f"/{rel_posix}":
        return True
    if name.endswith(".mdx"):
        return True
    if ".test." in name or ".spec." in name or ".stories." in name:
        return True
    if p.parts and p.parts[0] == "products":
        if len(p.parts) >= 3 and p.parts[2] == "frontend":
            return False
        if len(p.parts) == 3 and p.parts[2] == "manifest.tsx":
            return False
        return True
    return False


def _git_ls_files_stage(repo: Path, paths: list[str]) -> dict[str, str]:
    """Return {posix_path: git_blob_sha} for tracked files under `paths`."""
    existing = [p for p in paths if (repo / p).exists()]
    if not existing:
        return {}
    proc = subprocess.run(
        ["git", "ls-files", "-s", "-z", "--", *existing],
        cwd=repo,
        capture_output=True,
        check=True,
    )
    entries: dict[str, str] = {}
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        meta, _, path_bytes = raw.partition(b"\t")
        if not path_bytes:
            continue
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) >= 2:
            entries[path_bytes.decode("utf-8", errors="surrogateescape")] = parts[1]
    return entries


def _git_dirty_and_untracked(repo: Path, paths: list[str]) -> set[str]:
    """Return tracked-modified and untracked-non-ignored paths under `paths`."""
    existing = [p for p in paths if (repo / p).exists()]
    if not existing:
        return set()
    proc = subprocess.run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all", "--", *existing],
        cwd=repo,
        capture_output=True,
        check=True,
    )
    dirty: set[str] = set()
    tokens = proc.stdout.split(b"\0")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok or len(tok) < 4:
            continue
        code = tok[:2].decode("ascii", errors="replace")
        path = tok[3:].decode("utf-8", errors="surrogateescape")
        dirty.add(path)
        if code[0] in ("R", "C") and i < len(tokens):
            dirty.add(tokens[i].decode("utf-8", errors="surrogateescape"))
            i += 1
    return dirty


def compute_input_hash(repo: Path) -> str:
    explicit_files = _load_explicit_files(repo)
    query_paths = list(dict.fromkeys([*CONFIG_FILES, *SCAN_ROOTS, *sorted(explicit_files)]))
    tracked = _git_ls_files_stage(repo, query_paths)
    dirty = _git_dirty_and_untracked(repo, query_paths)

    h = hashlib.sha256()
    h.update(b"kea-typegen-input-hash-v1\0")

    pkg_json = repo / "frontend/node_modules/kea-typegen/package.json"
    if pkg_json.is_file():
        try:
            ver = json.loads(pkg_json.read_text(encoding="utf-8")).get("version", "")
            h.update(f"kea-typegen@{ver}\0".encode("utf-8"))
        except Exception:
            pass

    all_paths = sorted(set(tracked.keys()) | dirty | set(CONFIG_FILES) | set(explicit_files))
    for rel in all_paths:
        is_config = rel in CONFIG_FILES
        if not is_config and is_excluded_path(rel, explicit_files):
            continue
        full = repo / rel
        if rel in dirty or rel not in tracked:
            if not full.is_file():
                continue
            file_digest = hashlib.sha256(full.read_bytes()).hexdigest()
            h.update(f"F\t{rel}\t{file_digest}\0".encode("utf-8"))
        else:
            h.update(f"G\t{rel}\t{tracked[rel]}\0".encode("utf-8"))

    return h.hexdigest()


def _iter_type_files_under(base: Path, rel_root: Path) -> list[str]:
    """Fast os.walk for `*Type.ts` under `base / rel_root`, pruning heavy dirs."""
    start = base / rel_root
    if not start.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = [d for d in dirnames if d not in TYPE_SCAN_SKIP_DIRS]
        for fname in filenames:
            if fname.endswith("Type.ts"):
                full = Path(dirpath) / fname
                found.append(full.relative_to(base).as_posix())
    return found


def find_workspace_type_files(repo: Path) -> list[str]:
    found: list[str] = []
    for root in SCAN_ROOTS:
        found.extend(_iter_type_files_under(repo, Path(root)))
    return sorted(found)


def find_cache_type_files(cache_dir: Path) -> list[str]:
    if not cache_dir.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(cache_dir):
        dirnames[:] = [d for d in dirnames if d not in TYPE_SCAN_SKIP_DIRS]
        for fname in filenames:
            if fname.endswith("Type.ts"):
                full = Path(dirpath) / fname
                found.append(full.relative_to(cache_dir).as_posix())
    return sorted(found)


def verify_and_load_manifest(
    repo: Path, cache_dir: Path, current_hash: str
) -> tuple[dict[str, bytes] | None, str]:
    """Verify manifest completeness & digests. Returns (verified_bytes_by_rel, reason)."""
    manifest_path = cache_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        return None, "no output manifest"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"invalid manifest JSON ({exc})"

    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return None, "unsupported manifest version"

    cached_hash = data.get("input_hash")
    if not isinstance(cached_hash, str) or cached_hash != current_hash:
        return None, f"hash miss ({str(cached_hash or 'none')[:12]} -> {current_hash[:12]})"

    outputs = data.get("outputs")
    if not isinstance(outputs, dict):
        return None, "invalid manifest outputs"

    expected_paths = set(outputs.keys())
    cached_paths = set(find_cache_type_files(cache_dir))
    missing_in_cache = expected_paths - cached_paths
    if missing_in_cache:
        return None, f"incomplete cache ({len(missing_in_cache)} missing *Type.ts)"
    extra_in_cache = cached_paths - expected_paths
    if extra_in_cache:
        return None, f"extra cached *Type.ts ({len(extra_in_cache)} unexpected)"

    workspace_paths = set(find_workspace_type_files(repo))
    extra_in_workspace = workspace_paths - expected_paths
    if extra_in_workspace:
        return None, f"extra working-tree *Type.ts ({len(extra_in_workspace)} stale)"

    verified: dict[str, bytes] = {}
    for rel, expected_digest in outputs.items():
        if not isinstance(rel, str) or not isinstance(expected_digest, str):
            return None, "malformed manifest entry"
        src = cache_dir / rel
        if not src.is_file():
            return None, f"missing cached file {rel}"
        raw = src.read_bytes()
        actual_digest = hashlib.sha256(raw).hexdigest()
        if actual_digest != expected_digest:
            return None, f"digest mismatch for {rel}"
        verified[rel] = raw

    return verified, "ok"


def restore_from_cache(repo: Path, cache_dir: Path) -> int:
    """Best-effort prewarm: copy cached `*Type.ts` files from `cache_dir` into `repo`."""
    if not cache_dir.is_dir():
        return 0
    restored = 0
    for rel in find_cache_type_files(cache_dir):
        src = cache_dir / rel
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored += 1
    return restored


def sync_cache_and_write_manifest(repo: Path, cache_dir: Path, input_hash: str) -> int:
    """Sync `.typegen/` to the exact workspace `*Type.ts` set and write manifest atomically."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    ws_files = find_workspace_type_files(repo)
    ws_set = set(ws_files)

    # Prune any stale cached `*Type.ts` that no longer exists in the workspace.
    for stale_rel in find_cache_type_files(cache_dir):
        if stale_rel not in ws_set:
            stale_path = cache_dir / stale_rel
            if stale_path.is_file():
                stale_path.unlink()

    outputs: dict[str, str] = {}
    for rel in ws_files:
        src = repo / rel
        raw = src.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        outputs[rel] = digest

        dst = cache_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file() or hashlib.sha256(dst.read_bytes()).hexdigest() != digest:
            dst.write_bytes(raw)

    payload = json.dumps(
        {"version": MANIFEST_VERSION, "input_hash": input_hash, "outputs": outputs},
        sort_keys=True,
    ) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".output-manifest.", suffix=".tmp", dir=cache_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, cache_dir / MANIFEST_NAME)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return len(outputs)


def main() -> int:
    t0 = time.monotonic()
    repo = Path(os.environ.get("KEA_TYPEGEN_REPO", os.getcwd())).resolve()
    cache_dir = Path(os.environ.get("KEA_TYPEGEN_CACHE_DIR", str(repo / ".typegen")))
    if not cache_dir.is_absolute():
        cache_dir = (repo / cache_dir).resolve()
    force = os.environ.get("KEA_TYPEGEN_FORCE", "") not in ("", "0", "false")

    current_hash = compute_input_hash(repo)

    if not force:
        verified, reason = verify_and_load_manifest(repo, cache_dir, current_hash)
        if verified is not None:
            for rel, raw in verified.items():
                dst = repo / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(raw)
            dt = time.monotonic() - t0
            print(
                f"⚡ [kea-typegen] Exact input-hash + output-manifest hit ({current_hash[:12]}): "
                f"verified & restored {len(verified)} *Type.ts files from {cache_dir.name} in {dt:.2f}s "
                f"(skipped kea-typegen)"
            )
            return 0
    else:
        reason = "forced"

    restored = restore_from_cache(repo, cache_dir)
    print(
        f"🔄 [kea-typegen] Running kea-typegen write --delete --use-cache ({reason}; "
        f"pre-restored {restored} *Type.ts files)"
    )

    kea_bin = os.environ.get("KEA_TYPEGEN_BIN", str(repo / "frontend/node_modules/.bin/kea-typegen"))
    before_hash = current_hash
    proc = subprocess.run([kea_bin, "write", "--delete", "--use-cache"], cwd=repo)
    if proc.returncode != 0:
        return proc.returncode

    after_hash = compute_input_hash(repo)
    if after_hash != before_hash:
        # kea-typegen rewrote tracked inline logic file(s); do not bind the pre-rewrite
        # input_hash to a manifest because inline edits live in tracked files, not `.typegen/`.
        manifest_path = cache_dir / MANIFEST_NAME
        if manifest_path.is_file():
            manifest_path.unlink()
        dt = time.monotonic() - t0
        print(
            f"ℹ️  [kea-typegen] Inline logic files were updated by kea-typegen "
            f"({before_hash[:12]} -> {after_hash[:12]}); skipping manifest write ({dt:.2f}s)"
        )
        return 0

    count = sync_cache_and_write_manifest(repo, cache_dir, current_hash)
    dt = time.monotonic() - t0
    print(
        f"✅ [kea-typegen] Updated output manifest ({current_hash[:12]}, {count} *Type.ts files) in {dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

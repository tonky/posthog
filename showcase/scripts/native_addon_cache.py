#!/usr/bin/env python3
"""ABI-keyed verified prebuilt output cache for PostHog Node.js native Rust addons.

Manages verified prebuilt outputs (`index.node` + companion JS/types + manifest) for:
  - hogvm-node             (`rust/common/hogvm/node`)
  - replay-anonymizer-node (`rust/replay-anonymizer-node`)
  - replay-core-v4-node    (`rust/ai-research/replay-core-v4-node`)

On an exact verified hit (matching `os`, `arch`, `node -p process.versions.modules`,
input digest, required outputs, and per-file SHA-256 checksums), restores the prebuilt
files atomically into the package directory and skips Cargo compilation completely.

On any miss (missing entry, ABI mismatch, input digest mismatch, or corrupt/missing
`.node` or companion file), falls back cleanly to Cargo/package compilation and
atomically caches the newly built verified outputs.
"""

from __future__ import annotations

import argparse
import dataclasses
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Iterable

MANIFEST_VERSION = 1
CURRENT_POINTER_NAME = "current"
LEASE_UNTIL_NAME = ".lease-until"
RETIRED_AT_NAME = ".retired_at"
_GEN_NAME_RE = re.compile(r"^gen\.[0-9a-f]{8,}$")
_STALE_GEN_GRACE_SECONDS = 300
_READER_LEASE_SECONDS = 300
IGNORED_DIR_NAMES = frozenset({"target", "node_modules", "dist", ".turbo", "__pycache__", ".git"})
BUILD_ENV_EXACT_KEYS = (
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "CARGO_BUILD_RUSTFLAGS",
    "TURBO_ENV_MODE",
    "NODE_ENV",
)
BUILD_ENV_PREFIXES = ("CARGO_PROFILE_",)
RUSTFLAG_PATH_NORMALIZE_KEYS = frozenset({"RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS"})


@dataclasses.dataclass(frozen=True)
class AddonSpec:
    name: str
    pkg_dir: str
    required_outputs: tuple[str, ...]
    optional_outputs: tuple[str, ...]
    inputs: tuple[str, ...]


ADDONS: dict[str, AddonSpec] = {
    "hogvm-node": AddonSpec(
        name="hogvm-node",
        pkg_dir="rust/common/hogvm/node",
        required_outputs=("index.node",),
        optional_outputs=("index.js", "index.d.ts", "dist"),
        inputs=(
            ".enact/env/nodejs/enve.lock",
            ".enact/env/nodejs-rust/enve.lock",
            ".enact/env/rust/enve.lock",
            "rust/Cargo.toml",
            ".cargo/config*",
            "rust/.cargo/config*",
            "rust/common/.cargo/config*",
            "rust/common/hogvm/.cargo/config*",
            "rust/common/hogvm/node/.cargo/config*",
            "rust-toolchain*",
            "rust/rust-toolchain*",
            "rust/common/hogvm/Cargo.toml",
            "rust/common/hogvm/build.rs",
            "rust/common/hogvm/src",
            "rust/common/hogvm/node/Cargo.toml",
            "rust/common/hogvm/node/Cargo.lock",
            "rust/common/hogvm/node/build.rs",
            "rust/common/hogvm/node/src",
            "rust/common/hogvm/node/package.json",
            "rust/common/hogvm/node/turbo.json",
            "turbo.json",
            "showcase/scripts/native_addon_cache.py",
        ),
    ),
    "replay-anonymizer-node": AddonSpec(
        name="replay-anonymizer-node",
        pkg_dir="rust/replay-anonymizer-node",
        required_outputs=("index.node", "dist/index.js"),
        optional_outputs=("index.js", "index.d.ts", "dist"),
        inputs=(
            ".enact/env/nodejs/enve.lock",
            ".enact/env/nodejs-rust/enve.lock",
            ".enact/env/rust/enve.lock",
            "rust/Cargo.toml",
            "rust/Cargo.lock",
            ".cargo/config*",
            "rust/.cargo/config*",
            "rust-toolchain*",
            "rust/rust-toolchain*",
            "rust/replay-anonymizer/Cargo.toml",
            "rust/replay-anonymizer/src",
            "rust/replay-anonymizer-node/Cargo.toml",
            "rust/replay-anonymizer-node/src",
            "rust/replay-anonymizer-node/package.json",
            "rust/replay-anonymizer-node/tsconfig.json",
            "rust/replay-anonymizer-node/turbo.json",
            "turbo.json",
            "showcase/scripts/native_addon_cache.py",
        ),
    ),
    "replay-core-v4-node": AddonSpec(
        name="replay-core-v4-node",
        pkg_dir="rust/ai-research/replay-core-v4-node",
        required_outputs=("index.node",),
        optional_outputs=("index.js", "index.d.ts", "dist"),
        inputs=(
            ".enact/env/nodejs/enve.lock",
            ".enact/env/nodejs-rust/enve.lock",
            ".enact/env/rust/enve.lock",
            "rust/Cargo.toml",
            "rust/Cargo.lock",
            ".cargo/config*",
            "rust/.cargo/config*",
            "rust-toolchain*",
            "rust/rust-toolchain*",
            "rust/ai-research/replay-core-v4/Cargo.toml",
            "rust/ai-research/replay-core-v4/src",
            "rust/ai-research/replay-core-v4-node/Cargo.toml",
            "rust/ai-research/replay-core-v4-node/src",
            "rust/ai-research/replay-core-v4-node/package.json",
            "rust/ai-research/replay-core-v4-node/tsconfig.json",
            "rust/ai-research/replay-core-v4-node/turbo.json",
            "turbo.json",
            "showcase/scripts/native_addon_cache.py",
        ),
    ),
}


@dataclasses.dataclass(frozen=True)
class AbiIdentity:
    os: str
    arch: str
    node_modules_abi: str

    @property
    def tag(self) -> str:
        return f"{self.os}-{self.arch}-abi{self.node_modules_abi}"


def normalize_arch(raw: str) -> str:
    lower = raw.strip().lower()
    if lower in ("x86_64", "amd64", "x64"):
        return "x86_64"
    if lower in ("aarch64", "arm64"):
        return "aarch64"
    return lower


def detect_abi(env: dict[str, str] | None = None) -> AbiIdentity:
    e = os.environ if env is None else env
    os_name = (e.get("ENACT_NATIVE_ADDON_OS") or platform.system()).strip().lower()
    arch = normalize_arch(e.get("ENACT_NATIVE_ADDON_ARCH") or platform.machine())
    node_abi = (e.get("ENACT_NATIVE_ADDON_NODE_ABI") or "").strip()
    if not node_abi:
        out = subprocess.check_output(
            ["node", "-p", "process.versions.modules"],
            text=True,
            env=e,
        )
        node_abi = out.strip()
    if not node_abi:
        raise RuntimeError("Failed to determine Node.js modules ABI via `node -p process.versions.modules`")
    return AbiIdentity(os=os_name, arch=arch, node_modules_abi=node_abi)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_input_files(repo: Path, patterns: Iterable[str]) -> list[Path]:
    found: set[Path] = set()
    for pattern in patterns:
        if any(ch in pattern for ch in "*?["):
            for match in glob.glob(str(repo / pattern), recursive=True):
                p = Path(match)
                if p.is_file():
                    found.add(p)
        else:
            p = repo / pattern
            if p.is_file():
                found.add(p)
            elif p.is_dir():
                for root, dirs, files in os.walk(p):
                    dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIR_NAMES)
                    for fname in sorted(files):
                        fp = Path(root) / fname
                        if fp.is_file() and not fp.is_symlink():
                            found.add(fp)
    return sorted(found, key=lambda x: x.relative_to(repo).as_posix())


def _checkout_root_candidates(repo: Path, env: dict[str, str]) -> list[str]:
    raw_roots: set[str] = set()
    for p in (repo, repo.resolve()):
        s = str(p).rstrip("/")
        if s:
            raw_roots.add(s)
    pwd = env.get("PWD", "").strip()
    if pwd and os.path.isabs(pwd):
        s = pwd.rstrip("/")
        if s:
            raw_roots.add(s)
        try:
            resolved_pwd = str(Path(pwd).resolve()).rstrip("/")
            if resolved_pwd:
                raw_roots.add(resolved_pwd)
        except OSError:
            pass
    # Replace longer prefixes first to avoid partial matches.
    return sorted(raw_roots, key=len, reverse=True)


def _normalize_checkout_paths(value: str, roots: list[str]) -> str:
    normalized = value
    for root in roots:
        # Match root only at token/path boundaries (start, whitespace, '=', or '\x1f')
        # and followed by end, whitespace, '=', '/', or '\x1f'.
        pattern = re.compile(r"(^|[\s=\x1f])" + re.escape(root) + r"(?=$|[\s=/\x1f])")
        normalized = pattern.sub(r"\1.", normalized)
    return normalized


def collect_build_env(repo: Path, env: dict[str, str] | None = None) -> dict[str, str]:
    """Collect and normalize effective build flags that affect native addon output."""
    e = dict(os.environ) if env is None else env
    roots = _checkout_root_candidates(repo, e)
    result: dict[str, str] = {}

    candidate_keys = set(BUILD_ENV_EXACT_KEYS)
    for k in e:
        if any(k.startswith(prefix) for prefix in BUILD_ENV_PREFIXES):
            candidate_keys.add(k)

    for k in sorted(candidate_keys):
        raw = e.get(k)
        if raw is None:
            continue
        if k == "CARGO_ENCODED_RUSTFLAGS":
            if raw == "":
                continue
            parts = [_normalize_checkout_paths(part, roots) for part in raw.split("\x1f")]
            val = "\x1f".join(parts)
        elif k in RUSTFLAG_PATH_NORMALIZE_KEYS:
            val = " ".join(_normalize_checkout_paths(raw, roots).split())
            if not val:
                continue
        else:
            val = raw.strip()
            if not val:
                continue
        result[k] = val
    return result


def compute_input_digest(
    repo: Path,
    spec: AddonSpec,
    env: dict[str, str] | None = None,
) -> str:
    h = hashlib.sha256()
    h.update(f"addon:{spec.name}\0".encode("utf-8"))
    build_env = collect_build_env(repo, env)
    h.update(b"build_env\0")
    for k, v in build_env.items():
        h.update(f"{k}={v}\0".encode("utf-8"))
    h.update(b"\0")
    for fp in _iter_input_files(repo, spec.inputs):
        rel = fp.relative_to(repo).as_posix()
        st = fp.stat()
        exec_bit = 1 if (st.st_mode & 0o111) else 0
        h.update(f"{rel}\0{exec_bit}\0{st.st_size}\0".encode("utf-8"))
        with fp.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()


def resolve_cache_roots(repo: Path, explicit_cache_dir: Path | None = None) -> list[Path]:
    if explicit_cache_dir is not None:
        return [explicit_cache_dir]
    env_dir = os.environ.get("ENACT_NATIVE_ADDON_CACHE_DIR", "").strip()
    if env_dir:
        return [Path(env_dir)]
    roots: list[Path] = [repo / ".enact" / "state" / "native-addons"]
    host_cache = os.environ.get("ENACT_HOST_CACHE", "").strip().rstrip("/")
    if host_cache:
        host_repo = Path(host_cache) / "repo"
        if host_repo.is_dir() and os.access(host_repo, os.W_OK):
            host_addons = host_repo / "native-addons"
            if host_addons.resolve() != roots[0].resolve():
                roots.append(host_addons)
    return roots


def entry_path(cache_root: Path, spec: AddonSpec, abi: AbiIdentity, input_digest: str) -> Path:
    return cache_root / "v1" / spec.name / abi.tag / input_digest


def resolve_generation_dir(entry_dir: Path) -> Path | None:
    """Resolve the active immutable generation directory for ``entry_dir``.

    Prefers the atomic ``current`` pointer file pointing to an immutable
    ``gen.<hex>`` subdirectory inside ``entry_dir``. Falls back to ``entry_dir``
    itself for legacy flat entries that predate generation pointers.
    """
    pointer = entry_dir / CURRENT_POINTER_NAME
    if pointer.is_file() and not pointer.is_symlink():
        try:
            lines = pointer.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        if len(lines) != 1:
            return None
        gen_name = lines[0].strip()
        if not _GEN_NAME_RE.fullmatch(gen_name):
            return None
        gen_dir = entry_dir / gen_name
        return gen_dir if gen_dir.is_dir() and not gen_dir.is_symlink() else None
    manifest = entry_dir / "manifest.json"
    if manifest.is_file() and not manifest.is_symlink():
        return entry_dir
    return None


def acquire_reader_lease(gen_dir: Path, duration_seconds: float = _READER_LEASE_SECONDS) -> None:
    """Write or extend ``.lease-until`` (Unix epoch) on ``gen_dir`` for GC and pruner coordination."""
    if not gen_dir.is_dir() or gen_dir.is_symlink():
        return
    lease_path = gen_dir / LEASE_UNTIL_NAME
    target_until = int(time.time() + duration_seconds)
    try:
        if lease_path.is_file() and not lease_path.is_symlink():
            existing = int(float(lease_path.read_text(encoding="utf-8").strip()))
            if existing >= target_until:
                return
    except (OSError, ValueError):
        pass
    tmp = gen_dir / f".lease.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(f"{target_until}\n", encoding="utf-8")
        os.replace(tmp, lease_path)
    except OSError:
        tmp.unlink(missing_ok=True)


def has_active_lease(gen_dir: Path, *, now: float | None = None) -> bool:
    """Return True if ``gen_dir`` has an unexpired ``.lease-until`` timestamp."""
    lease_path = gen_dir / LEASE_UNTIL_NAME
    if not lease_path.is_file() or lease_path.is_symlink():
        return False
    try:
        until = float(lease_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    current_time = time.time() if now is None else now
    return until > current_time


def _mark_retired(gen_dir: Path, *, now: float | None = None) -> None:
    """Record retirement timestamp on a superseded generation if not already marked."""
    if not gen_dir.is_dir() or gen_dir.is_symlink():
        return
    retired_path = gen_dir / RETIRED_AT_NAME
    if retired_path.is_file() and not retired_path.is_symlink():
        return
    ts = time.time() if now is None else now
    tmp = gen_dir / f".retired.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(f"{ts:.6f}\n", encoding="utf-8")
        os.replace(tmp, retired_path)
    except OSError:
        tmp.unlink(missing_ok=True)


def _prune_stale_generations(
    entry_dir: Path,
    keep_name: str,
    *,
    grace_seconds: float = _STALE_GEN_GRACE_SECONDS,
) -> None:
    """Best-effort cleanup of retired generation dirs past ``grace_seconds`` with no active lease.

    Counts grace from retirement (``.retired_at``), never from directory creation mtime,
    and respects ``.lease-until`` (shared with ``gha-cache-gc``) so active readers on an
    aged generation are never invalidated by a concurrent publish.
    """
    now = time.time()
    active_names = {keep_name}
    current_gen = resolve_generation_dir(entry_dir)
    if current_gen is not None and current_gen.parent == entry_dir:
        active_names.add(current_gen.name)
    try:
        children = list(entry_dir.iterdir())
    except OSError:
        return
    for child in children:
        name = child.name
        if name in active_names or not _GEN_NAME_RE.fullmatch(name):
            continue
        if not child.is_dir() or child.is_symlink():
            continue
        if has_active_lease(child, now=now):
            continue
        retired_path = child / RETIRED_AT_NAME
        if not retired_path.is_file() or retired_path.is_symlink():
            # First sighting of an un-marked non-current generation: start grace from now.
            _mark_retired(child, now=now)
            continue
        try:
            retired_at = float(retired_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            _mark_retired(child, now=now)
            continue
        if now - retired_at >= grace_seconds:
            shutil.rmtree(child, ignore_errors=True)


def _is_safe_relpath(rel: str) -> bool:
    if not rel or rel.startswith("/") or "\\" in rel:
        return False
    parts = Path(rel).parts
    return bool(parts) and all(part not in ("", ".", "..") for part in parts)


def verify_cache_entry(
    entry_dir: Path,
    spec: AddonSpec,
    abi: AbiIdentity,
    input_digest: str,
    build_env: dict[str, str] | None = None,
) -> tuple[bool, str, dict | None]:
    target_dir = entry_dir
    if (entry_dir / CURRENT_POINTER_NAME).is_file() and not (entry_dir / CURRENT_POINTER_NAME).is_symlink():
        resolved = resolve_generation_dir(entry_dir)
        if resolved is None:
            return False, "invalid_pointer", None
        target_dir = resolved
    manifest_path = target_dir / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return False, "missing_manifest", None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "corrupt_manifest", None
    if not isinstance(manifest, dict):
        return False, "corrupt_manifest", None

    if manifest.get("version") != MANIFEST_VERSION:
        return False, "unsupported_version", None
    if manifest.get("addon") != spec.name:
        return False, "addon_mismatch", None
    if (
        manifest.get("os") != abi.os
        or manifest.get("arch") != abi.arch
        or str(manifest.get("node_modules_abi")) != abi.node_modules_abi
    ):
        return False, "abi_mismatch", None
    if manifest.get("input_digest") != input_digest:
        return False, "digest_mismatch", None
    if build_env is not None and manifest.get("build_env") != build_env:
        return False, "build_env_mismatch", None

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return False, "empty_files", None

    for req in spec.required_outputs:
        if req not in files:
            return False, f"missing_required:{req}", None

    files_root = target_dir / "files"
    for rel, meta in files.items():
        if not isinstance(rel, str) or not _is_safe_relpath(rel) or not isinstance(meta, dict):
            return False, f"invalid_file_entry:{rel}", None
        fp = files_root / rel
        if not fp.is_file() or fp.is_symlink():
            return False, f"missing_file:{rel}", None
        expected_size = meta.get("size")
        expected_sha = meta.get("sha256")
        if not isinstance(expected_size, int) or expected_size <= 0 or not isinstance(expected_sha, str):
            return False, f"invalid_file_meta:{rel}", None
        actual_size = fp.stat().st_size
        if actual_size != expected_size:
            return False, f"size_mismatch:{rel}", None
        if sha256_file(fp) != expected_sha:
            return False, f"checksum_mismatch:{rel}", None

    return True, "verified", manifest


def _file_matches_manifest(dst: Path, meta: dict) -> bool:
    try:
        st = os.lstat(dst)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    expected_size = meta.get("size")
    if not isinstance(expected_size, int) or st.st_size != expected_size:
        return False
    expected_mode = meta.get("mode")
    if isinstance(expected_mode, int) and (st.st_mode & 0o777) != (expected_mode & 0o777):
        return False
    expected_sha = meta.get("sha256")
    if not isinstance(expected_sha, str):
        return False
    try:
        return sha256_file(dst) == expected_sha
    except OSError:
        return False


def restore_addon_files(entry_dir: Path, pkg_dir: Path, manifest: dict) -> int:
    files_root = entry_dir / "files"
    acquire_reader_lease(entry_dir)
    pkg_dir.mkdir(parents=True, exist_ok=True)
    to_restore: list[tuple[str, dict]] = []
    total_bytes = 0
    for rel, meta in sorted(manifest["files"].items()):
        total_bytes += int(meta["size"])
        if _file_matches_manifest(pkg_dir / rel, meta):
            continue
        to_restore.append((rel, meta))
    if to_restore:
        stage_root = pkg_dir / f".restore.{uuid.uuid4().hex[:8]}"
        staged_pairs: list[tuple[Path, Path]] = []
        try:
            stage_root.mkdir(parents=True, exist_ok=True)
            for rel, meta in to_restore:
                src = files_root / rel
                staged = stage_root / rel
                staged.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, staged)
                mode = meta.get("mode")
                if isinstance(mode, int):
                    os.chmod(staged, mode & 0o777)
                staged_pairs.append((staged, pkg_dir / rel))
            # Commit staged outputs into pkg_dir only after every file copied cleanly.
            for staged, dst in staged_pairs:
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, dst)
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)

    # Refresh mtime on verified entry markers for host GC LRU accounting.
    for marker in (entry_dir / "manifest.json", entry_dir):
        try:
            os.utime(marker, None)
        except OSError:
            pass
    return total_bytes


def collect_built_outputs(pkg_dir: Path, spec: AddonSpec) -> list[Path]:
    collected: set[Path] = set()
    for req in spec.required_outputs:
        p = pkg_dir / req
        if not p.is_file() or p.is_symlink() or p.stat().st_size <= 0:
            raise FileNotFoundError(f"Required native addon output missing or empty: {p}")
        collected.add(p)

    # Include any *.node binaries directly in pkg_dir.
    for p in pkg_dir.glob("*.node"):
        if p.is_file() and not p.is_symlink() and p.stat().st_size > 0:
            collected.add(p)

    for opt in spec.optional_outputs:
        p = pkg_dir / opt
        if p.is_file() and not p.is_symlink() and p.stat().st_size > 0:
            collected.add(p)
        elif p.is_dir() and not p.is_symlink():
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIR_NAMES)
                for fname in sorted(files):
                    fp = Path(root) / fname
                    if fp.is_file() and not fp.is_symlink() and fp.stat().st_size > 0:
                        collected.add(fp)

    return sorted(collected, key=lambda x: x.relative_to(pkg_dir).as_posix())


def save_addon_to_cache(
    entry_dir: Path,
    pkg_dir: Path,
    spec: AddonSpec,
    abi: AbiIdentity,
    input_digest: str,
    build_env: dict[str, str] | None = None,
) -> tuple[int, int]:
    outputs = collect_built_outputs(pkg_dir, spec)
    entry_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:12]
    stage_dir = entry_dir / f".stage.{spec.name}.{token}"
    gen_name = f"gen.{token}"
    gen_dir = entry_dir / gen_name
    ptr_tmp = entry_dir / f".{CURRENT_POINTER_NAME}.{token}.tmp"
    files_stage = stage_dir / "files"
    files_stage.mkdir(parents=True, exist_ok=True)
    manifest_files: dict[str, dict[str, object]] = {}
    total_bytes = 0
    try:
        for src in outputs:
            rel = src.relative_to(pkg_dir).as_posix()
            dst = files_stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            st = src.stat()
            mode = st.st_mode & 0o777
            os.chmod(dst, mode)
            size = st.st_size
            total_bytes += size
            manifest_files[rel] = {
                "sha256": sha256_file(dst),
                "size": size,
                "mode": mode,
            }
        manifest = {
            "version": MANIFEST_VERSION,
            "addon": spec.name,
            "os": abi.os,
            "arch": abi.arch,
            "node_modules_abi": abi.node_modules_abi,
            "input_digest": input_digest,
            "build_env": {} if build_env is None else dict(sorted(build_env.items())),
            "files": manifest_files,
        }
        (stage_dir / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        # Publish into a unique immutable generation directory, then atomically swap the
        # single-file `current` pointer so concurrent readers never see a missing entry or
        # half-written generation. Record retirement on the outgoing generation so grace
        # counts from retirement rather than creation.
        prev_gen = resolve_generation_dir(entry_dir)
        os.replace(stage_dir, gen_dir)
        ptr_tmp.write_text(f"{gen_name}\n", encoding="utf-8")
        os.replace(ptr_tmp, entry_dir / CURRENT_POINTER_NAME)
        if prev_gen is not None and prev_gen.parent == entry_dir and prev_gen.name != gen_name:
            _mark_retired(prev_gen)
        _prune_stale_generations(entry_dir, gen_name)
    except Exception:
        ptr_tmp.unlink(missing_ok=True)
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    return len(manifest_files), total_bytes


def read_package_name(pkg_dir: Path, fallback: str) -> str:
    pkg_json = pkg_dir / "package.json"
    if pkg_json.is_file():
        try:
            doc = json.loads(pkg_json.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("name"), str) and doc["name"].strip():
                return doc["name"].strip()
        except (OSError, ValueError):
            pass
    return fallback


def build_addon_via_cargo(
    repo: Path,
    pkg_dir: Path,
    spec: AddonSpec,
    build_cmd: str | None = None,
) -> None:
    pkg_name = read_package_name(pkg_dir, spec.name)
    env = {
        **os.environ,
        "ADDON_NAME": spec.name,
        "ADDON_DIR": str(pkg_dir),
        "ADDON_PKG_NAME": pkg_name,
    }
    env.pop("SHARD_INDEX", None)
    env.pop("SHARD_COUNT", None)
    if build_cmd:
        subprocess.run(["bash", "-euo", "pipefail", "-c", build_cmd], cwd=repo, env=env, check=True)
        return
    # Invoke pnpm directly so Turborepo's task cache (whose root turbo.json omits
    # tsconfig.json) can never replay stale dist/index.js after a cache miss here.
    cmd = ["pnpm", f"--filter={pkg_name}", "build"]
    subprocess.run(cmd, cwd=repo, env=env, check=True)


def ensure_addon(
    repo: Path,
    cache_roots: list[Path],
    spec: AddonSpec,
    abi: AbiIdentity,
    *,
    build_cmd: str | None = None,
) -> tuple[str, str]:
    pkg_dir = repo / spec.pkg_dir
    if not pkg_dir.is_dir():
        return "skipped", "pkg_dir_absent"

    build_env = collect_build_env(repo)
    input_digest = compute_input_digest(repo, spec)
    short_digest = input_digest[:12]

    miss_reasons: list[str] = []
    for root in cache_roots:
        edir = entry_path(root, spec, abi, input_digest)
        gen_dir = resolve_generation_dir(edir)
        if gen_dir is None:
            miss_reasons.append(f"{root}:missing_manifest")
            continue
        acquire_reader_lease(gen_dir)
        ok, reason, manifest = verify_cache_entry(gen_dir, spec, abi, input_digest, build_env=build_env)
        if ok and manifest is not None:
            try:
                total_bytes = restore_addon_files(gen_dir, pkg_dir, manifest)
            except OSError as exc:
                miss_reasons.append(f"{root}:restore_failed:{type(exc).__name__}")
                continue
            # Mirror into primary cache root if hit came from a secondary root.
            primary = entry_path(cache_roots[0], spec, abi, input_digest)
            if primary.resolve() != edir.resolve():
                try:
                    save_addon_to_cache(primary, pkg_dir, spec, abi, input_digest, build_env=build_env)
                except OSError:
                    pass
            print(
                f"native-addon cache hit: {spec.name} ({abi.tag} digest={short_digest} "
                f"files={len(manifest['files'])} bytes={total_bytes}) — skipping Cargo",
                file=sys.stderr,
            )
            return "hit", "verified"
        miss_reasons.append(f"{root}:{reason}")

    reason_summary = miss_reasons[0].split(":", 1)[1] if miss_reasons else "not_found"
    print(
        f"native-addon cache miss: {spec.name} ({abi.tag} digest={short_digest} "
        f"reason={reason_summary}) — building via Cargo",
        file=sys.stderr,
    )
    build_addon_via_cargo(repo, pkg_dir, spec, build_cmd=build_cmd)
    for root in cache_roots:
        edir = entry_path(root, spec, abi, input_digest)
        try:
            nfiles, nbytes = save_addon_to_cache(edir, pkg_dir, spec, abi, input_digest, build_env=build_env)
            if root == cache_roots[0]:
                print(
                    f"native-addon cache saved: {spec.name} ({abi.tag} digest={short_digest} "
                    f"files={nfiles} bytes={nbytes})",
                    file=sys.stderr,
                )
        except OSError as exc:
            if root == cache_roots[0]:
                raise
            print(f"native-addon secondary cache save skipped ({root}): {exc}", file=sys.stderr)
    return "built", reason_summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ABI-keyed verified prebuilt native addon cache.")
    parser.add_argument("command", choices=("ensure", "verify", "status"))
    parser.add_argument("--repo", default=".", help="Repository root directory")
    parser.add_argument("--cache-dir", default=None, help="Explicit cache root directory")
    parser.add_argument(
        "--addon",
        action="append",
        choices=sorted(ADDONS.keys()),
        help="Specific addon(s) to operate on (default: all present in repo)",
    )
    parser.add_argument("--build-cmd", default=None, help="Custom shell build command on cache miss")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    explicit_cache = Path(args.cache_dir).resolve() if args.cache_dir else None
    cache_roots = resolve_cache_roots(repo, explicit_cache)
    abi = detect_abi()
    selected = [ADDONS[name] for name in (args.addon or list(ADDONS.keys()))]

    if args.command == "ensure":
        for spec in selected:
            ensure_addon(repo, cache_roots, spec, abi, build_cmd=args.build_cmd)
        return 0

    if args.command == "verify":
        build_env = collect_build_env(repo)
        all_ok = True
        for spec in selected:
            pkg_dir = repo / spec.pkg_dir
            if not pkg_dir.is_dir():
                continue
            digest = compute_input_digest(repo, spec)
            hit = False
            last_reason = "missing"
            for root in cache_roots:
                ok, reason, _ = verify_cache_entry(
                    entry_path(root, spec, abi, digest),
                    spec,
                    abi,
                    digest,
                    build_env=build_env,
                )
                if ok:
                    hit = True
                    break
                last_reason = reason
            if not hit:
                print(
                    f"native-addon verify miss: {spec.name} ({abi.tag} digest={digest[:12]} reason={last_reason})",
                    file=sys.stderr,
                )
                all_ok = False
        return 0 if all_ok else 1

    # status
    build_env = collect_build_env(repo)
    report: dict[str, object] = {
        "abi": dataclasses.asdict(abi),
        "build_env": build_env,
        "cache_roots": [str(r) for r in cache_roots],
        "addons": {},
    }
    addons_report: dict[str, object] = {}
    for spec in selected:
        pkg_dir = repo / spec.pkg_dir
        if not pkg_dir.is_dir():
            addons_report[spec.name] = {"present": False}
            continue
        digest = compute_input_digest(repo, spec)
        status_reason = "missing_manifest"
        hit = False
        for root in cache_roots:
            ok, reason, _ = verify_cache_entry(
                entry_path(root, spec, abi, digest),
                spec,
                abi,
                digest,
                build_env=build_env,
            )
            if ok:
                hit = True
                status_reason = "verified"
                break
            status_reason = reason
        addons_report[spec.name] = {
            "present": True,
            "input_digest": digest,
            "hit": hit,
            "reason": status_reason,
        }
    report["addons"] = addons_report
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

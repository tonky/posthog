#!/usr/bin/env python3
"""ABI- and runtime-closure-keyed prebuilt bundle for E2E npm native Node.js addons.

Stages ONLY the compiled `.node` binaries for native npm dependencies reachable by E2E
(`nodejs`, `playwright`, `common/plugin_transpiler`: `@mongodb-js/zstd`, `node-rdkafka`,
`lz4`/`xxhash`, `cpu-features`, `ssh2`, `re2`, etc.) once in `e2e_build:build` (on `ax102`
under `.enact/env/nodejs-rust/enve.cue`, ~3.6 MiB uncompressed) into
`.enact/state/live-bin/e2e/npm-native-addons/`.

On `e2e:test` shards, verifies:
  - exact OS, architecture, and Node modules ABI (`process.versions.modules`),
  - exact `pnpm-lock.yaml`, `pnpm-workspace.yaml`, and `nodejs/package.json` digests,
  - exact shared Nix runtime closure identities (`nodejs`, `rdkafka`, `lz4`, `openssl`)
    comparing producer (`nodejs-rust/enve.lock`) vs consumer (`e2e/enve.lock`),
  - per-virtual-store-entry coverage for every installed `allowBuilds` package reachable from
    E2E workspace roots (so multiple versions like `re2@1.22.1` + `re2@1.24.1` cannot mask
    each other and unrelated monorepo packages like `workerd` are excluded),
  - per-file size and SHA-256 checksums for every staged `.node` binary,
  - real Node `require(...)` load verification of every packed/installed native entry directly
    from its `.pnpm/<entry>/node_modules/<pkg>` directory (including transitive `ssh2` and
    `cpu-features`).

On any mismatch, missing file, checksum failure, or load failure, fails closed so
`setup_e2e_runner.sh` falls back safely to cold native compilation inside
`.enact/env/nodejs-rust/enve.cue`.
"""

from __future__ import annotations

import argparse
from collections import deque
import dataclasses
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Mapping, Sequence

MANIFEST_VERSION = 3
E2E_WORKSPACE_ROOTS: tuple[str, ...] = ("nodejs", "playwright", "common/plugin_transpiler")
# Pure-JS / no-script packages in `pnpm-workspace.yaml` (`onlyBuiltDependencies` / `allowBuilds`)
# audited to need NO compiled `.node` artifacts under `--ignore-scripts`.
NO_BINARY_NEEDED_PACKAGES: frozenset[str] = frozenset(
    {
        "@modelcontextprotocol/ext-apps",
        "chartjs-plugin-stacked100",
        "core-js",
        "core-js-pure",
        "msw",
        "node-gyp",
        "protobufjs",
    }
)
# Packages in `allowBuilds` that ship prebuilt platform binaries via `optionalDependencies`
# (unpacked directly by pnpm even under `--ignore-scripts`). Treated as satisfied ONLY when at
# least one of their declared `optionalDependencies` is physically installed under the same
# `.pnpm` entry; otherwise fails closed as unaccounted.
OPTIONAL_DEP_BINARY_PACKAGES: frozenset[str] = frozenset(
    {
        "@parcel/watcher",
        "@swc/core",
        "esbuild",
        "lmdb",
        "msgpackr-extract",
        "sharp",
        "unrs-resolver",
    }
)
# Auxiliary compiled packages (e.g. `xxhash` built alongside `lz4`) that may appear under
# `node_modules/.pnpm` even if not listed top-level in `onlyBuiltDependencies`.
EXTRA_NATIVE_PACKAGES: tuple[str, ...] = ("xxhash",)
REQUIRED_BINARY_PACKAGES: tuple[str, ...] = ("@mongodb-js/zstd", "node-rdkafka", "re2")
RUNTIME_CLOSURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[a-z0-9]{32}-nodejs-[0-9]"),
    re.compile(r"^[a-z0-9]{32}-nodejs-slim-[0-9].*(?<!-npm)$"),
    re.compile(r"^[a-z0-9]{32}-rdkafka-[0-9].*(?<!-dev)$"),
    re.compile(r"^[a-z0-9]{32}-lz4-[0-9].*-lib$"),
    re.compile(r"^[a-z0-9]{32}-openssl-[0-9].*(?<!-dev)(?<!-bin)$"),
)


@dataclasses.dataclass(frozen=True)
class AbiIdentity:
    os: str
    arch: str
    node_modules_abi: str

    @property
    def enve_platform(self) -> str:
        return f"{self.arch}-{self.os}"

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


def detect_abi(env: Mapping[str, str] | None = None) -> AbiIdentity:
    e = os.environ if env is None else env
    os_name = (e.get("ENACT_E2E_NATIVE_OS") or platform.system()).strip().lower()
    arch = normalize_arch(e.get("ENACT_E2E_NATIVE_ARCH") or platform.machine())
    node_abi = (e.get("ENACT_E2E_NATIVE_NODE_ABI") or "").strip()
    if not node_abi:
        out = subprocess.check_output(["node", "-p", "process.versions.modules"], text=True, env=dict(e))
        node_abi = out.strip()
    if not node_abi:
        raise RuntimeError("Failed to determine Node.js modules ABI")
    return AbiIdentity(os=os_name, arch=arch, node_modules_abi=node_abi)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_runtime_closures(lock_path: Path, enve_platform: str) -> list[str]:
    """Return sorted shared runtime Nix closure hash_names (nodejs, rdkafka, lz4, openssl)."""
    if not lock_path.is_file():
        raise FileNotFoundError(f"enve.lock not found: {lock_path}")
    doc = json.loads(lock_path.read_text(encoding="utf-8"))
    plat = doc.get("platforms", {}).get(enve_platform)
    if not isinstance(plat, dict):
        raise ValueError(f"platform {enve_platform!r} missing from {lock_path}")
    matched: set[str] = set()
    for closure in plat.get("closures", []):
        name = closure.get("hash_name", "")
        if any(rx.match(name) for rx in RUNTIME_CLOSURE_PATTERNS):
            matched.add(name)
    return sorted(matched)


def compute_bundle_key(
    repo: Path,
    abi: AbiIdentity,
    lock_path: Path,
) -> tuple[str, list[str]]:
    """Compute exact bundle key over ABI, lockfiles, and shared runtime Nix closures."""
    closures = extract_runtime_closures(lock_path, abi.enve_platform)
    h = hashlib.sha256()
    h.update(f"e2e-npm-native-v{MANIFEST_VERSION}\0".encode("utf-8"))
    h.update(f"abi={abi.tag}\0".encode("utf-8"))
    for name in closures:
        h.update(f"closure={name}\0".encode("utf-8"))
    for rel in ("pnpm-lock.yaml", "pnpm-workspace.yaml", "nodejs/package.json"):
        fp = repo / rel
        if not fp.is_file():
            raise FileNotFoundError(f"Required key input missing: {fp}")
        h.update(f"file={rel}\0{sha256_file(fp)}\0".encode("utf-8"))
    return h.hexdigest(), closures


def _is_safe_relpath(rel: str) -> bool:
    if not rel or rel.startswith("/") or "\\" in rel:
        return False
    parts = Path(rel).parts
    return bool(parts) and all(part not in ("", ".", "..") for part in parts)


def parse_allowed_build_packages(repo: Path) -> list[str]:
    """Derive build-permitted packages from `pnpm-workspace.yaml` (`onlyBuiltDependencies` / `allowBuilds`)."""
    ws_path = repo / "pnpm-workspace.yaml"
    if not ws_path.is_file():
        raise FileNotFoundError(f"pnpm-workspace.yaml not found: {ws_path}")
    lines = ws_path.read_text(encoding="utf-8").splitlines()
    found: set[str] = set()
    mode: str | None = None
    section_indent = 0
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if mode is not None and indent <= section_indent:
            mode = None
        if mode is None:
            if stripped.startswith("onlyBuiltDependencies:"):
                mode = "list"
                section_indent = indent
            elif stripped.startswith("allowBuilds:"):
                mode = "map"
                section_indent = indent
            continue
        if mode == "list" and stripped.startswith("- "):
            item = stripped[2:].split("#", 1)[0].strip().strip("'\"")
            if item:
                found.add(item)
        elif mode == "map" and ":" in stripped:
            key_raw, val_raw = stripped.split(":", 1)
            key = key_raw.strip().strip("'\"")
            val = val_raw.split("#", 1)[0].strip().strip("'\"").lower()
            if key and val in ("true", "yes", "1"):
                found.add(key)
    return sorted(found)


def _reachable_pnpm_entries(
    repo: Path,
    workspace_roots: Sequence[str] = E2E_WORKSPACE_ROOTS,
) -> set[str] | None:
    """Return `.pnpm/<entry>` dir names reachable from E2E workspace `node_modules` via BFS.

    Follows symlinks into both `node_modules/.pnpm/<entry>` and workspace packages inside `repo`
    (so transitive dependencies through e.g. `common/hogvm/typescript` are included). Returns
    `None` only when none of the E2E workspace `node_modules` directories contain any pnpm links
    (e.g. minimal unit-test fixtures that populate `node_modules/.pnpm` directly).
    """
    pnpm_root = (repo / "node_modules" / ".pnpm").resolve()
    repo_resolved = repo.resolve()
    if not pnpm_root.is_dir():
        return None

    visited_entries: set[str] = set()
    visited_ws_dirs: set[Path] = set()
    q_entries: deque[str] = deque()
    q_ws: deque[Path] = deque()
    found_any_ws_nm = False

    def enqueue_link(p: Path) -> None:
        try:
            resolved = p.resolve()
        except OSError:
            return
        try:
            rel = resolved.relative_to(pnpm_root)
            if rel.parts:
                entry = rel.parts[0]
                if entry not in visited_entries:
                    visited_entries.add(entry)
                    q_entries.append(entry)
            return
        except ValueError:
            pass
        # Follow linked workspace packages inside repo (e.g. @posthog/hogvm -> common/hogvm/typescript).
        try:
            resolved.relative_to(repo_resolved)
        except ValueError:
            return
        ws_nm = resolved / "node_modules"
        if ws_nm.is_dir() and resolved not in visited_ws_dirs:
            visited_ws_dirs.add(resolved)
            q_ws.append(ws_nm)

    def scan_nm(nm_dir: Path) -> None:
        if not nm_dir.is_dir():
            return
        try:
            children = list(nm_dir.iterdir())
        except OSError:
            return
        for child in children:
            if child.name == ".pnpm" or child.name.startswith("."):
                continue
            if child.name.startswith("@") and child.is_dir() and not child.is_symlink():
                try:
                    for scoped in child.iterdir():
                        enqueue_link(scoped)
                except OSError:
                    continue
            else:
                enqueue_link(child)

    for ws in workspace_roots:
        ws_dir = (repo / ws).resolve()
        ws_nm = ws_dir / "node_modules"
        if ws_nm.is_dir():
            found_any_ws_nm = True
            visited_ws_dirs.add(ws_dir)
            q_ws.append(ws_nm)

    if not found_any_ws_nm:
        return None

    while q_ws or q_entries:
        while q_ws:
            scan_nm(q_ws.popleft())
        while q_entries:
            entry = q_entries.popleft()
            scan_nm(pnpm_root / entry / "node_modules")

    if not visited_entries:
        return None
    return visited_entries


def _installed_entries_in_pnpm(
    pnpm_root: Path,
    candidates: Sequence[str],
    allowed_entries: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Return ALL sorted `(entry_name, pkg_name)` pairs physically installed under `.pnpm`."""
    installed: list[tuple[str, str]] = []
    entries = [e for e in sorted(pnpm_root.iterdir()) if e.is_dir() and not e.is_symlink()]
    for entry in entries:
        if allowed_entries is not None and entry.name not in allowed_entries:
            continue
        for pkg in candidates:
            pkg_root = entry / "node_modules" / pkg
            if pkg_root.is_dir() and not pkg_root.is_symlink():
                installed.append((entry.name, pkg))
    return sorted(installed)


def _has_installed_optional_dep(entry: Path, pkg: str) -> bool:
    """Return True when ``pkg`` declares optionalDependencies and at least one is installed."""
    pkg_json = entry / "node_modules" / pkg / "package.json"
    if not pkg_json.is_file():
        return False
    try:
        doc = json.loads(pkg_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    opt_deps = doc.get("optionalDependencies")
    if not isinstance(opt_deps, dict) or not opt_deps:
        return False
    return any((entry / "node_modules" / opt).is_dir() for opt in opt_deps)


def _is_satisfied_without_bundle(pkg: str, entry: Path) -> bool:
    if pkg in NO_BINARY_NEEDED_PACKAGES:
        return True
    if pkg in OPTIONAL_DEP_BINARY_PACKAGES and _has_installed_optional_dep(entry, pkg):
        return True
    return False


def _entry_key(entry_name: str, pkg: str) -> str:
    return f"{entry_name}|{pkg}"


def _parse_entry_key(item: str) -> tuple[str, str] | None:
    if "|" not in item:
        return None
    entry_name, pkg = item.split("|", 1)
    if not entry_name or not pkg:
        return None
    return entry_name, pkg


def _discover_compiled_binaries(
    repo: Path,
) -> tuple[dict[str, Path], list[tuple[str, str]], list[str]]:
    """Scan E2E-reachable `node_modules/.pnpm` entries for compiled `.node` binaries.

    Returns `(rel_to_path, found_entries, unaccounted_entries)` where:
      - `found_entries`: sorted `(entry_name, pkg_name)` pairs that produced >= 1 `.node` file,
      - `unaccounted_entries`: installed E2E-reachable `allowBuilds` `(entry_name, pkg_name)`
        entries that are neither satisfied without a bundle nor produced any `.node` binary.
    """
    pnpm_root = repo / "node_modules" / ".pnpm"
    if not pnpm_root.is_dir():
        raise FileNotFoundError(f"pnpm virtual store not found: {pnpm_root}")
    allowed = parse_allowed_build_packages(repo)
    reachable = _reachable_pnpm_entries(repo)
    scan_pkgs = sorted(set(allowed) | set(EXTRA_NATIVE_PACKAGES))
    installed_allowed = _installed_entries_in_pnpm(pnpm_root, allowed, allowed_entries=reachable)
    scan_entries = _installed_entries_in_pnpm(pnpm_root, scan_pkgs, allowed_entries=reachable)

    found: dict[str, Path] = {}
    found_entries_set: set[tuple[str, str]] = set()
    for entry_name, pkg in scan_entries:
        pkg_root = pnpm_root / entry_name / "node_modules" / pkg
        for root_dir, dirs, files in os.walk(pkg_root):
            dirs[:] = sorted(d for d in dirs if d not in ("node_modules", ".git"))
            for fname in sorted(files):
                if not fname.endswith(".node"):
                    continue
                fp = Path(root_dir) / fname
                if fp.is_file() and not fp.is_symlink() and fp.stat().st_size > 0:
                    rel = fp.relative_to(pnpm_root).as_posix()
                    found[rel] = fp
                    found_entries_set.add((entry_name, pkg))

    unaccounted = sorted(
        f"{entry_name}/{pkg}"
        for entry_name, pkg in installed_allowed
        if not _is_satisfied_without_bundle(pkg, pnpm_root / entry_name)
        and (entry_name, pkg) not in found_entries_set
    )
    return found, sorted(found_entries_set), unaccounted


def _summarize_node_error(stderr: str, stdout: str, returncode: int) -> str:
    """Return the actual Node.js error line instead of the trailing `Node.js vX.Y.Z` footer."""
    lines = [ln.strip() for ln in (stderr or stdout or "").splitlines() if ln.strip()]
    lines = [ln for ln in lines if not re.match(r"^Node\.js v[0-9]", ln)]
    for ln in lines:
        if re.match(
            r"^(Error|TypeError|RangeError|SyntaxError|ReferenceError|AggregateError|ERR_[A-Z0-9_]+):",
            ln,
        ):
            return ln
    return lines[0] if lines else f"exit_{returncode}"


def verify_node_module_loads(
    repo: Path,
    *,
    entries: Sequence[tuple[str, str]] | None = None,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> tuple[bool, str]:
    """Run a real Node.js require(...) smoke check directly on every installed native `.pnpm` entry."""
    pnpm_root = repo / "node_modules" / ".pnpm"
    if not pnpm_root.is_dir():
        return False, "missing_pnpm_virtual_store"

    if entries is None:
        _, found_entries, unaccounted = _discover_compiled_binaries(repo)
        if unaccounted:
            return False, f"unaccounted_allow_builds_entries:{','.join(unaccounted)}"
        probe_entries = list(found_entries)
    else:
        probe_entries = sorted(set(entries))

    found_pkgs = {pkg for _, pkg in probe_entries}
    missing_req = [pkg for pkg in REQUIRED_BINARY_PACKAGES if pkg not in found_pkgs]
    if missing_req:
        return False, f"missing_required_package:{','.join(missing_req)}"

    probe_targets: list[dict[str, str]] = []
    for entry_name, pkg in probe_entries:
        pkg_dir = pnpm_root / entry_name / "node_modules" / pkg
        if not pkg_dir.is_dir() or pkg_dir.is_symlink():
            return False, f"missing_entry_dir:{entry_name}/{pkg}"
        probe_targets.append({"entry": entry_name, "pkg": pkg, "path": str(pkg_dir)})

    targets_json = json.dumps(probe_targets)
    probe = (
        f"const targets = {targets_json};\n"
        "const verified = [];\n"
        "for (const t of targets) {\n"
        "  let mod;\n"
        "  try { mod = require(t.path); } catch (e) {\n"
        "    const msg = e && e.message ? e.message : String(e);\n"
        "    throw new Error(`failed to load ${t.entry} (${t.pkg}): ${msg}`);\n"
        "  }\n"
        "  if (t.pkg === 'node-rdkafka' && typeof mod.Producer !== 'function') throw new Error(`${t.entry}: node-rdkafka Producer missing`);\n"
        "  if (t.pkg === 'lz4') {\n"
        "    if (typeof mod.encode !== 'function' || typeof mod.decode !== 'function') throw new Error(`${t.entry}: lz4 encode/decode missing`);\n"
        "    const buf = Buffer.from('enact-e2e-lz4-probe');\n"
        "    if (!mod.decode(mod.encode(buf)).equals(buf)) throw new Error(`${t.entry}: lz4 roundtrip failed`);\n"
        "  }\n"
        "  if (t.pkg === 're2' && !new mod('^ok$').test('ok')) throw new Error(`${t.entry}: re2 test failed`);\n"
        "  if (t.pkg === '@mongodb-js/zstd' && (typeof mod.compress !== 'function' || typeof mod.decompress !== 'function')) throw new Error(`${t.entry}: @mongodb-js/zstd compress/decompress missing`);\n"
        "  if (t.pkg === 'ssh2' && typeof mod.Client !== 'function') throw new Error(`${t.entry}: ssh2 Client missing`);\n"
        "  if (t.pkg === 'cpu-features' && (typeof mod !== 'function' || typeof mod() !== 'object')) throw new Error(`${t.entry}: cpu-features probe failed`);\n"
        "  verified.push(`${t.entry}:${t.pkg}`);\n"
        "}\n"
        "console.log('verified:' + verified.join(','));\n"
    )
    proc = runner(
        ["node", "-e", probe],
        cwd=str(repo),
        env=dict(os.environ if env is None else env),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        summary = _summarize_node_error(proc.stderr or "", proc.stdout or "", proc.returncode)
        return False, f"node_load_failed:{summary}"
    return True, (proc.stdout or "").strip() or "verified"


def pack_bundle(
    repo: Path,
    lock_path: Path,
    out_dir: Path,
    *,
    abi: AbiIdentity | None = None,
    verify_load: bool = True,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> dict:
    """Pack compiled native `.node` binaries and manifest atomically into ``out_dir``."""
    resolved_abi = abi or detect_abi(env)
    key, closures = compute_bundle_key(repo, resolved_abi, lock_path)
    binaries, found_entries, unaccounted = _discover_compiled_binaries(repo)

    if unaccounted:
        raise RuntimeError(
            f"Installed E2E allowBuilds/onlyBuiltDependencies entries produced no .node binaries "
            f"and are not satisfied without a bundle: {unaccounted}"
        )

    found_pkgs = sorted({pkg for _, pkg in found_entries})
    missing_required = [pkg for pkg in REQUIRED_BINARY_PACKAGES if pkg not in found_pkgs]
    if missing_required:
        raise RuntimeError(
            f"Missing compiled .node binaries for required packages: {missing_required} "
            f"(found packages with .node: {found_pkgs})"
        )

    if verify_load:
        ok, detail = verify_node_module_loads(repo, entries=found_entries, env=env, runner=runner)
        if not ok:
            raise RuntimeError(f"Refusing to pack unverified native addons: {detail}")

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = out_dir.parent / f".{out_dir.name}.stage-{uuid.uuid4().hex[:8]}"
    files_root = stage_dir / "files"
    files_root.mkdir(parents=True, exist_ok=True)
    manifest_files: dict[str, dict[str, object]] = {}
    total_bytes = 0
    try:
        for rel, src in sorted(binaries.items()):
            dst = files_root / rel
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
            "os": resolved_abi.os,
            "arch": resolved_abi.arch,
            "node_modules_abi": resolved_abi.node_modules_abi,
            "key": key,
            "runtime_closures": closures,
            "packages": found_pkgs,
            "entries": [_entry_key(e, p) for e, p in found_entries],
            "files": manifest_files,
            "total_bytes": total_bytes,
        }
        (stage_dir / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        if out_dir.exists():
            shutil.rmtree(out_dir)
        os.replace(stage_dir, out_dir)
    except BaseException:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    print(
        f"e2e_npm_native_cache: packed {len(manifest_files)} native binary(ies) across "
        f"{len(found_entries)} entry(ies) ({total_bytes} bytes, packages={','.join(found_pkgs)}, "
        f"{resolved_abi.tag}, key={key[:12]}) -> {out_dir}",
        file=sys.stderr,
    )
    return manifest


def verify_bundle(
    repo: Path,
    lock_path: Path,
    bundle_dir: Path,
    *,
    abi: AbiIdentity | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str, dict | None]:
    """Validate bundle manifest, ABI/key/runtime-closure match, and every file's SHA-256."""
    manifest_path = bundle_dir / "manifest.json"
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

    try:
        resolved_abi = abi or detect_abi(env)
        expected_key, expected_closures = compute_bundle_key(repo, resolved_abi, lock_path)
    except Exception as exc:
        return False, f"key_error:{type(exc).__name__}", None

    if (
        manifest.get("os") != resolved_abi.os
        or manifest.get("arch") != resolved_abi.arch
        or str(manifest.get("node_modules_abi")) != resolved_abi.node_modules_abi
    ):
        return False, "abi_mismatch", None
    if manifest.get("runtime_closures") != expected_closures:
        return False, "runtime_closure_mismatch", None
    if manifest.get("key") != expected_key:
        return False, "key_mismatch", None

    raw_entries = manifest.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        return False, "missing_entries", None
    parsed_entries: list[tuple[str, str]] = []
    for item in raw_entries:
        if not isinstance(item, str):
            return False, "invalid_entry_list", None
        parsed = _parse_entry_key(item)
        if parsed is None:
            return False, f"invalid_entry_key:{item}", None
        parsed_entries.append(parsed)

    pkgs = {pkg for _, pkg in parsed_entries}
    for req in REQUIRED_BINARY_PACKAGES:
        if req not in pkgs:
            return False, f"missing_required_package:{req}", None

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return False, "empty_files", None

    files_root = bundle_dir / "files"
    for rel, meta in files.items():
        if not isinstance(rel, str) or not _is_safe_relpath(rel) or not isinstance(meta, dict):
            return False, f"invalid_entry:{rel}", None
        fp = files_root / rel
        if not fp.is_file() or fp.is_symlink():
            return False, f"missing_file:{rel}", None
        expected_size = meta.get("size")
        expected_sha = meta.get("sha256")
        if not isinstance(expected_size, int) or expected_size <= 0 or not isinstance(expected_sha, str):
            return False, f"invalid_meta:{rel}", None
        if fp.stat().st_size != expected_size:
            return False, f"size_mismatch:{rel}", None
        if sha256_file(fp) != expected_sha:
            return False, f"checksum_mismatch:{rel}", None

    return True, "verified", manifest


def restore_bundle(
    repo: Path,
    lock_path: Path,
    bundle_dir: Path,
    *,
    abi: AbiIdentity | None = None,
    verify_load: bool = True,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> tuple[bool, str, int]:
    """Verify and restore `.node` binaries into `node_modules/.pnpm`, then verify every entry loads."""
    ok, reason, manifest = verify_bundle(repo, lock_path, bundle_dir, abi=abi, env=env)
    if not ok or manifest is None:
        return False, reason, 0

    pnpm_root = repo / "node_modules" / ".pnpm"
    if not pnpm_root.is_dir():
        return False, "missing_pnpm_virtual_store", 0

    # Derive expected built entries on the shard from pnpm-workspace.yaml + E2E BFS graph; fail
    # closed if ANY installed virtual-store entry (including a second version of re2) is absent
    # from the restored manifest.
    reachable = _reachable_pnpm_entries(repo)
    installed_allowed = _installed_entries_in_pnpm(
        pnpm_root, parse_allowed_build_packages(repo), allowed_entries=reachable
    )
    packed_entries: set[tuple[str, str]] = set()
    for item in manifest["entries"]:
        parsed = _parse_entry_key(item)
        if parsed is not None:
            packed_entries.add(parsed)

    missing_from_bundle = sorted(
        f"{entry_name}/{pkg}"
        for entry_name, pkg in installed_allowed
        if not _is_satisfied_without_bundle(pkg, pnpm_root / entry_name)
        and (entry_name, pkg) not in packed_entries
    )
    if missing_from_bundle:
        return False, f"missing_built_entry:{','.join(missing_from_bundle)}", 0

    files_root = bundle_dir / "files"
    files = manifest["files"]
    # Verify every target package directory exists in node_modules/.pnpm before copying anything.
    for rel in files:
        parts = Path(rel).parts
        # Format: <pnpm_entry>/node_modules/<pkg>/... (or @scope/<pkg>)
        if len(parts) < 4 or parts[1] != "node_modules":
            return False, f"unexpected_pnpm_layout:{rel}", 0
        pkg_root = pnpm_root / parts[0] / parts[1] / parts[2]
        if parts[2].startswith("@") and len(parts) >= 5:
            pkg_root = pkg_root / parts[3]
        if not pkg_root.is_dir() or pkg_root.is_symlink():
            return False, f"missing_installed_pkg:{pkg_root.relative_to(pnpm_root).as_posix()}", 0

    total_bytes = 0
    for rel, meta in sorted(files.items()):
        src = files_root / rel
        dst = pnpm_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / f".{dst.name}.tmp.{uuid.uuid4().hex[:8]}"
        try:
            shutil.copyfile(src, tmp)
            mode = meta.get("mode")
            if isinstance(mode, int):
                os.chmod(tmp, mode & 0o777)
            os.replace(tmp, dst)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        total_bytes += int(meta["size"])

    if verify_load:
        load_ok, load_detail = verify_node_module_loads(
            repo, entries=sorted(packed_entries), env=env, runner=runner
        )
        if not load_ok:
            return False, load_detail, total_bytes

    print(
        f"e2e_npm_native_cache: restored {len(files)} verified native binary(ies) across "
        f"{len(packed_entries)} entry(ies) ({total_bytes} bytes, 0 compiles, key={manifest['key'][:12]})",
        file=sys.stderr,
    )
    return True, "restored", total_bytes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("pack", "check", "restore"):
        p = sub.add_parser(name)
        p.add_argument("--repo", default=".", type=Path)
        p.add_argument("--lock-file", required=True, type=Path)
        if name == "pack":
            p.add_argument("--out", required=True, type=Path)
            p.add_argument("--skip-load-check", action="store_true")
        else:
            p.add_argument("--bundle", required=True, type=Path)
            if name == "restore":
                p.add_argument("--skip-load-check", action="store_true")

    p_load = sub.add_parser("verify-load")
    p_load.add_argument("--repo", default=".", type=Path)

    args = parser.parse_args(list(argv) if argv is not None else None)
    repo = args.repo.resolve()

    if args.cmd == "pack":
        pack_bundle(
            repo,
            args.lock_file.resolve(),
            args.out,
            verify_load=not args.skip_load_check,
        )
        return 0

    if args.cmd == "check":
        ok, reason, _ = verify_bundle(repo, args.lock_file.resolve(), args.bundle)
        if not ok:
            print(f"e2e_npm_native_cache: miss ({reason})", file=sys.stderr)
            return 1
        return 0

    if args.cmd == "restore":
        ok, reason, _ = restore_bundle(
            repo,
            args.lock_file.resolve(),
            args.bundle,
            verify_load=not args.skip_load_check,
        )
        if not ok:
            print(f"e2e_npm_native_cache: miss ({reason}) — falling back to cold native build", file=sys.stderr)
            return 1
        return 0

    if args.cmd == "verify-load":
        ok, detail = verify_node_module_loads(repo)
        if not ok:
            print(f"e2e_npm_native_cache: {detail}", file=sys.stderr)
            return 1
        print(detail)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

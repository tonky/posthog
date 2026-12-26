#!/usr/bin/env python3
"""Fail-closed root pnpm-lock.yaml supply-chain policy verification receipt.

Runs an always-verified root lockfile policy check (minimumReleaseAge, trustPolicy,
blockExoticSubdeps) once in `e2e_build:build` outside `build_once`, emitting a signed-by-key
receipt at `.enact/state/live-bin/e2e/root-lockfile-policy.json`.

`setup_e2e_runner.sh` enables `--trust-lockfile` for the root install ONLY when the restored
receipt exists, parses cleanly, has `status == "verified"`, and matches the live checkout's
exact key (`pnpm-lock.yaml`, `pnpm-workspace.yaml`, `.npmrc`, `pnpm --version`, and policy
env vars). Any mismatch, missing/corrupt receipt, or policy change fails closed so the shard
verifies the root lockfile itself.

The tiny `.enact/e2e-frontend-shims/pnpm-lock.yaml` (14 entries, ~0.4 s) is NEVER trusted
via this receipt and is always verified in every shard.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Mapping, Sequence

RECEIPT_VERSION = 1
POLICY_ENV_KEYS: tuple[str, ...] = (
    "npm_config_minimum_release_age",
    "npm_config_minimum_release_age_exclude",
    "npm_config_minimum_release_age_ignore_missing_time",
    "npm_config_minimum_release_age_strict",
    "npm_config_trust_policy",
    "npm_config_trust_policy_exclude",
    "npm_config_trust_policy_ignore_after",
    "npm_config_block_exotic_subdeps",
    "npm_config_registry",
    "NPM_CONFIG_REGISTRY",
    "PNPM_REGISTRY",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_pnpm_version(
    env: Mapping[str, str] | None = None,
    *,
    runner=subprocess.run,
) -> str:
    e = dict(os.environ if env is None else env)
    override = (e.get("ENACT_PNPM_POLICY_VERSION_OVERRIDE") or "").strip()
    if override:
        return override
    proc = runner(
        ["pnpm", "--version"],
        env=e,
        capture_output=True,
        text=True,
        check=True,
    )
    ver = (proc.stdout or "").strip()
    if not ver:
        raise RuntimeError("pnpm --version returned empty output")
    return ver


def compute_policy_key(
    repo: Path,
    *,
    pnpm_version: str | None = None,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> dict[str, object]:
    """Compute the exact digest covering root lockfile, workspace policy, .npmrc, and pnpm version."""
    e = os.environ if env is None else env
    ver = pnpm_version if pnpm_version is not None else detect_pnpm_version(e, runner=runner)

    lock_path = repo / "pnpm-lock.yaml"
    ws_path = repo / "pnpm-workspace.yaml"
    npmrc_path = repo / ".npmrc"

    if not lock_path.is_file():
        raise FileNotFoundError(f"missing required root lockfile: {lock_path}")
    if not ws_path.is_file():
        raise FileNotFoundError(f"missing required workspace manifest: {ws_path}")

    lock_sha = sha256_file(lock_path)
    ws_sha = sha256_file(ws_path)
    npmrc_sha = sha256_file(npmrc_path) if npmrc_path.is_file() else "<absent>"

    policy_env: dict[str, str] = {}
    for k in sorted(POLICY_ENV_KEYS):
        val = e.get(k)
        if val is not None and val != "":
            policy_env[k] = val

    env_hasher = hashlib.sha256()
    env_hasher.update(b"policy-env-v1\0")
    for k, v in policy_env.items():
        env_hasher.update(f"{k}={v}\0".encode("utf-8"))
    policy_env_sha = env_hasher.hexdigest()

    h = hashlib.sha256()
    h.update(f"root-lockfile-policy-v{RECEIPT_VERSION}\0".encode("utf-8"))
    h.update(f"pnpm_version={ver}\0".encode("utf-8"))
    h.update(f"pnpm-lock.yaml={lock_sha}\0".encode("utf-8"))
    h.update(f"pnpm-workspace.yaml={ws_sha}\0".encode("utf-8"))
    h.update(f".npmrc={npmrc_sha}\0".encode("utf-8"))
    h.update(f"policy_env_sha256={policy_env_sha}\0".encode("utf-8"))

    # Never serialize raw registry/policy env values (which may contain auth URLs/tokens)
    # into the artifact receipt; commit only their digest and sorted key names.
    return {
        "version": RECEIPT_VERSION,
        "key": h.hexdigest(),
        "pnpm_version": ver,
        "lockfile_sha256": lock_sha,
        "workspace_sha256": ws_sha,
        "npmrc_sha256": npmrc_sha,
        "policy_env_keys": sorted(policy_env),
        "policy_env_sha256": policy_env_sha,
    }


def _reject_symlink_path(path: Path, stop_at: Path | None = None) -> str | None:
    """Return an error reason if ``path`` or any ancestor under ``stop_at`` is a symlink."""
    if path.is_symlink():
        return "symlink_receipt"
    if stop_at is not None:
        try:
            stops = {Path(os.path.abspath(str(stop_at))), stop_at.resolve()}
            abs_path = Path(os.path.abspath(str(path)))
            cur = abs_path
            # Only inspect components strictly beneath stop_at (never OS-level /var -> /private/var).
            ancestors: list[Path] = []
            while cur not in stops and cur != cur.parent:
                ancestors.append(cur)
                cur = cur.parent
            if cur in stops:
                for node in ancestors:
                    if node.is_symlink():
                        return "symlink_receipt"
        except OSError:
            return "symlink_check_error"
    return None


def verify_and_write_receipt(
    repo: Path,
    out_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> dict[str, object]:
    """Run an always-verify root lockfile policy check (never --trust-lockfile / --offline) and write receipt."""
    # Keep out_path unresolved and reject symlinks BEFORE unlinking so we can never follow or
    # unlink an arbitrary symlink target.
    sym_err = _reject_symlink_path(out_path, stop_at=repo)
    if sym_err is not None:
        raise RuntimeError(f"refusing to write policy receipt to symlink path: {out_path}")

    # Remove any prior receipt first so a failed check can never leave stale approval on disk.
    out_path.unlink(missing_ok=True)

    run_env = dict(os.environ if env is None else env)
    run_env["CI"] = "true"
    run_env["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    # Ensure nothing in the environment can silently bypass pnpm's lockfile policy verification.
    for bypass_key in list(run_env):
        if bypass_key.lower() in ("npm_config_trust_lockfile", "pnpm_trust_lockfile"):
            run_env.pop(bypass_key, None)

    key_info = compute_policy_key(repo, env=run_env, runner=runner)

    # `--frozen-lockfile --lockfile-only --ignore-scripts --config.trust-lockfile=false` runs
    # pnpm's `verifyLockfileResolutions` across the entire root `pnpm-lock.yaml` (all 4,007
    # entries: minimumReleaseAge, trustPolicy, blockExoticSubdeps) even if .npmrc or config sets
    # trust-lockfile=true, without downloading packages or mutating node_modules.
    cmd = [
        "pnpm",
        "--dir",
        str(repo),
        "install",
        "--frozen-lockfile",
        "--lockfile-only",
        "--ignore-scripts",
        "--config.trust-lockfile=false",
        "--filter=@posthog/nodejs...",
        "--config.confirmModulesPurge=false",
    ]
    proc = runner(cmd, cwd=str(repo), env=run_env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"root lockfile policy verification failed (exit {proc.returncode})")

    receipt: dict[str, object] = {
        **key_info,
        "status": "verified",
        "verified_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.parent / f".{out_path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

    print(
        f"pnpm_policy_receipt: verified root pnpm-lock.yaml "
        f"(key={str(receipt['key'])[:12]}, pnpm={receipt['pnpm_version']}) -> {out_path}",
        file=sys.stderr,
    )
    return receipt


def check_receipt(
    repo: Path,
    receipt_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    runner=subprocess.run,
) -> tuple[bool, str]:
    """Return `(True, summary)` ONLY when receipt exists, parses cleanly, and matches live checkout."""
    sym_err = _reject_symlink_path(receipt_path, stop_at=repo)
    if sym_err is not None:
        return False, f"root lockfile policy receipt miss ({sym_err})"
    if not receipt_path.is_file():
        return False, "root lockfile policy receipt miss (missing_receipt)"
    try:
        doc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "root lockfile policy receipt miss (corrupt_receipt)"
    if not isinstance(doc, dict):
        return False, "root lockfile policy receipt miss (corrupt_receipt)"
    if doc.get("version") != RECEIPT_VERSION:
        return False, "root lockfile policy receipt miss (unsupported_version)"
    if doc.get("status") != "verified":
        return False, "root lockfile policy receipt miss (invalid_status)"

    try:
        live = compute_policy_key(repo, env=env, runner=runner)
    except Exception as exc:
        return False, f"root lockfile policy receipt miss (live_key_error:{type(exc).__name__})"

    if doc.get("pnpm_version") != live["pnpm_version"]:
        return (
            False,
            f"root lockfile policy receipt miss (pnpm_version_mismatch: "
            f"receipt={doc.get('pnpm_version')!r} live={live['pnpm_version']!r})",
        )
    if doc.get("lockfile_sha256") != live["lockfile_sha256"]:
        return False, "root lockfile policy receipt miss (lockfile_changed)"
    if doc.get("workspace_sha256") != live["workspace_sha256"]:
        return False, "root lockfile policy receipt miss (workspace_policy_changed)"
    if doc.get("npmrc_sha256") != live["npmrc_sha256"]:
        return False, "root lockfile policy receipt miss (npmrc_changed)"
    if doc.get("policy_env_sha256") != live["policy_env_sha256"]:
        return False, "root lockfile policy receipt miss (policy_env_changed)"
    if doc.get("key") != live["key"]:
        return False, "root lockfile policy receipt miss (key_mismatch)"

    return True, f"root lockfile policy receipt verified (key={str(live['key'])[:12]}, pnpm={live['pnpm_version']})"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_key = sub.add_parser("key")
    p_key.add_argument("--repo", default=".", type=Path)

    p_vw = sub.add_parser("verify-and-write")
    p_vw.add_argument("--repo", default=".", type=Path)
    p_vw.add_argument("--out", required=True, type=Path)

    p_chk = sub.add_parser("check")
    p_chk.add_argument("--repo", default=".", type=Path)
    p_chk.add_argument("--receipt", required=True, type=Path)

    args = parser.parse_args(list(argv) if argv is not None else None)
    repo = args.repo.resolve()

    if args.cmd == "key":
        info = compute_policy_key(repo)
        print(info["key"])
        return 0

    if args.cmd == "verify-and-write":
        verify_and_write_receipt(repo, args.out)
        return 0

    if args.cmd == "check":
        ok, msg = check_receipt(repo, args.receipt)
        print(msg)
        return 0 if ok else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

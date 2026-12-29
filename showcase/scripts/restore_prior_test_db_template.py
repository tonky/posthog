#!/usr/bin/env python3
"""Restore the newest verified published `test_db--template` R2 output into disposable staging.

Replaces the removed `backend-templates` cache-pack path in `build_test_db_template.sh`.
On a hosted runner miss (no local `$SNAPSHOT_ROOT/v3/$TEMPLATE_KEY/current-v3`), this helper:
  1. Lists published `test_db--template` outputs at bucket root in the configured R2/S3
     bucket under `outputs/enact-outputs-test_db--template-<Platform>-` (newest
     `LastModified` first; ignores `ENACT_CACHE_S3_PREFIX`, which applies to task results
     only, matching `S3CacheConfig::try_artifact_url`).
  2. Downloads each candidate into a disposable staging directory: canonical
     `outputs/enact-outputs-test_db--template-<Platform>-<hex>.tar.zst` archives without a
     `.publish.json` are accepted (same trust model as normal restore when
     `ENACT_OUTPUTS_PUBLISHER_RECORDS` is unset), while `pr-outputs/` and raw immutable blobs
     are ignored and a present-but-malformed `.publish.json` is rejected fail-closed without
     falling back to any sibling `.tar.zst`.
  3. Extracts `.tar.zst` fail-closed (no symlinks, hardlinks, absolute paths, or `..`).
  4. Runs `enact ci host-outputs verify` against the disposable staging directory.
  5. Runs `template_inputs.py base` (`enact helper pg-template base`) AND verifies the
     PG dump manifest (`manifest` header + PG major + SHA-256 of dumps and `migrations.json`).
  6. Promotes ONLY a verified exact key or strict migration ancestor atomically into
     `$SNAPSHOT_ROOT/v3/<prior_key>` and prints `exact <key>` or `ancestor <key>` on stdout.

Any missing config, network error, corrupt archive, verification failure, or non-ancestor
candidate cleans up its disposable staging directory without touching `$SNAPSHOT_ROOT`,
logs a safe non-secret reason to stderr, and exits non-zero so `build_test_db_template.sh`
falls back cleanly to a full rebuild.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import platform as py_platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

try:
    from compression import zstd as _py_zstd  # Python 3.14+ stdlib
except ImportError:  # pragma: no cover - fallback for older local Pythons
    _py_zstd = None


OUTPUT_SLUG = "test_db--template"
OUTPUT_PATHS = "\n".join(
    (
        ".enact/state/pg-templates/v3",
        ".enact/state/outputs/test_db--template.key",
        ".enact/state/outputs/test_db--template.manifest-v1.json",
    )
)
PUBLISHER_RECORD_MAX_BYTES = 16 * 1024
ARCHIVE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety bound
MAX_LIST_PAGES = 10
DEFAULT_MAX_CANDIDATES = 5
HTTP_TIMEOUT_SEC = 60
GEN_RE = re.compile(r"^v3\.[a-zA-Z0-9]{8}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SNAPSHOT_REQUIRED_FILES = ("manifest", "postgres.dump", "persons.dump", "migrations.json")


def default_gha_platform() -> str:
    sys_name = py_platform.system()
    if sys_name == "Darwin":
        return "macOS"
    if sys_name == "Windows":
        return "Windows"
    return "Linux"


@dataclass(frozen=True)
class R2Config:
    endpoint: str
    bucket: str
    region: str
    access_key_id: str
    secret_access_key: str
    session_token: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> R2Config | None:
        src = os.environ if env is None else env

        def get(name: str) -> str:
            return (src.get(name) or "").strip()

        raw_bucket = get("ENACT_R2_BUCKET")
        if not raw_bucket:
            return None

        endpoint = ""
        bucket = raw_bucket
        if raw_bucket.startswith(("http://", "https://")):
            parsed = urllib.parse.urlsplit(raw_bucket)
            path_parts = [p for p in parsed.path.split("/") if p]
            if not parsed.netloc or not path_parts:
                return None
            endpoint = f"{parsed.scheme}://{parsed.netloc}"
            bucket = path_parts[0]
        else:
            # Never fall back to AWS_ENDPOINT_URL: .enact/env/py/enve.cue points it at local SeaweedFS.
            endpoint = get("ENACT_CACHE_S3_ENDPOINT").rstrip("/")

        if not endpoint or not bucket:
            return None

        access_key = get("ENACT_R2_ACCESS_KEY_ID") or get("AWS_ACCESS_KEY_ID")
        secret_key = get("ENACT_R2_SECRET_ACCESS_KEY") or get("AWS_SECRET_ACCESS_KEY")
        if not access_key or not secret_key:
            return None

        # Built outputs live at bucket root (`outputs/...`), ignoring `ENACT_CACHE_S3_PREFIX`.
        region = get("ENACT_CACHE_S3_REGION") or get("AWS_REGION") or "auto"
        token = get("ENACT_CACHE_TOKEN") or get("AWS_SESSION_TOKEN") or None

        return cls(
            endpoint=endpoint.rstrip("/"),
            bucket=bucket,
            region=region,
            access_key_id=access_key,
            secret_access_key=secret_key,
            session_token=token,
        )


@dataclass(frozen=True)
class S3Object:
    key: str
    last_modified: str
    size: int


@dataclass(frozen=True)
class PublishedCandidate:
    cache_key: str
    last_modified: str
    record_key: str | None
    archive_key: str | None


def _aws_quote(value: str, *, safe: str = "-_.~") -> str:
    return urllib.parse.quote(value, safe=safe)


def _sign_hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_headers(
    cfg: R2Config,
    method: str,
    canonical_uri: str,
    query_params: list[tuple[str, str]],
    *,
    now: dt.datetime | None = None,
) -> dict[str, str]:
    parsed = urllib.parse.urlsplit(cfg.endpoint)
    host = parsed.netloc
    ts = now or dt.datetime.now(dt.timezone.utc)
    amz_date = ts.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = ts.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(b"").hexdigest()

    sorted_qs = sorted((_aws_quote(k), _aws_quote(v)) for k, v in query_params)
    canonical_qs = "&".join(f"{k}={v}" for k, v in sorted_qs)

    hdrs: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if cfg.session_token:
        hdrs["x-amz-security-token"] = cfg.session_token

    signed_keys = sorted(hdrs)
    canonical_headers = "".join(f"{k}:{hdrs[k]}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join(
        (method, canonical_uri, canonical_qs, canonical_headers, signed_headers, payload_hash)
    )

    scope = f"{date_stamp}/{cfg.region}/s3/aws4_request"
    string_to_sign = "\n".join(
        (
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        )
    )

    k_date = _sign_hmac(f"AWS4{cfg.secret_access_key}".encode("utf-8"), date_stamp)
    k_region = _sign_hmac(k_date, cfg.region)
    k_service = _sign_hmac(k_region, "s3")
    k_signing = _sign_hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {
        "X-Amz-Content-Sha256": payload_hash,
        "X-Amz-Date": amz_date,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={cfg.access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if cfg.session_token:
        out["X-Amz-Security-Token"] = cfg.session_token
    return out


class S3ReadClient:
    def __init__(self, cfg: R2Config, *, timeout: int = HTTP_TIMEOUT_SEC) -> None:
        self.cfg = cfg
        self.timeout = timeout

    def _open(self, object_key: str | None, query_params: list[tuple[str, str]] | None = None):
        params = query_params or []
        if object_key is None:
            canonical_uri = "/" + _aws_quote(self.cfg.bucket, safe="-_.~")
        else:
            canonical_uri = "/" + _aws_quote(f"{self.cfg.bucket}/{object_key.lstrip('/')}", safe="/-_.~")
        qs = "&".join(
            f"{_aws_quote(k)}={_aws_quote(v)}" for k, v in sorted(params)
        )
        url = f"{self.cfg.endpoint}{canonical_uri}" + (f"?{qs}" if qs else "")
        headers = _sigv4_headers(self.cfg, "GET", canonical_uri, params)
        req = urllib.request.Request(url, headers=headers, method="GET")
        return urllib.request.urlopen(req, timeout=self.timeout)

    def list_objects(self, prefix: str) -> list[S3Object]:
        objects: list[S3Object] = []
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            params: list[tuple[str, str]] = [("list-type", "2"), ("prefix", prefix)]
            if token:
                params.append(("continuation-token", token))
            try:
                with self._open(None, params) as resp:
                    xml_bytes = resp.read(8 * 1024 * 1024)
            except urllib.error.HTTPError as exc:
                raise RuntimeError(f"S3 ListObjectsV2 failed with HTTP {exc.code}") from None
            except urllib.error.URLError as exc:
                raise RuntimeError(f"S3 ListObjectsV2 network error: {exc.reason}") from None

            root = ET.fromstring(xml_bytes)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag[: root.tag.index("}") + 1]
            for elem in root.findall(f"{ns}Contents"):
                k_el = elem.find(f"{ns}Key")
                lm_el = elem.find(f"{ns}LastModified")
                sz_el = elem.find(f"{ns}Size")
                if k_el is None or not k_el.text:
                    continue
                objects.append(
                    S3Object(
                        key=k_el.text,
                        last_modified=(lm_el.text or "") if lm_el is not None else "",
                        size=int(sz_el.text) if (sz_el is not None and sz_el.text) else 0,
                    )
                )
            trunc = root.find(f"{ns}IsTruncated")
            next_tok = root.find(f"{ns}NextContinuationToken")
            if trunc is not None and (trunc.text or "").lower() == "true" and next_tok is not None and next_tok.text:
                token = next_tok.text
            else:
                break
        return objects

    def get_bytes_bounded(self, object_key: str, max_bytes: int) -> bytes | None:
        try:
            with self._open(object_key) as resp:
                cl = resp.headers.get("Content-Length")
                if cl is not None and int(cl) > max_bytes:
                    raise RuntimeError(f"object exceeds {max_bytes} byte limit")
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise RuntimeError(f"object exceeded {max_bytes} byte limit while streaming")
                return data
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"S3 GET failed with HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"S3 GET network error: {exc.reason}") from None

    def download_file(self, object_key: str, dest: Path, *, max_bytes: int = ARCHIVE_MAX_BYTES) -> bool:
        try:
            with self._open(object_key) as resp:
                cl = resp.headers.get("Content-Length")
                if cl is not None and int(cl) > max_bytes:
                    raise RuntimeError(f"archive Content-Length {cl} exceeds {max_bytes} byte bound")
                total = 0
                with dest.open("wb") as out:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise RuntimeError(f"archive stream exceeded {max_bytes} byte bound")
                        out.write(chunk)
                return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise RuntimeError(f"S3 GET archive failed with HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"S3 GET archive network error: {exc.reason}") from None


def sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(64 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def discover_candidates(
    objects: list[S3Object],
    *,
    platform_name: str,
) -> list[PublishedCandidate]:
    """Extract canonical bucket-root published `test_db--template` candidates sorted newest-first."""
    base_dir = "outputs/"
    key_prefix = f"enact-outputs-{OUTPUT_SLUG}-{platform_name}-"
    rec_re = re.compile(rf"^{re.escape(key_prefix)}([0-9a-f]+)\.publish\.json$")
    arc_re = re.compile(rf"^{re.escape(key_prefix)}([0-9a-f]+)\.tar\.zst$")

    by_key: dict[str, dict[str, str | None]] = {}
    for obj in objects:
        if not obj.key.startswith(base_dir):
            continue
        name = obj.key[len(base_dir) :]
        if "/" in name:
            continue
        m_rec = rec_re.match(name)
        if m_rec:
            ck = f"{key_prefix}{m_rec.group(1)}"
            slot = by_key.setdefault(ck, {"lm": "", "rec": None, "arc": None})
            slot["rec"] = obj.key
            if obj.last_modified >= (slot["lm"] or ""):
                slot["lm"] = obj.last_modified
            continue
        m_arc = arc_re.match(name)
        if m_arc:
            ck = f"{key_prefix}{m_arc.group(1)}"
            slot = by_key.setdefault(ck, {"lm": "", "rec": None, "arc": None})
            slot["arc"] = obj.key
            if obj.last_modified >= (slot["lm"] or ""):
                slot["lm"] = obj.last_modified

    candidates = [
        PublishedCandidate(
            cache_key=ck,
            last_modified=slot["lm"] or "",
            record_key=slot["rec"],
            archive_key=slot["arc"],
        )
        for ck, slot in by_key.items()
    ]
    candidates.sort(key=lambda c: (c.last_modified, c.cache_key), reverse=True)
    return candidates


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"publisher record has duplicate field: {k!r}")
        out[k] = v
    return out


def verify_publisher_record(
    raw: bytes,
    *,
    expected_cache_key: str,
    expected_platform: str,
) -> tuple[str, str, int]:
    """Validate PublisherRecord JSON strictly (matching enact-core's PublisherRecord::parse + verify_for)."""
    if len(raw) > PUBLISHER_RECORD_MAX_BYTES:
        raise ValueError("publisher record exceeds max bytes")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_keys)
    if not isinstance(data, dict):
        raise ValueError("publisher record is not a JSON object")
    expected_fields = {
        "schema_version",
        "cache_key",
        "producer_scope",
        "platform",
        "archive_path",
        "sha256",
        "size_bytes",
        "source_revision",
        "run_id",
        "run_attempt",
    }
    keys = set(data)
    unknown = keys - expected_fields
    if unknown:
        raise ValueError(f"publisher record has unknown field(s): {sorted(unknown)}")
    missing = expected_fields - keys
    if missing:
        raise ValueError(f"publisher record missing required field(s): {sorted(missing)}")

    schema_version = data["schema_version"]
    if not _is_strict_int(schema_version) or schema_version != 1:
        raise ValueError(f"unsupported publisher record schema_version={schema_version!r}")
    if data["cache_key"] != expected_cache_key:
        raise ValueError("publisher record cache_key mismatch")
    if data["producer_scope"] != "test_db":
        raise ValueError(f"unexpected publisher record producer_scope={data['producer_scope']!r}")
    if data["platform"] != expected_platform:
        raise ValueError(f"publisher record platform mismatch: {data['platform']!r} != {expected_platform!r}")
    digest = data["sha256"]
    if not isinstance(digest, str) or not HEX64_RE.match(digest):
        raise ValueError("publisher record has invalid sha256")
    size_bytes = data["size_bytes"]
    if not _is_strict_int(size_bytes) or size_bytes <= 0 or size_bytes > ARCHIVE_MAX_BYTES:
        raise ValueError("publisher record has invalid size_bytes")
    source_revision = data["source_revision"]
    if not isinstance(source_revision, str):
        raise ValueError("publisher record source_revision must be a string")
    run_id = data["run_id"]
    if not _is_strict_int(run_id) or run_id < 0 or run_id > (1 << 64) - 1:
        raise ValueError("publisher record run_id must be a u64 integer")
    run_attempt = data["run_attempt"]
    if not _is_strict_int(run_attempt) or run_attempt < 0 or run_attempt > (1 << 32) - 1:
        raise ValueError("publisher record run_attempt must be a u32 integer")
    expected_archive_path = f"outputs/{expected_cache_key}.{digest}.tar.zst"
    if data["archive_path"] != expected_archive_path:
        raise ValueError("publisher record archive_path does not match immutable path")
    return expected_archive_path, digest, size_bytes


def _safe_extract_tar_stream(stream: io.BufferedIOBase, dest_dir: Path) -> None:
    allowed_prefixes = (".enact/state/pg-templates/v3", ".enact/state/outputs")
    dest_resolved = dest_dir.resolve()
    dir_modes: list[tuple[Path, int]] = []
    with tarfile.open(fileobj=stream, mode="r|*") as tf:
        for member in tf:
            raw_name = member.name
            if Path(raw_name).is_absolute() or "\\" in raw_name:
                raise ValueError(f"unsafe archive path: {member.name!r}")
            while raw_name.startswith("./"):
                raw_name = raw_name[2:]
            raw_name = raw_name.rstrip("/")
            if not raw_name or raw_name == ".":
                continue
            parts = Path(raw_name).parts
            if Path(raw_name).is_absolute() or ".." in parts:
                raise ValueError(f"unsafe archive path: {member.name!r}")
            if not any(raw_name == p or raw_name.startswith(p + "/") for p in allowed_prefixes):
                raise ValueError(f"archive member outside test_db outputs scope: {raw_name!r}")
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                raise ValueError(f"disallowed archive member type (non-regular/non-dir): {raw_name!r}")
            target = (dest_dir / raw_name).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f"archive member escapes staging root: {raw_name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                dir_modes.append((target, member.mode & 0o777))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(member)
                if src_f is None:
                    raise ValueError(f"missing regular file payload for {raw_name!r}")
                with src_f, target.open("wb") as out_f:
                    shutil.copyfileobj(src_f, out_f, 64 * 1024)
                os.chmod(target, member.mode & 0o777)
    # Apply directory permissions deepest-first so `enact ci host-outputs verify` sees exact
    # `Entry::Directory` mode bits (e.g. `0o700` from `mktemp -d` on `v3.<rand>`).
    for dpath, mode in sorted(dir_modes, key=lambda item: len(item[0].parts), reverse=True):
        os.chmod(dpath, mode)


def extract_tar_zst(archive_path: Path, dest_dir: Path) -> None:
    if _py_zstd is not None:
        with _py_zstd.open(archive_path, "rb") as zf:
            _safe_extract_tar_stream(zf, dest_dir)
        return
    # Fallback when run under Python < 3.14 without stdlib compression.zstd
    proc = subprocess.Popen(
        ["zstd", "-dc", str(archive_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    try:
        _safe_extract_tar_stream(proc.stdout, dest_dir)
    finally:
        proc.stdout.close()
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"zstd decompression failed (rc={rc}): {stderr.strip()}")


def verify_staged_output_manifest(
    enact_bin: str,
    stage_dir: Path,
    cache_key: str,
) -> None:
    env = os.environ.copy()
    env["ENACT_OUTPUTS_VERIFY_ROOT"] = str(stage_dir)
    env["ENACT_OUTPUTS_KEY"] = cache_key
    env["ENACT_OUTPUTS_PATHS"] = OUTPUT_PATHS
    proc = subprocess.run(
        [enact_bin, "ci", "host-outputs", "verify"],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        msg = detail[-1] if detail else f"rc={proc.returncode}"
        raise ValueError(f"enact host-outputs verify rejected {cache_key}: {msg}")


def verify_pg_snapshot_generation(gen_dir: Path, prior_key: str, *, expected_pg_major: int | None) -> None:
    for fname in SNAPSHOT_REQUIRED_FILES:
        fpath = gen_dir / fname
        if fpath.is_symlink() or not fpath.is_file() or fpath.stat().st_size == 0:
            raise ValueError(f"missing or empty snapshot file {fname}")

    lines = [ln.strip() for ln in (gen_dir / "manifest").read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(lines) < 4:
        raise ValueError("snapshot manifest truncated")
    header_parts = lines[0].split()
    expected_fmt = f"enact-test-template-v3:{prior_key}"
    if len(header_parts) != 2 or header_parts[0] != expected_fmt or not header_parts[1].startswith("pg"):
        raise ValueError(f"snapshot manifest header mismatch: {lines[0]!r}")
    if expected_pg_major is not None and header_parts[1] != f"pg{expected_pg_major}":
        raise ValueError(
            f"snapshot Postgres major mismatch: manifest has {header_parts[1]}, server is pg{expected_pg_major}"
        )

    listed: dict[str, str] = {}
    for ln in lines[1:]:
        parts = ln.split()
        if len(parts) != 2 or not HEX64_RE.match(parts[0]):
            raise ValueError(f"malformed snapshot manifest digest line: {ln!r}")
        listed[parts[1]] = parts[0]

    required_digests = ("postgres.dump", "persons.dump", "migrations.json")
    if set(listed) != set(required_digests):
        raise ValueError(f"snapshot manifest file set mismatch: {sorted(listed)}")
    for fname in required_digests:
        actual_sha, _ = sha256_file(gen_dir / fname)
        if actual_sha != listed[fname]:
            raise ValueError(f"snapshot digest mismatch for {fname}")


def find_pg_template_base(
    repo_root: Path,
    staged_v3_dir: Path,
    *,
    enact_bin: str,
) -> Path | None:
    env = os.environ.copy()
    env["ENACT_ENVIRONMENT_FILE"] = ".enact/env/py/enve.cue"
    env["ENACT_EXE"] = enact_bin
    proc = subprocess.run(
        [sys.executable, str(repo_root / "showcase/scripts/template_inputs.py"), "base", str(staged_v3_dir)],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return Path(out) if out else None


def promote_snapshot_atomically(
    gen_dir: Path,
    prior_key: str,
    snapshot_root: Path,
) -> bool:
    """Copy verified snapshot into `$SNAPSHOT_ROOT/v3/<prior_key>` atomically via temp sibling."""
    v3_root = snapshot_root / "v3"
    v3_root.mkdir(parents=True, exist_ok=True)
    target_key_dir = v3_root / prior_key
    if target_key_dir.exists():
        return False

    gen_name = gen_dir.name
    stage_tmp = Path(tempfile.mkdtemp(prefix=f".prior-{prior_key[:8]}-", dir=str(v3_root)))
    try:
        dst_gen = stage_tmp / gen_name
        dst_gen.mkdir(parents=True, exist_ok=True)
        for fname in SNAPSHOT_REQUIRED_FILES:
            shutil.copy2(gen_dir / fname, dst_gen / fname)
        (stage_tmp / "current-v3").write_text(f"{gen_name}\n", encoding="utf-8")
        try:
            os.rename(stage_tmp, target_key_dir)
        except OSError:
            if target_key_dir.exists():
                return False
            raise
        return True
    finally:
        if stage_tmp.exists():
            shutil.rmtree(stage_tmp, ignore_errors=True)


def restore_prior_template(
    *,
    repo_root: Path,
    snapshot_root: Path,
    template_key: str,
    client: S3ReadClient,
    enact_bin: str,
    platform_name: str,
    expected_pg_major: int | None = None,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> tuple[str, str] | None:
    """Try the newest verified published `test_db--template` outputs and promote the first exact/ancestor match."""
    list_prefix = f"outputs/enact-outputs-{OUTPUT_SLUG}-{platform_name}-"
    try:
        objects = client.list_objects(list_prefix)
    except Exception as exc:  # noqa: BLE001
        print(
            f"build_test_db_template.sh: prior test_db--template R2 list failed (prefix={list_prefix}, {exc}); falling back to cold rebuild",
            file=sys.stderr,
        )
        return None

    candidates = discover_candidates(objects, platform_name=platform_name)
    if not candidates:
        print(
            f"build_test_db_template.sh: no published test_db--template R2 outputs found (prefix={list_prefix}, listed={len(objects)}, candidates=0); falling back to cold rebuild",
            file=sys.stderr,
        )
        return None

    print(
        f"build_test_db_template.sh: prior test_db--template R2 scan (prefix={list_prefix}, listed={len(objects)}, candidates={len(candidates)})",
        file=sys.stderr,
    )

    for cand in candidates[:max_candidates]:
        with tempfile.TemporaryDirectory(prefix="enact-pg-prior-") as td:
            tmp_root = Path(td)
            archive_file = tmp_root / f"{cand.cache_key}.tar.zst"
            stage_dir = tmp_root / "stage"
            stage_dir.mkdir(parents=True, exist_ok=True)
            try:
                if cand.record_key is not None:
                    raw_rec = client.get_bytes_bounded(cand.record_key, PUBLISHER_RECORD_MAX_BYTES)
                    if raw_rec is None:
                        raise ValueError("publisher record vanished before download")
                    archive_rel, want_sha, want_size = verify_publisher_record(
                        raw_rec,
                        expected_cache_key=cand.cache_key,
                        expected_platform=platform_name,
                    )
                    if not client.download_file(archive_rel, archive_file, max_bytes=want_size):
                        raise ValueError("record-referenced immutable archive missing")
                    got_sha, got_size = sha256_file(archive_file)
                    if got_sha != want_sha or got_size != want_size:
                        raise ValueError(
                            f"record archive digest/size mismatch (got {got_size}B {got_sha[:12]} != {want_size}B {want_sha[:12]})"
                        )
                elif cand.archive_key is not None:
                    if not client.download_file(cand.archive_key, archive_file):
                        raise ValueError("published archive vanished before download")
                else:
                    raise ValueError("candidate has neither record nor archive")

                extract_tar_zst(archive_file, stage_dir)
                verify_staged_output_manifest(enact_bin, stage_dir, cand.cache_key)

                staged_v3 = stage_dir / ".enact/state/pg-templates/v3"
                if not staged_v3.is_dir():
                    raise ValueError("verified output lacks .enact/state/pg-templates/v3")

                base_gen = find_pg_template_base(repo_root, staged_v3, enact_bin=enact_bin)
                if base_gen is None or not base_gen.is_dir():
                    print(
                        f"build_test_db_template.sh: skipped verified prior {cand.cache_key} (not an ancestor of TEMPLATE_KEY={template_key[:12]})",
                        file=sys.stderr,
                    )
                    continue

                prior_key_dir = base_gen.parent
                prior_key = prior_key_dir.name
                gen_name = base_gen.name
                if not HEX64_RE.match(prior_key) or not GEN_RE.match(gen_name):
                    raise ValueError(f"invalid staged snapshot path {prior_key}/{gen_name}")
                cur_ptr = prior_key_dir / "current-v3"
                if cur_ptr.is_symlink() or not cur_ptr.is_file() or cur_ptr.read_text(encoding="utf-8").strip() != gen_name:
                    raise ValueError("staged current-v3 pointer mismatch")

                verify_pg_snapshot_generation(base_gen, prior_key, expected_pg_major=expected_pg_major)
                promote_snapshot_atomically(base_gen, prior_key, snapshot_root)

                if prior_key == template_key:
                    print(
                        f"build_test_db_template.sh: promoted exact-key verified prior R2 test_db--template {cand.cache_key} (TEMPLATE_KEY={prior_key}, skipping migrations)",
                        file=sys.stderr,
                    )
                    return ("exact", prior_key)
                print(
                    f"build_test_db_template.sh: staged verified prior R2 test_db--template ancestor {cand.cache_key} (TEMPLATE_KEY={prior_key} -> {template_key[:12]} for incremental top-up)",
                    file=sys.stderr,
                )
                return ("ancestor", prior_key)
            except Exception as exc:  # noqa: BLE001
                print(
                    f"build_test_db_template.sh: rejected prior R2 test_db--template {cand.cache_key}: {exc}",
                    file=sys.stderr,
                )
                continue

    print(
        f"build_test_db_template.sh: no usable verified prior R2 test_db--template output found (checked {min(len(candidates), max_candidates)} candidate(s)); falling back to cold rebuild",
        file=sys.stderr,
    )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restore newest verified prior R2 test_db--template output.")
    parser.add_argument("--snapshot-root", required=True, type=Path)
    parser.add_argument("--template-key", required=True)
    parser.add_argument("--pg-major", type=int, default=None)
    parser.add_argument("--platform", default=default_gha_platform())
    parser.add_argument("--max-candidates", type=int, default=DEFAULT_MAX_CANDIDATES)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    cfg = R2Config.from_env()
    if cfg is None:
        print(
            "build_test_db_template.sh: remote R2 S3 read config unavailable; falling back to cold rebuild",
            file=sys.stderr,
        )
        return 1

    enact_bin = os.environ.get("ENACT_EXE") or os.environ.get("ENACT_BIN") or shutil.which("enact") or "enact"
    client = S3ReadClient(cfg)
    outcome = restore_prior_template(
        repo_root=args.repo_root.resolve(),
        snapshot_root=args.snapshot_root,
        template_key=args.template_key,
        client=client,
        enact_bin=enact_bin,
        platform_name=args.platform,
        expected_pg_major=args.pg_major,
        max_candidates=args.max_candidates,
    )
    if outcome is None:
        return 1
    kind, key = outcome
    print(f"{kind} {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import datetime as dt
import hashlib
import http.server
import io
import json
import os
import platform as py_platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.parse
import xml.sax.saxutils as xml_escape
from pathlib import Path

try:
    from compression import zstd as _py_zstd
except ImportError:  # pragma: no cover
    _py_zstd = None

OVERLAY_DIR = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = OVERLAY_DIR / "showcase/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import restore_prior_test_db_template as MOD  # noqa: E402


def _find_enact_bin() -> str | None:
    for env_var in ("ENACT_EXE", "ENACT_BIN"):
        val = os.environ.get(env_var)
        if val and os.path.isfile(val) and os.access(val, os.X_OK):
            return val
    return shutil.which("enact")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FakeS3Server:
    """Minimal local HTTP S3 server verifying SigV4 headers, ListObjectsV2 pagination, and GET."""

    def __init__(self, bucket: str, access_key: str, secret_key: str) -> None:
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.page_size = 100
        self._server = self._start()

    def put(self, key: str, data: bytes, last_modified: str) -> None:
        self.objects[key] = (data, last_modified)

    @property
    def endpoint(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def _start(self) -> http.server.ThreadingHTTPServer:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                parent.requests.append(("GET", self.path, hdrs))

                auth = hdrs.get("authorization", "")
                if not auth.startswith(f"AWS4-HMAC-SHA256 Credential={parent.access_key}/"):
                    self.send_response(403)
                    self.end_headers()
                    return
                if not hdrs.get("x-amz-date") or not hdrs.get("x-amz-content-sha256"):
                    self.send_response(400)
                    self.end_headers()
                    return

                path = urllib.parse.unquote(parsed.path.lstrip("/"))
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

                if path == parent.bucket and qs.get("list-type") == ["2"]:
                    prefix = (qs.get("prefix") or [""])[0]
                    token = (qs.get("continuation-token") or [""])[0]
                    matched = sorted(k for k in parent.objects if k.startswith(prefix))
                    start = int(token) if token else 0
                    page = matched[start : start + parent.page_size]
                    truncated = start + parent.page_size < len(matched)
                    parts = [
                        '<?xml version="1.0" encoding="UTF-8"?>',
                        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
                        f"<Name>{xml_escape.escape(parent.bucket)}</Name>",
                        f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>",
                    ]
                    if truncated:
                        parts.append(f"<NextContinuationToken>{start + parent.page_size}</NextContinuationToken>")
                    for k in page:
                        data, lm = parent.objects[k]
                        parts.append(
                            "<Contents>"
                            f"<Key>{xml_escape.escape(k)}</Key>"
                            f"<LastModified>{xml_escape.escape(lm)}</LastModified>"
                            f"<Size>{len(data)}</Size>"
                            "</Contents>"
                        )
                    parts.append("</ListBucketResult>")
                    body = "".join(parts).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/xml")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                bucket_prefix = f"{parent.bucket}/"
                if path.startswith(bucket_prefix):
                    obj_key = path[len(bucket_prefix) :]
                    if obj_key in parent.objects:
                        data, _ = parent.objects[obj_key]
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return

                self.send_response(404)
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _make_tar_zst(files: dict[str, bytes], *, extra_symlink: tuple[str, str] | None = None) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            ti = tarfile.TarInfo(name=rel)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
        if extra_symlink is not None:
            link_name, link_target = extra_symlink
            ti = tarfile.TarInfo(name=link_name)
            ti.type = tarfile.SYMTYPE
            ti.linkname = link_target
            tf.addfile(ti)
    raw_tar = tar_buf.getvalue()
    if _py_zstd is not None:
        return _py_zstd.compress(raw_tar)
    proc = subprocess.run(["zstd", "-q", "-c"], input=raw_tar, capture_output=True, check=True)
    return proc.stdout


def _build_snapshot_files(
    template_key: str,
    gen: str,
    migrations_json: bytes,
    *,
    pg_major: int = 15,
    postgres_dump: bytes = b"PGDMP-postgres",
    persons_dump: bytes = b"PGDMP-persons",
    manifest_override: bytes | None = None,
) -> dict[str, bytes]:
    base = f".enact/state/pg-templates/v3/{template_key}"
    if manifest_override is None:
        manifest_text = (
            f"enact-test-template-v3:{template_key} pg{pg_major}\n"
            f"{_sha256_bytes(postgres_dump)}  postgres.dump\n"
            f"{_sha256_bytes(persons_dump)}  persons.dump\n"
            f"{_sha256_bytes(migrations_json)}  migrations.json\n"
        ).encode("utf-8")
    else:
        manifest_text = manifest_override
    return {
        f"{base}/current-v3": f"{gen}\n".encode("utf-8"),
        f"{base}/{gen}/manifest": manifest_text,
        f"{base}/{gen}/postgres.dump": postgres_dump,
        f"{base}/{gen}/persons.dump": persons_dump,
        f"{base}/{gen}/migrations.json": migrations_json,
    }


def _make_stub_enact(path: Path) -> Path:
    """Self-contained enact stub verifying host-outputs manifest + pg-template base semantics."""
    path.write_text(
        """#!/usr/bin/env python3
import hashlib, json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args[:3] == ["ci", "host-outputs", "verify"]:
    root = Path(os.environ["ENACT_OUTPUTS_VERIFY_ROOT"])
    cache_key = os.environ["ENACT_OUTPUTS_KEY"]
    key_file = root / ".enact/state/outputs/test_db--template.key"
    man_file = root / ".enact/state/outputs/test_db--template.manifest-v1.json"
    if not key_file.is_file() or not man_file.is_file():
        print("missing producer key or manifest", file=sys.stderr)
        sys.exit(1)
    key = key_file.read_text(encoding="utf-8").strip()
    if not cache_key.endswith("-" + key):
        print(f"key mismatch: {cache_key} vs {key}", file=sys.stderr)
        sys.exit(1)
    manifest = json.loads(man_file.read_text(encoding="utf-8"))
    if manifest.get("key") != key or manifest.get("version") != 1:
        print("manifest key/version mismatch", file=sys.stderr)
        sys.exit(1)
    expected_digests = manifest.get("file_sha256", {})
    v3_root = root / ".enact/state/pg-templates/v3"
    actual = {}
    for p in sorted(v3_root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            actual[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    if actual != expected_digests:
        print("manifest content digest mismatch", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)

if args[:3] == ["helper", "pg-template", "base"]:
    # Last positional arg is snapshot_root; read expected current migrations from repo marker.
    snap_root = Path(args[-1])
    current = json.loads((Path.cwd() / ".test-current-migrations.json").read_text(encoding="utf-8"))
    cur_seed = current["seed_fingerprint"]
    cur_migs = current["migrations"]
    best = None
    for key_dir in sorted(snap_root.iterdir()):
        ptr = key_dir / "current-v3"
        if not ptr.is_file():
            continue
        gen = ptr.read_text(encoding="utf-8").strip()
        gen_dir = key_dir / gen
        mig_path = gen_dir / "migrations.json"
        if not mig_path.is_file():
            continue
        m = json.loads(mig_path.read_text(encoding="utf-8"))
        if m.get("format") != 2 or m.get("seed_fingerprint") != cur_seed:
            continue
        cand_migs = m.get("migrations", {})
        if all(cur_migs.get(k) == v for k, v in cand_migs.items()):
            best = (len(cand_migs), gen_dir)
    if best is None:
        sys.exit(1)
    print(best[1])
    sys.exit(0)

print(f"unexpected enact invocation: {args}", file=sys.stderr)
sys.exit(2)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _with_stub_manifest(files: dict[str, bytes], output_key: str, platform_name: str) -> dict[str, bytes]:
    out = dict(files)
    digests = {k: _sha256_bytes(v) for k, v in sorted(files.items())}
    out[".enact/state/outputs/test_db--template.key"] = f"{output_key}\n".encode("utf-8")
    out[".enact/state/outputs/test_db--template.manifest-v1.json"] = json.dumps(
        {
            "version": 1,
            "platform": platform_name.lower(),
            "key": output_key,
            "paths": [".enact/state/pg-templates/v3"],
            "file_sha256": digests,
        }
    ).encode("utf-8")
    return out


class RestorePriorTestDbTemplateTest(unittest.TestCase):
    def test_dead_backend_templates_path_is_removed_from_build_script(self) -> None:
        script = (OVERLAY_DIR / "showcase/scripts/build_test_db_template.sh").read_text(encoding="utf-8")
        for forbidden in (
            "backend-templates",
            "ENACT_CACHE_PUBLIC_URL",
            "posthog-platform",
            "ENACT_BACKEND_TEMPLATES_VERSION",
            "cache-pack restore",
        ):
            self.assertNotIn(forbidden, script)
        self.assertIn("restore_prior_test_db_template.py", script)

    def test_r2_config_parses_bucket_and_never_uses_seaweedfs_aws_endpoint_url(self) -> None:
        # AWS_ENDPOINT_URL points at local SeaweedFS inside py/enve.cue and must NEVER be used for R2.
        cfg_no_ep = MOD.R2Config.from_env(
            {
                "ENACT_R2_BUCKET": "posthog-bucket",
                "AWS_ENDPOINT_URL": "http://127.0.0.1:8333",
                "AWS_ACCESS_KEY_ID": "akia",
                "AWS_SECRET_ACCESS_KEY": "secret",
            }
        )
        self.assertIsNone(cfg_no_ep)

        cfg_ok = MOD.R2Config.from_env(
            {
                "ENACT_R2_BUCKET": "posthog-bucket",
                "ENACT_CACHE_S3_ENDPOINT": "https://acct.r2.cloudflarestorage.com/",
                "AWS_ENDPOINT_URL": "http://127.0.0.1:8333",
                "AWS_ACCESS_KEY_ID": "akia",
                "AWS_SECRET_ACCESS_KEY": "secret",
            }
        )
        assert cfg_ok is not None
        self.assertEqual(cfg_ok.endpoint, "https://acct.r2.cloudflarestorage.com")
        self.assertEqual(cfg_ok.bucket, "posthog-bucket")
        self.assertEqual(cfg_ok.region, "auto")

        cfg_url = MOD.R2Config.from_env(
            {
                "ENACT_R2_BUCKET": "https://acct.r2.cloudflarestorage.com/posthog-bucket",
                "AWS_ACCESS_KEY_ID": "akia",
                "AWS_SECRET_ACCESS_KEY": "secret",
                "ENACT_CACHE_S3_PREFIX": "enact-cache",
            }
        )
        assert cfg_url is not None
        self.assertEqual(cfg_url.endpoint, "https://acct.r2.cloudflarestorage.com")
        self.assertEqual(cfg_url.bucket, "posthog-bucket")

    def test_four_mandatory_cases_with_sigv4_http_s3_and_disposable_staging(self) -> None:
        plat = MOD.default_gha_platform()
        key_exact = "a" * 64
        key_ancestor = "b" * 64
        key_diverged = "c" * 64
        key_bad_seed = "d" * 64
        out_exact = "11111111111111111111111111111111"
        out_anc = "22222222222222222222222222222222"
        out_div = "33333333333333333333333333333333"
        out_seed = "44444444444444444444444444444444"
        out_bad = "55555555555555555555555555555555"

        cur_manifest = {
            "format": 2,
            "seed_fingerprint": "seed-v1",
            "migrations": {
                "posthog/migrations/0001_init.py": "h1",
                "posthog/migrations/0002_new.py": "h2",
            },
        }
        anc_manifest = {
            "format": 2,
            "seed_fingerprint": "seed-v1",
            "migrations": {
                "posthog/migrations/0001_init.py": "h1",
            },
        }
        div_manifest = {
            "format": 2,
            "seed_fingerprint": "seed-v1",
            "migrations": {
                "posthog/migrations/0001_init.py": "h1",
                "posthog/migrations/0002_other_branch.py": "h9",
            },
        }
        bad_seed_manifest = {
            "format": 2,
            "seed_fingerprint": "seed-old",
            "migrations": {
                "posthog/migrations/0001_init.py": "h1",
            },
        }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            (repo / "showcase/scripts").mkdir(parents=True, exist_ok=True)
            shutil.copy2(SCRIPTS_DIR / "template_inputs.py", repo / "showcase/scripts/template_inputs.py")
            (repo / ".test-current-migrations.json").write_text(json.dumps(cur_manifest), encoding="utf-8")
            stub_enact = _make_stub_enact(root / "fake-enact")

            # --- Case 1: Exact key (record-backed .publish.json + immutable digest archive) ---
            srv = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
            try:
                ck_exact = f"enact-outputs-test_db--template-{plat}-{out_exact}"
                exact_files = _with_stub_manifest(
                    _build_snapshot_files(key_exact, "v3.ExAcT001", json.dumps(cur_manifest).encode()),
                    out_exact,
                    plat,
                )
                exact_arc = _make_tar_zst(exact_files)
                exact_sha = _sha256_bytes(exact_arc)
                rec_exact = json.dumps(
                    {
                        "schema_version": 1,
                        "cache_key": ck_exact,
                        "producer_scope": "test_db",
                        "platform": plat,
                        "archive_path": f"outputs/{ck_exact}.{exact_sha}.tar.zst",
                        "sha256": exact_sha,
                        "size_bytes": len(exact_arc),
                        "source_revision": "deadbeef" * 5,
                        "run_id": 42,
                        "run_attempt": 1,
                    }
                ).encode("utf-8")
                srv.put(f"outputs/{ck_exact}.publish.json", rec_exact, "2026-12-28T10:00:00Z")
                srv.put(f"outputs/{ck_exact}.{exact_sha}.tar.zst", exact_arc, "2026-12-28T10:00:00Z")

                snap1 = root / "snap-case1"
                client = MOD.S3ReadClient(
                    MOD.R2Config(srv.endpoint, "test-bkt", "auto", "AKIA_TEST", "SECRET_TEST_VALUE")
                )
                res1 = MOD.restore_prior_template(
                    repo_root=repo,
                    snapshot_root=snap1,
                    template_key=key_exact,
                    client=client,
                    enact_bin=str(stub_enact),
                    platform_name=plat,
                    expected_pg_major=15,
                )
                self.assertEqual(res1, ("exact", key_exact))
                self.assertEqual((snap1 / "v3" / key_exact / "current-v3").read_text().strip(), "v3.ExAcT001")
                self.assertTrue((snap1 / "v3" / key_exact / "v3.ExAcT001/postgres.dump").is_file())
            finally:
                srv.close()

            # --- Case 2: Older ancestor (direct archive, plus pagination across >1 page) ---
            srv = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
            srv.page_size = 1
            try:
                ck_anc = f"enact-outputs-test_db--template-{plat}-{out_anc}"
                anc_files = _with_stub_manifest(
                    _build_snapshot_files(key_ancestor, "v3.AnCeSt01", json.dumps(anc_manifest).encode()),
                    out_anc,
                    plat,
                )
                srv.put(f"outputs/{ck_anc}.tar.zst", _make_tar_zst(anc_files), "2026-12-28T09:00:00Z")
                # Also inject an unrelated pr-outputs object that must be ignored.
                srv.put(f"pr-outputs/{'f'*40}/{ck_anc}.tar.zst", b"untrusted", "2026-12-28T12:00:00Z")

                snap2 = root / "snap-case2"
                client = MOD.S3ReadClient(
                    MOD.R2Config(srv.endpoint, "test-bkt", "auto", "AKIA_TEST", "SECRET_TEST_VALUE")
                )
                res2 = MOD.restore_prior_template(
                    repo_root=repo,
                    snapshot_root=snap2,
                    template_key=key_exact,
                    client=client,
                    enact_bin=str(stub_enact),
                    platform_name=plat,
                    expected_pg_major=15,
                )
                self.assertEqual(res2, ("ancestor", key_ancestor))
                self.assertEqual((snap2 / "v3" / key_ancestor / "current-v3").read_text().strip(), "v3.AnCeSt01")
                self.assertFalse((snap2 / "v3" / key_exact).exists())
            finally:
                srv.close()

            # --- Case 3: Not an ancestor (diverged migration + mismatched seed fingerprint -> clean rebuild) ---
            srv = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
            try:
                ck_div = f"enact-outputs-test_db--template-{plat}-{out_div}"
                div_files = _with_stub_manifest(
                    _build_snapshot_files(key_diverged, "v3.DiVeRg01", json.dumps(div_manifest).encode()),
                    out_div,
                    plat,
                )
                srv.put(f"outputs/{ck_div}.tar.zst", _make_tar_zst(div_files), "2026-12-28T11:00:00Z")

                ck_seed = f"enact-outputs-test_db--template-{plat}-{out_seed}"
                seed_files = _with_stub_manifest(
                    _build_snapshot_files(key_bad_seed, "v3.SeEd0001", json.dumps(bad_seed_manifest).encode()),
                    out_seed,
                    plat,
                )
                srv.put(f"outputs/{ck_seed}.tar.zst", _make_tar_zst(seed_files), "2026-12-28T10:30:00Z")

                snap3 = root / "snap-case3"
                client = MOD.S3ReadClient(
                    MOD.R2Config(srv.endpoint, "test-bkt", "auto", "AKIA_TEST", "SECRET_TEST_VALUE")
                )
                res3 = MOD.restore_prior_template(
                    repo_root=repo,
                    snapshot_root=snap3,
                    template_key=key_exact,
                    client=client,
                    enact_bin=str(stub_enact),
                    platform_name=plat,
                    expected_pg_major=15,
                )
                self.assertIsNone(res3)
                self.assertFalse(snap3.exists(), "non-ancestor must never pollute snapshot_root")
            finally:
                srv.close()

            # --- Case 4: Damaged / unverified outputs (all failure modes -> rejected, clean rebuild) ---
            bad_cases: list[tuple[str, dict[str, bytes]]] = []
            ck_bad = f"enact-outputs-test_db--template-{plat}-{out_bad}"

            # 4a. Corrupt zstd bytes
            bad_cases.append(("corrupt_zstd", {f"outputs/{ck_bad}.tar.zst": b"not-valid-zstd"}))

            # 4b. Tampered file fails enact host-outputs verify
            tampered_files = _with_stub_manifest(
                _build_snapshot_files(key_ancestor, "v3.TaMpEr01", json.dumps(anc_manifest).encode()),
                out_bad,
                plat,
            )
            tampered_files[f".enact/state/pg-templates/v3/{key_ancestor}/v3.TaMpEr01/postgres.dump"] = b"TAMPERED"
            bad_cases.append(("tampered_output", {f"outputs/{ck_bad}.tar.zst": _make_tar_zst(tampered_files)}))

            # 4c. Missing producer manifest (unverified output)
            unverified_files = _build_snapshot_files(key_ancestor, "v3.UnVeR001", json.dumps(anc_manifest).encode())
            bad_cases.append(("missing_manifest", {f"outputs/{ck_bad}.tar.zst": _make_tar_zst(unverified_files)}))

            # 4d. Corrupt .publish.json record must NOT downgrade to sibling legacy .tar.zst
            good_anc_arc = _make_tar_zst(
                _with_stub_manifest(
                    _build_snapshot_files(key_ancestor, "v3.ReCoRd01", json.dumps(anc_manifest).encode()),
                    out_bad,
                    plat,
                )
            )
            bad_rec = json.dumps(
                {
                    "schema_version": 1,
                    "cache_key": ck_bad,
                    "producer_scope": "wrong_scope",
                    "platform": plat,
                    "archive_path": f"outputs/{ck_bad}.{'0'*64}.tar.zst",
                    "sha256": "0" * 64,
                    "size_bytes": 100,
                    "source_revision": "deadbeef" * 5,
                    "run_id": 1,
                    "run_attempt": 1,
                }
            ).encode("utf-8")
            bad_cases.append(
                (
                    "bad_record_no_downgrade",
                    {
                        f"outputs/{ck_bad}.publish.json": bad_rec,
                        f"outputs/{ck_bad}.tar.zst": good_anc_arc,
                    },
                )
            )

            # 4e. Symlink inside archive rejected fail-closed
            sym_arc = _make_tar_zst(
                _with_stub_manifest(
                    _build_snapshot_files(key_ancestor, "v3.SyMlNk01", json.dumps(anc_manifest).encode()),
                    out_bad,
                    plat,
                ),
                extra_symlink=(".enact/state/pg-templates/v3/evil-link", "/etc/passwd"),
            )
            bad_cases.append(("symlink_in_archive", {f"outputs/{ck_bad}.tar.zst": sym_arc}))

            # 4f. Wrong Postgres major version in snapshot manifest (pg14 vs server pg15)
            pg14_files = _with_stub_manifest(
                _build_snapshot_files(key_ancestor, "v3.Pg140001", json.dumps(anc_manifest).encode(), pg_major=14),
                out_bad,
                plat,
            )
            bad_cases.append(("pg_major_mismatch", {f"outputs/{ck_bad}.tar.zst": _make_tar_zst(pg14_files)}))

            for label, objs in bad_cases:
                with self.subTest(bad_case=label):
                    srv = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
                    try:
                        for k, v in objs.items():
                            srv.put(k, v, "2026-12-28T11:00:00Z")
                        snap_bad = root / f"snap-bad-{label}"
                        client = MOD.S3ReadClient(
                            MOD.R2Config(srv.endpoint, "test-bkt", "auto", "AKIA_TEST", "SECRET_TEST_VALUE")
                        )
                        res_bad = MOD.restore_prior_template(
                            repo_root=repo,
                            snapshot_root=snap_bad,
                            template_key=key_exact,
                            client=client,
                            enact_bin=str(stub_enact),
                            platform_name=plat,
                            expected_pg_major=15,
                        )
                        self.assertIsNone(res_bad, f"expected None for {label}")
                        self.assertFalse(snap_bad.exists(), f"snapshot_root must stay untouched on {label}")
                    finally:
                        srv.close()

    def test_cli_never_leaks_credentials_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["ENACT_R2_BUCKET"] = "secret-bucket-name"
            env["ENACT_CACHE_S3_ENDPOINT"] = "http://127.0.0.1:1"
            env["AWS_ACCESS_KEY_ID"] = "AKIA_SUPER_SECRET_KEY"
            env["AWS_SECRET_ACCESS_KEY"] = "VERY_SECRET_VALUE_999"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "restore_prior_test_db_template.py"),
                    "--snapshot-root",
                    str(Path(td) / "snaps"),
                    "--template-key",
                    "a" * 64,
                ],
                cwd=str(OVERLAY_DIR),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            combined = proc.stdout + proc.stderr
            self.assertNotIn("AKIA_SUPER_SECRET_KEY", combined)
            self.assertNotIn("VERY_SECRET_VALUE_999", combined)
            self.assertNotIn("secret-bucket-name", combined)

    def test_verify_publisher_record_matches_rust_exact_schema_and_types(self) -> None:
        """verify_publisher_record must enforce Rust PublisherRecord::parse exact field set & types."""
        plat = MOD.default_gha_platform()
        ck = f"enact-outputs-test_db--template-{plat}-{'1' * 32}"
        sha = "a" * 64
        valid = {
            "schema_version": 1,
            "cache_key": ck,
            "producer_scope": "test_db",
            "platform": plat,
            "archive_path": f"outputs/{ck}.{sha}.tar.zst",
            "sha256": sha,
            "size_bytes": 1234,
            "source_revision": "deadbeef" * 5,
            "run_id": 42,
            "run_attempt": 1,
        }
        # Baseline valid + u64/u32 boundary values pass.
        self.assertEqual(
            MOD.verify_publisher_record(json.dumps(valid).encode(), expected_cache_key=ck, expected_platform=plat),
            (f"outputs/{ck}.{sha}.tar.zst", sha, 1234),
        )
        bounds = dict(valid, run_id=(1 << 64) - 1, run_attempt=(1 << 32) - 1)
        self.assertEqual(
            MOD.verify_publisher_record(json.dumps(bounds).encode(), expected_cache_key=ck, expected_platform=plat),
            (f"outputs/{ck}.{sha}.tar.zst", sha, 1234),
        )

        bad_cases: list[tuple[str, dict[str, object]]] = [
            ("omit_all_provenance", {k: v for k, v in valid.items() if k not in ("source_revision", "run_id", "run_attempt")}),
            ("omit_source_revision", {k: v for k, v in valid.items() if k != "source_revision"}),
            ("omit_run_id", {k: v for k, v in valid.items() if k != "run_id"}),
            ("omit_run_attempt", {k: v for k, v in valid.items() if k != "run_attempt"}),
            ("unknown_extra_field", {**valid, "extra": 1}),
            ("schema_version_bool_true", {**valid, "schema_version": True}),
            ("schema_version_float", {**valid, "schema_version": 1.0}),
            ("schema_version_str", {**valid, "schema_version": "1"}),
            ("source_revision_none", {**valid, "source_revision": None}),
            ("source_revision_int", {**valid, "source_revision": 123}),
            ("run_id_bool", {**valid, "run_id": True}),
            ("run_id_float", {**valid, "run_id": 42.0}),
            ("run_id_negative", {**valid, "run_id": -1}),
            ("run_id_u64_overflow", {**valid, "run_id": 1 << 64}),
            ("run_id_str", {**valid, "run_id": "42"}),
            ("run_attempt_bool", {**valid, "run_attempt": True}),
            ("run_attempt_float", {**valid, "run_attempt": 1.0}),
            ("run_attempt_negative", {**valid, "run_attempt": -1}),
            ("run_attempt_u32_overflow", {**valid, "run_attempt": 1 << 32}),
            ("run_attempt_str", {**valid, "run_attempt": "1"}),
            ("size_bytes_bool", {**valid, "size_bytes": True}),
            ("size_bytes_float", {**valid, "size_bytes": 1234.0}),
            ("size_bytes_zero", {**valid, "size_bytes": 0}),
            ("size_bytes_negative", {**valid, "size_bytes": -1}),
        ]
        for label, payload in bad_cases:
            with self.subTest(bad_record=label):
                with self.assertRaises(ValueError, msg=f"expected ValueError for {label}"):
                    MOD.verify_publisher_record(
                        json.dumps(payload).encode("utf-8"),
                        expected_cache_key=ck,
                        expected_platform=plat,
                    )

        # Duplicate JSON key (matches Rust serde derived struct rejecting duplicate fields).
        dup_raw = (
            '{"schema_version":1,'
            f'"cache_key":"{ck}",'
            '"producer_scope":"test_db",'
            f'"platform":"{plat}",'
            f'"archive_path":"outputs/{ck}.{sha}.tar.zst",'
            f'"sha256":"{sha}",'
            '"size_bytes":1234,'
            f'"source_revision":"{"deadbeef" * 5}",'
            '"run_id":0,"run_id":42,'
            '"run_attempt":1}'
        ).encode("utf-8")
        with self.assertRaises(ValueError, msg="expected ValueError for duplicate JSON key"):
            MOD.verify_publisher_record(dup_raw, expected_cache_key=ck, expected_platform=plat)

    def test_malformed_record_never_falls_back_to_valid_legacy_archive(self) -> None:
        """A malformed .publish.json alongside a valid legacy .tar.zst must neither fall back nor promote."""
        plat = MOD.default_gha_platform()
        key_exact = "a" * 64
        out_key = "7" * 32
        ck = f"enact-outputs-test_db--template-{plat}-{out_key}"
        seed_fp = "f" * 64
        cur_manifest = {"format": 2, "seed_fingerprint": seed_fp, "migrations": {"posthog/migrations/0001_initial.py": "1" * 64}}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            (repo / "showcase/scripts").mkdir(parents=True)
            shutil.copy2(SCRIPTS_DIR / "template_inputs.py", repo / "showcase/scripts/template_inputs.py")
            cur_manifest_file = repo / ".test-current-migrations.json"
            cur_manifest_file.write_text(json.dumps(cur_manifest), encoding="utf-8")
            stub_enact = _make_stub_enact(root / "stub-enact")

            valid_legacy_arc = _make_tar_zst(
                _with_stub_manifest(
                    _build_snapshot_files(key_exact, "v3.LeGaCy01", json.dumps(cur_manifest).encode()),
                    out_key,
                    plat,
                )
            )
            valid_sha = hashlib.sha256(valid_legacy_arc).hexdigest()

            malformed_records = [
                (
                    "omitted_provenance_fields",
                    {
                        "schema_version": 1,
                        "cache_key": ck,
                        "producer_scope": "test_db",
                        "platform": plat,
                        "archive_path": f"outputs/{ck}.{valid_sha}.tar.zst",
                        "sha256": valid_sha,
                        "size_bytes": len(valid_legacy_arc),
                    },
                ),
                (
                    "bool_schema_version",
                    {
                        "schema_version": True,
                        "cache_key": ck,
                        "producer_scope": "test_db",
                        "platform": plat,
                        "archive_path": f"outputs/{ck}.{valid_sha}.tar.zst",
                        "sha256": valid_sha,
                        "size_bytes": len(valid_legacy_arc),
                        "source_revision": "deadbeef" * 5,
                        "run_id": 1,
                        "run_attempt": 1,
                    },
                ),
            ]
            for label, rec in malformed_records:
                with self.subTest(malformed_record=label):
                    srv = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
                    try:
                        srv.put(f"outputs/{ck}.publish.json", json.dumps(rec).encode("utf-8"), "2026-12-28T12:00:00Z")
                        # Place BOTH valid immutable AND valid legacy archives alongside the malformed record.
                        srv.put(f"outputs/{ck}.{valid_sha}.tar.zst", valid_legacy_arc, "2026-12-28T12:00:00Z")
                        srv.put(f"outputs/{ck}.tar.zst", valid_legacy_arc, "2026-12-28T12:00:00Z")

                        snap = root / f"snap-{label}"
                        client = MOD.S3ReadClient(
                            MOD.R2Config(srv.endpoint, "test-bkt", "auto", "AKIA_TEST", "SECRET_TEST_VALUE")
                        )
                        res = MOD.restore_prior_template(
                            repo_root=repo,
                            snapshot_root=snap,
                            template_key=key_exact,
                            client=client,
                            enact_bin=str(stub_enact),
                            platform_name=plat,
                            expected_pg_major=15,
                        )
                        self.assertIsNone(res, f"malformed record ({label}) must not promote")
                        self.assertFalse(snap.exists(), f"snapshot_root must remain untouched ({label})")
                        requested_paths = [p for _, p, _ in srv.requests]
                        self.assertFalse(
                            any(p.endswith(".tar.zst") for p in requested_paths),
                            f"malformed record must reject before fetching any archive ({label}): {requested_paths}",
                        )
                    finally:
                        srv.close()

    def test_bucket_root_outputs_ignores_s3_prefix_and_logs_counts(self) -> None:
        """Built outputs live at bucket root `outputs/...` (ignoring ENACT_CACHE_S3_PREFIX) and log prefix/listed/candidates."""
        import contextlib

        plat = "Linux"
        key_exact = "e" * 64
        out_key = "4b7e4811f8e2438517cb806b97750878"
        ck = f"enact-outputs-test_db--template-{plat}-{out_key}"
        seed_fp = "9" * 64
        cur_manifest = {"format": 2, "seed_fingerprint": seed_fp, "migrations": {"posthog/migrations/0001_initial.py": "1" * 64}}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            (repo / "showcase/scripts").mkdir(parents=True)
            shutil.copy2(SCRIPTS_DIR / "template_inputs.py", repo / "showcase/scripts/template_inputs.py")
            (repo / ".test-current-migrations.json").write_text(json.dumps(cur_manifest), encoding="utf-8")
            stub_enact = _make_stub_enact(root / "stub-enact")

            arc = _make_tar_zst(
                _with_stub_manifest(
                    _build_snapshot_files(key_exact, "v3.RoOt0001", json.dumps(cur_manifest).encode()),
                    out_key,
                    plat,
                )
            )
            arc_sha = hashlib.sha256(arc).hexdigest()
            rec = json.dumps(
                {
                    "schema_version": 1,
                    "cache_key": ck,
                    "producer_scope": "test_db",
                    "platform": plat,
                    "archive_path": f"outputs/{ck}.{arc_sha}.tar.zst",
                    "sha256": arc_sha,
                    "size_bytes": len(arc),
                    "source_revision": "deadbeef" * 5,
                    "run_id": 77,
                    "run_attempt": 1,
                }
            ).encode("utf-8")

            # 1. Bucket-root hit even when ENACT_CACHE_S3_PREFIX="enact-cache" is set in env.
            srv_hit = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
            try:
                srv_hit.put(f"outputs/{ck}.publish.json", rec, "2026-12-28T21:00:00Z")
                srv_hit.put(f"outputs/{ck}.{arc_sha}.tar.zst", arc, "2026-12-28T21:00:00Z")
                srv_hit.put(f"pr-outputs/{'a' * 40}/{ck}.tar.zst", b"untrusted-pr", "2026-12-28T21:30:00Z")
                srv_hit.put(f"enact-cache/outputs/{ck}.tar.zst", arc, "2026-12-28T21:30:00Z")
                cfg = MOD.R2Config.from_env(
                    {
                        "ENACT_R2_BUCKET": "test-bkt",
                        "ENACT_CACHE_S3_ENDPOINT": srv_hit.endpoint,
                        "ENACT_CACHE_S3_PREFIX": "enact-cache",
                        "AWS_ACCESS_KEY_ID": "AKIA_TEST",
                        "AWS_SECRET_ACCESS_KEY": "SECRET_TEST_VALUE",
                    }
                )
                assert cfg is not None
                snap_hit = root / "snap-hit"
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    res = MOD.restore_prior_template(
                        repo_root=repo,
                        snapshot_root=snap_hit,
                        template_key=key_exact,
                        client=MOD.S3ReadClient(cfg),
                        enact_bin=str(stub_enact),
                        platform_name=plat,
                        expected_pg_major=15,
                    )
                self.assertEqual(res, ("exact", key_exact))
                err_text = err_buf.getvalue()
                self.assertIn("prefix=outputs/enact-outputs-test_db--template-Linux-", err_text)
                self.assertIn("listed=2", err_text)
                self.assertIn("candidates=1", err_text)
                self.assertNotIn("test-bkt", err_text)
                self.assertNotIn("AKIA_TEST", err_text)
            finally:
                srv_hit.close()

            # 2. Negative test: valid archive ONLY under `enact-cache/outputs/...` + `pr-outputs/...` is ignored.
            srv_miss = _FakeS3Server("test-bkt", "AKIA_TEST", "SECRET_TEST_VALUE")
            try:
                srv_miss.put(f"enact-cache/outputs/{ck}.tar.zst", arc, "2026-12-28T21:00:00Z")
                srv_miss.put(f"pr-outputs/{'b' * 40}/{ck}.tar.zst", arc, "2026-12-28T21:00:00Z")
                cfg_miss = MOD.R2Config.from_env(
                    {
                        "ENACT_R2_BUCKET": "test-bkt",
                        "ENACT_CACHE_S3_ENDPOINT": srv_miss.endpoint,
                        "ENACT_CACHE_S3_PREFIX": "enact-cache",
                        "AWS_ACCESS_KEY_ID": "AKIA_TEST",
                        "AWS_SECRET_ACCESS_KEY": "SECRET_TEST_VALUE",
                    }
                )
                assert cfg_miss is not None
                snap_miss = root / "snap-miss"
                err_buf2 = io.StringIO()
                with contextlib.redirect_stderr(err_buf2):
                    res_miss = MOD.restore_prior_template(
                        repo_root=repo,
                        snapshot_root=snap_miss,
                        template_key=key_exact,
                        client=MOD.S3ReadClient(cfg_miss),
                        enact_bin=str(stub_enact),
                        platform_name=plat,
                        expected_pg_major=15,
                    )
                self.assertIsNone(res_miss)
                self.assertFalse(snap_miss.exists())
                err_text2 = err_buf2.getvalue()
                self.assertIn("prefix=outputs/enact-outputs-test_db--template-Linux-", err_text2)
                self.assertIn("listed=0", err_text2)
                self.assertIn("candidates=0", err_text2)
            finally:
                srv_miss.close()

    def test_extract_tar_zst_preserves_directory_modes_for_host_outputs_verify(self) -> None:
        """Directory mode bits (e.g. 0o700 from mktemp -d on v3.<rand>) must survive extraction."""
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            d1 = tarfile.TarInfo(name=".enact/state/pg-templates/v3/aaaa")
            d1.type = tarfile.DIRTYPE
            d1.mode = 0o755
            tf.addfile(d1)
            d2 = tarfile.TarInfo(name=".enact/state/pg-templates/v3/aaaa/v3.AbCd1234")
            d2.type = tarfile.DIRTYPE
            d2.mode = 0o700
            tf.addfile(d2)
            f1 = tarfile.TarInfo(name=".enact/state/pg-templates/v3/aaaa/v3.AbCd1234/manifest")
            payload = b"enact-test-template-v3:aaaa pg15\n"
            f1.size = len(payload)
            f1.mode = 0o644
            tf.addfile(f1, io.BytesIO(payload))
        raw = _py_zstd.compress(tar_buf.getvalue()) if _py_zstd is not None else subprocess.run(
            ["zstd", "-q", "-c"], input=tar_buf.getvalue(), capture_output=True, check=True
        ).stdout
        with tempfile.TemporaryDirectory() as td:
            arc = Path(td) / "out.tar.zst"
            stage = Path(td) / "stage"
            stage.mkdir()
            arc.write_bytes(raw)
            MOD.extract_tar_zst(arc, stage)
            gen_dir = stage / ".enact/state/pg-templates/v3/aaaa/v3.AbCd1234"
            self.assertEqual(gen_dir.stat().st_mode & 0o777, 0o700)

    def test_real_enact_binary_verify_and_pg_template_base_smoke(self) -> None:
        """If a real enact binary is available, prove real `enact ci host-outputs verify` rejects tampered archive."""
        enact_bin = _find_enact_bin()
        if enact_bin is None:
            self.skipTest("no real enact binary on PATH")
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td)
            (stage / ".enact/state/pg-templates/v3").mkdir(parents=True, exist_ok=True)
            (stage / ".enact/state/outputs").mkdir(parents=True, exist_ok=True)
            (stage / ".enact/state/outputs/test_db--template.key").write_text("deadbeef\n", encoding="utf-8")
            (stage / ".enact/state/outputs/test_db--template.manifest-v1.json").write_text(
                json.dumps({"version": 1, "platform": py_platform.system().lower(), "key": "deadbeef", "paths": [".enact/state/pg-templates/v3"], "digest": "0" * 64}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                MOD.verify_staged_output_manifest(
                    enact_bin, stage, f"enact-outputs-test_db--template-{MOD.default_gha_platform()}-deadbeef"
                )


if __name__ == "__main__":
    unittest.main()

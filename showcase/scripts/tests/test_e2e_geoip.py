"""Unit tests for E2E GeoIP MMDB_FILE_LOCATION and sidecar/pin validation."""

from __future__ import annotations

import hashlib
import importlib.util
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_OVERLAY = Path(__file__).resolve().parents[3]
_LIVE_PY = _OVERLAY / ".enact" / "e2e" / "live_posthog.py"
_SPEC = importlib.util.spec_from_file_location("live_posthog_geoip_test", _LIVE_PY)
assert _SPEC and _SPEC.loader
_LP = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _LP
_SPEC.loader.exec_module(_LP)

_GOOD = b"good-e2e-geoip-bytes"
_BAD = b"bad-e2e-geoip-bytes"
_GOOD_SHA = hashlib.sha256(_GOOD).hexdigest()
_DL_OK = (
    f"printf '%s' '{_GOOD.decode()}' > share/GeoLite2-City.mmdb\n"
    'printf \'%s\\n\' \'{ "date": "2026-12-26" }\' > share/GeoLite2-City.json\n'
    "echo downloaded >> downloaded.log"
)
_DL_NO_SIDECAR = f"printf '%s' '{_GOOD.decode()}' > share/GeoLite2-City.mmdb"
_DL_BAD_SHA = (
    f"printf '%s' '{_BAD.decode()}' > share/GeoLite2-City.mmdb\n"
    'printf \'%s\\n\' \'{ "date": "2026-12-26" }\' > share/GeoLite2-City.json'
)


def _make_repo(tmp: Path, download_body: str) -> Path:
    repo = tmp / "repo"
    (repo / "bin").mkdir(parents=True, exist_ok=True)
    (repo / "share").mkdir(parents=True, exist_ok=True)
    dl = repo / "bin" / "download-mmdb"
    dl.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{download_body}\n", encoding="utf-8")
    dl.chmod(dl.stat().st_mode | stat.S_IXUSR)
    return repo


class E2EGeoipTests(unittest.TestCase):
    def test_warm_workspace_mmdb_and_sidecar_reused_without_download(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = _make_repo(Path(d), _DL_BAD_SHA)
            (repo / "share" / "GeoLite2-City.mmdb").write_bytes(_GOOD)
            (repo / "share" / "GeoLite2-City.json").write_text('{ "date": "2026-12-26" }\n', encoding="utf-8")
            out = _LP.ensure_geoip(repo, {"ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual(out, repo / "share" / "GeoLite2-City.mmdb")
            self.assertEqual(out.read_bytes(), _GOOD)
            self.assertTrue((repo / "share" / "GeoLite2-City.json").is_file())
            self.assertFalse((repo / "downloaded.log").exists())

    def test_host_cache_reused_populates_mmdb_and_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, hc = _make_repo(tmp, _DL_BAD_SHA), tmp / "hc"
            (hc / "shared").mkdir(parents=True)
            (hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").write_bytes(_GOOD)
            out = _LP.ensure_geoip(repo, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual(out.read_bytes(), _GOOD)
            sidecar = repo / "share" / "GeoLite2-City.json"
            self.assertTrue(sidecar.is_file() and sidecar.stat().st_size > 0)
            self.assertFalse((repo / "downloaded.log").exists())

    def test_stale_mmdb_redownloaded_and_cached_with_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo, hc = _make_repo(tmp, _DL_OK), tmp / "hc"
            (repo / "share" / "GeoLite2-City.mmdb").write_bytes(_BAD)
            (repo / "share" / "GeoLite2-City.json").write_text("{}", encoding="utf-8")
            out = _LP.ensure_geoip(repo, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual(out.read_bytes(), _GOOD)
            self.assertTrue((repo / "share" / "GeoLite2-City.json").is_file())
            self.assertTrue((repo / "downloaded.log").is_file())
            self.assertEqual((hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").read_bytes(), _GOOD)
            self.assertTrue((hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.json").is_file())

    def test_missing_sidecar_or_bad_pin_fails_closed_and_cleans_up(self) -> None:
        for label, body, pattern in [
            ("missing_sidecar", _DL_NO_SIDECAR, "sidecar missing"),
            ("bad_pin", _DL_BAD_SHA, "failed pin verification"),
        ]:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                repo, hc = _make_repo(tmp, body), tmp / "hc"
                with self.assertRaisesRegex(RuntimeError, pattern):
                    _LP.ensure_geoip(repo, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
                self.assertFalse((repo / "share" / "GeoLite2-City.mmdb").exists())
                self.assertFalse((repo / "share" / "GeoLite2-City.json").exists())

    def test_pinned_sha_matches_ci_cue(self) -> None:
        ci_text = (_OVERLAY / ".enact" / "ci.cue").read_text(encoding="utf-8")
        m = re.search(r'pin_sha256:\s*"share/GeoLite2-City\.mmdb":\s*"([0-9a-f]{64})"', ci_text)
        assert m, "geolite2-mmdb pin_sha256 missing from .enact/ci.cue"
        self.assertEqual(m.group(1), _LP.PINNED_GEOIP_SHA256)

    def test_scripts_export_absolute_mmdb_file_location(self) -> None:
        live_sh = (_OVERLAY / "showcase" / "scripts" / "live_posthog.sh").read_text(encoding="utf-8")
        e2e_sh = (_OVERLAY / "showcase" / "scripts" / "run_e2e_tests.sh").read_text(encoding="utf-8")
        self.assertIn('MMDB_FILE_LOCATION="$(pwd)/share/GeoLite2-City.mmdb"', live_sh)
        self.assertIn('MMDB_FILE_LOCATION="$root/share/GeoLite2-City.mmdb"', e2e_sh)
        self.assertNotIn("../share/GeoLite2-City.mmdb", e2e_sh)
        self.assertIn('live_ensure_geoip "$root"', e2e_sh)

        # Verify evaluating the exact bash expression from a repo root yields an absolute existing path.
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve()
            mmdb = repo / "share" / "GeoLite2-City.mmdb"
            mmdb.parent.mkdir(parents=True)
            mmdb.write_bytes(_GOOD)
            out = subprocess.check_output(
                ["bash", "-euo", "pipefail", "-c", 'root="$1"; cd "$root"; env MMDB_FILE_LOCATION="$root/share/GeoLite2-City.mmdb" printenv MMDB_FILE_LOCATION', "_", str(repo)],
                text=True,
            ).strip()
            self.assertTrue(Path(out).is_absolute())
            self.assertEqual(Path(out), mmdb)
            self.assertTrue(Path(out).is_file())


if __name__ == "__main__":
    unittest.main()

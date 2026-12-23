"""Regression tests for pinned GeoLite2-City.mmdb verification in run_sharded_pytest.py."""

from __future__ import annotations

import hashlib
import importlib.util
import stat
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "run_sharded_pytest.py"
_SPEC = importlib.util.spec_from_file_location("run_sharded_pytest_geoip_test", _SCRIPT)
assert _SPEC and _SPEC.loader
_RSP = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _RSP
_SPEC.loader.exec_module(_RSP)

_GOOD = b"good-geoip-bytes"
_BAD = b"bad-geoip-bytes"
_GOOD_SHA = hashlib.sha256(_GOOD).hexdigest()
_DL_OK = (
    f"printf '%s' '{_GOOD.decode()}' > share/GeoLite2-City.mmdb\n"
    "touch share/GeoLite2-City.json\n"
    "echo downloaded >> downloaded.log"
)
_DL_BAD = f"printf '%s' '{_BAD.decode()}' > share/GeoLite2-City.mmdb\ntouch share/GeoLite2-City.json"
_DL_EMPTY = ": > share/GeoLite2-City.mmdb\ntouch share/GeoLite2-City.json"
_DL_MISSING = "touch share/GeoLite2-City.json"


def _make_ws(tmp: Path, script_body: str) -> Path:
    ws = tmp / "ws"
    (ws / "bin").mkdir(parents=True, exist_ok=True)
    (ws / "share").mkdir(parents=True, exist_ok=True)
    dl = ws / "bin" / "download-mmdb"
    dl.write_text(f"#!/bin/sh\n{script_body}\n")
    dl.chmod(dl.stat().st_mode | stat.S_IXUSR)
    return ws


class GeoipPinTests(unittest.TestCase):
    def test_stale_workspace_copy_is_replaced_and_cached(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            ws, hc = _make_ws(tmp, _DL_OK), tmp / "hc"
            (ws / "share" / "GeoLite2-City.mmdb").write_bytes(_BAD)
            (ws / "share" / "GeoLite2-City.json").write_text("{}")
            _RSP.ensure_needed_files(ws, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual((ws / "share" / "GeoLite2-City.mmdb").read_bytes(), _GOOD)
            self.assertEqual((hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").read_bytes(), _GOOD)
            self.assertTrue((ws / "downloaded.log").is_file())

    def test_legacy_unversioned_and_stale_versioned_host_cache_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            ws, hc = _make_ws(tmp, _DL_OK), tmp / "hc"
            (hc / "shared").mkdir(parents=True)
            (hc / "shared" / "GeoLite2-City.mmdb").write_bytes(_GOOD)
            (hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").write_bytes(_BAD)
            _RSP.ensure_needed_files(ws, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual((ws / "share" / "GeoLite2-City.mmdb").read_bytes(), _GOOD)
            self.assertTrue((ws / "downloaded.log").is_file())

    def test_matching_versioned_host_cache_reused_without_download(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            ws, hc = _make_ws(tmp, _DL_BAD), tmp / "hc"
            (hc / "shared").mkdir(parents=True)
            (hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").write_bytes(_GOOD)
            _RSP.ensure_needed_files(ws, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
            self.assertEqual((ws / "share" / "GeoLite2-City.mmdb").read_bytes(), _GOOD)
            self.assertFalse((ws / "downloaded.log").exists())

    def test_invalid_downloads_fail_clean_up_and_skip_host_cache(self) -> None:
        for label, body in [("mismatch", _DL_BAD), ("empty", _DL_EMPTY), ("missing", _DL_MISSING)]:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                ws, hc = _make_ws(tmp, body), tmp / "hc"
                with self.assertRaisesRegex(RuntimeError, "failed pin verification"):
                    _RSP.ensure_needed_files(ws, {"ENACT_HOST_CACHE": str(hc), "ENACT_GEOIP_SHA256": _GOOD_SHA})
                self.assertFalse((ws / "share" / "GeoLite2-City.mmdb").exists())
                self.assertFalse((ws / "share" / "GeoLite2-City.json").exists())
                self.assertFalse((hc / "shared" / f"GeoLite2-City-{_GOOD_SHA[:16]}.mmdb").exists())


if __name__ == "__main__":
    unittest.main()

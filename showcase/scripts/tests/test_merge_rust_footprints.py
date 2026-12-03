"""Unit tests for showcase/scripts/merge_rust_footprints.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "merge_rust_footprints.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class MergeRustFootprintsTest(unittest.TestCase):
    def test_merges_static_inputs_into_traced_and_unread_passed_targets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            static_map = tmp_path / "static_passed.json"
            static_map.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "outcomes": True,
                        "recorder": "rust_footprint.py/3",
                        "targets": {
                            "rust/capture/src/lib.rs": {
                                "files": ["rust/Cargo.toml", "rust/capture/src/lib.rs"],
                                "recorders": ["rust_footprint.py/3"],
                                "outcome": "partial",
                            },
                            "rust/common/types/src/lib.rs": {
                                "files": ["rust/Cargo.toml", "rust/common/types/src/lib.rs"],
                                "recorders": ["rust_footprint.py/3"],
                                "outcome": "partial",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            trace_map = tmp_path / "rust_capture_src_lib.rs.json"
            trace_map.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "outcomes": True,
                        "recorder": "enact-trace/6",
                        "targets": {
                            "rust/capture/src/lib.rs": {
                                "files": {"rust/capture": ["fixtures/event.json"]},
                                "recorders": ["enact-trace/6"],
                                "outcome": "complete",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"
            res = _run(
                "--static",
                str(static_map),
                "--recorder",
                "rust_footprint.py/3",
                "--out",
                str(out_dir),
                "--passed",
                "rust/capture/src/lib.rs",
                "--passed",
                "rust/common/types/src/lib.rs",
                str(trace_map),
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

            traced_out = json.loads((out_dir / trace_map.name).read_text(encoding="utf-8"))
            cap = traced_out["targets"]["rust/capture/src/lib.rs"]
            self.assertEqual(cap["recorders"], ["enact-trace/6", "rust_footprint.py/3"])
            self.assertEqual(cap["outcome"], "complete")
            self.assertEqual(
                cap["files"],
                [
                    "rust/Cargo.toml",
                    "rust/capture/fixtures/event.json",
                    "rust/capture/src/lib.rs",
                ],
            )

            passed_out = json.loads((out_dir / "rust_passed.json").read_text(encoding="utf-8"))
            types = passed_out["targets"]["rust/common/types/src/lib.rs"]
            self.assertEqual(types["recorders"], ["enact-trace/6", "rust_footprint.py/3"])
            self.assertEqual(types["outcome"], "complete")
            self.assertEqual(types["files"], ["rust/Cargo.toml", "rust/common/types/src/lib.rs"])

    def test_unread_passed_stays_partial_without_healthy_sibling_trace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            static_map = tmp_path / "static_passed.json"
            static_map.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "targets": {
                            "rust/common/types/src/lib.rs": {
                                "files": ["rust/common/types/src/lib.rs"],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"
            res = _run(
                "--static",
                str(static_map),
                "--recorder",
                "rust_footprint.py/3",
                "--out",
                str(out_dir),
                "--passed",
                "rust/common/types/src/lib.rs",
            )
            self.assertEqual(res.returncode, 0)
            passed_out = json.loads((out_dir / "rust_passed.json").read_text(encoding="utf-8"))
            types = passed_out["targets"]["rust/common/types/src/lib.rs"]
            self.assertEqual(types["recorders"], ["rust_footprint.py/3"])
            self.assertEqual(types["outcome"], "partial")

    def test_binary_alias_and_missing_target_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            static_map = tmp_path / "static_passed.json"
            static_map.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "targets": {
                            "rust/cymbal/src/lib.rs": {
                                "files": ["rust/cymbal/src/lib.rs"],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"
            res = _run(
                "--static",
                str(static_map),
                "--recorder",
                "rust_footprint.py/3",
                "--out",
                str(out_dir),
                "--binary",
                "rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs=rust/cymbal/src/lib.rs",
                "--passed",
                "rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs",
            )
            self.assertEqual(res.returncode, 0)
            passed_out = json.loads((out_dir / "rust_passed.json").read_text(encoding="utf-8"))
            self.assertIn(
                "rust/cymbal/src/modes/processing/stages/rate_limiting/limiter.rs",
                passed_out["targets"],
            )

            res_missing = _run(
                "--static",
                str(static_map),
                "--recorder",
                "rust_footprint.py/3",
                "--out",
                str(tmp_path / "out2"),
                "--passed",
                "rust/missing/src/lib.rs",
            )
            self.assertEqual(res_missing.returncode, 1)


if __name__ == "__main__":
    unittest.main()

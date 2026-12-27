"""Unit and portfolio-contract tests for showcase/scripts/collection_identity.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

OVERLAY_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parents[1]
PLUGINS_DIR = OVERLAY_ROOT / "showcase" / "pytest_plugins"
EXCLUSIONS_PATH = PLUGINS_DIR / "pytest_attested_exclusions.py"
ENACT_DIR = OVERLAY_ROOT / ".enact"
CI_CUE_PATH = ENACT_DIR / "ci.cue"

sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(PLUGINS_DIR))

import collection_identity as ci  # noqa: E402
import pytest_attested_exclusions as attested_plugin  # noqa: E402
import pytest_empty_operand_guard as guard_plugin  # noqa: E402


SYNTH_CONFTEST = """\
def _gate_vendor_credential_tests(config, items):
    if not is_ci():
        return
    keep = [i for i in items if i.get_closest_marker("requires_vendor_credentials") is None]
    items[:] = keep
"""

SYNTH_CLOUD_UTILS = """\
import os


def is_ci() -> bool:
    \"\"\"Whether running under GitHub Actions.\"\"\"
    return os.environ.get("GITHUB_ACTIONS") is not None
"""


def _mirror_recorder_digest(policies: dict[str, str], *, markexpr: str = "") -> str:
    """Mirror crates/enact-runner/recorders/python/pytest_footprint.py::_collection_identity_for."""
    clean_markexpr = markexpr.strip()
    effective = dict(policies)
    if clean_markexpr:
        raw_mark = json.dumps(
            {"kind": "markexpr", "markexpr": clean_markexpr, "ci": True},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        effective[f"markexpr:{clean_markexpr}"] = (
            f"sha256:{hashlib.sha256(raw_mark).hexdigest()}"
        )
    raw = json.dumps(
        {
            "schema": 1,
            "ci": True,
            "markexpr": clean_markexpr,
            "policies": sorted([pid, pdig] for pid, pdig in effective.items()),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


class TestCollectionIdentity(unittest.TestCase):
    def _write_synth_repo(self, tmp: Path) -> tuple[Path, Path]:
        posthog_dir = tmp / "posthog"
        posthog_dir.mkdir(parents=True, exist_ok=True)
        conftest = posthog_dir / "conftest.py"
        cloud_utils = posthog_dir / "cloud_utils.py"
        conftest.write_text(SYNTH_CONFTEST, encoding="utf-8")
        cloud_utils.write_text(SYNTH_CLOUD_UTILS, encoding="utf-8")
        return conftest, cloud_utils

    def test_matches_runtime_plugins_digest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conftest, cloud_utils = self._write_synth_repo(Path(td))
            script_digest = ci.compute_collection_identity(
                conftest,
                cloud_utils_path=cloud_utils,
                exclusions_path=EXCLUSIONS_PATH,
                ci=True,
            )

            # Simulate pytest_configure registering pytest_attested_exclusions and
            # pytest_empty_operand_guard computing the vendor gate policy digest.
            fake_config = SimpleNamespace(
                _enact_active_collection_policies={},
                _enact_attested_deselections={},
                option=SimpleNamespace(markexpr="", keyword="", deselect=None),
            )
            attested_plugin.pytest_configure(fake_config)
            self.assertEqual(
                fake_config._enact_active_collection_policies[attested_plugin.POLICY_ID],
                attested_plugin.POLICY_DIGEST,
            )
            with mock.patch("inspect.getsource", return_value=SYNTH_CONFTEST):
                vendor_dig = guard_plugin._vendor_gate_policy_digest(object(), True)
            fake_config._enact_active_collection_policies[
                guard_plugin.VENDOR_GATE_POLICY_ID
            ] = vendor_dig
            expected = _mirror_recorder_digest(
                fake_config._enact_active_collection_policies
            )
            self.assertEqual(script_digest, expected)

    def test_fail_closed_without_github_actions_or_missing_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            conftest, cloud_utils = self._write_synth_repo(tmp)
            with self.assertRaises(ValueError):
                ci.compute_collection_identity(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=EXCLUSIONS_PATH,
                    ci=False,
                )
            with self.assertRaises(FileNotFoundError):
                ci.compute_collection_identity(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=tmp / "missing_exclusions.py",
                    ci=True,
                )
            cloud_utils.write_text("def is_ci():\n    return True\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ci.compute_collection_identity(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=EXCLUSIONS_PATH,
                    ci=True,
                )

    def test_portfolio_contract_covers_all_run_sharded_pytest_components(self) -> None:
        ci_cue = CI_CUE_PATH.read_text(encoding="utf-8")
        # Extract _pyShardedComponents list.
        m = re.search(r"_pyShardedComponents:\s*\[(.*?)\]", ci_cue, re.DOTALL)
        self.assertIsNotNone(m, "_pyShardedComponents missing from .enact/ci.cue")
        declared = set(re.findall(r'"([^"]+)"', m.group(1)))

        # Every component invoking run_sharded_pytest must be covered.
        expected = set()
        for comp_file in sorted(ENACT_DIR.glob("comp_*.cue")):
            text = comp_file.read_text(encoding="utf-8")
            if "run_sharded_pytest.sh " in text:
                expected.add(comp_file.stem.removeprefix("comp_"))

        self.assertEqual(
            expected - declared,
            set(),
            f"components missing from _pyShardedComponents: {sorted(expected - declared)}",
        )
        # Ensure _pyCollectionIdentity lists pytest_attested_exclusions.py in inputs.
        m_ci = re.search(r"_pyCollectionIdentity:\s*\{(.*?)\n\}", ci_cue, re.DOTALL)
        self.assertIsNotNone(m_ci, "_pyCollectionIdentity missing from .enact/ci.cue")
        block = m_ci.group(1)
        for required_input in (
            "posthog/conftest.py",
            "posthog/cloud_utils.py",
            "showcase/scripts/collection_identity.py",
            "showcase/pytest_plugins/pytest_attested_exclusions.py",
        ):
            self.assertIn(f'"{required_input}"', block)

    def test_cli_exits_nonzero_without_github_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conftest, cloud_utils = self._write_synth_repo(Path(td))
            env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "collection_identity.py"),
                    "--conftest",
                    str(conftest),
                    "--cloud-utils",
                    str(cloud_utils),
                    "--exclusions",
                    str(EXCLUSIONS_PATH),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()

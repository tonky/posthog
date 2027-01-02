"""Unit and portfolio-contract tests for showcase/scripts/collection_identity.py (`schema: 2`)."""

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
import collection_identity_inputs as ci_inputs  # noqa: E402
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

SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _mirror_recorder_digest(
    policies: dict[str, str],
    *,
    inputs_digest: str,
    mode_independent: set[str],
    ci_active: bool,
    markexpr: str = "",
) -> str:
    """Mirror `crates/enact-runner/recorders/python/pytest_footprint.py` `schema: 2` formula."""
    clean_markexpr = markexpr.strip()
    effective = dict(policies)
    if clean_markexpr:
        raw_mark = json.dumps(
            {"kind": "markexpr", "markexpr": clean_markexpr, "ci": bool(ci_active)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        effective[f"markexpr:{clean_markexpr}"] = (
            f"sha256:{hashlib.sha256(raw_mark).hexdigest()}"
        )
    payload: dict[str, object] = {
        "schema": 2,
        "markexpr": clean_markexpr,
        "collection_inputs": inputs_digest,
        "policies": sorted([pid, pdig] for pid, pdig in effective.items()),
    }
    if not all(pid in mode_independent for pid in effective):
        payload["ci"] = bool(ci_active)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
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

    def test_ci_mode_emits_three_schema2_digests_matching_runtime_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conftest, cloud_utils = self._write_synth_repo(Path(td))
            digests = ci.compute_collection_identities(
                conftest,
                cloud_utils_path=cloud_utils,
                exclusions_path=EXCLUSIONS_PATH,
                repo_root=OVERLAY_ROOT,
                ci=True,
                vendor_credential_tests=None,
            )
            self.assertEqual(len(digests), 3)
            self.assertEqual(len(set(digests)), 3)
            for dig in digests:
                self.assertRegex(dig, SHA256_RE)

            # Simulate pytest_configure on both plugins (order: guard then attested).
            fake_config = SimpleNamespace(
                _enact_active_collection_policies={},
                _enact_attested_deselections={},
                rootpath=OVERLAY_ROOT,
                option=SimpleNamespace(markexpr="", keyword="", deselect=None),
            )
            guard_plugin.pytest_configure(fake_config)
            attested_plugin.pytest_configure(fake_config)

            self.assertEqual(
                fake_config._enact_active_collection_policies[attested_plugin.POLICY_ID],
                attested_plugin.POLICY_DIGEST,
            )
            # Quarantine policy is mode-independent; vendor gate MUST NOT be.
            self.assertIn(
                attested_plugin.POLICY_ID, fake_config._enact_mode_independent_policies
            )
            self.assertNotIn(
                guard_plugin.VENDOR_GATE_POLICY_ID,
                fake_config._enact_mode_independent_policies,
            )

            expected_inputs_digest = ci_inputs.compute_collection_inputs_digest(
                OVERLAY_ROOT,
                file_overrides={
                    "posthog/conftest.py": conftest,
                    "posthog/cloud_utils.py": cloud_utils,
                },
            )
            # Plugin on real repo computes the exact same digest as the helper.
            self.assertEqual(
                fake_config._enact_collection_inputs_digest,
                ci_inputs.compute_collection_inputs_digest(OVERLAY_ROOT),
            )

            with mock.patch("inspect.getsource", return_value=SYNTH_CONFTEST):
                vendor_dig = guard_plugin._vendor_gate_policy_digest(object(), True)

            q_only = _mirror_recorder_digest(
                {attested_plugin.POLICY_ID: attested_plugin.POLICY_DIGEST},
                inputs_digest=expected_inputs_digest,
                mode_independent=fake_config._enact_mode_independent_policies,
                ci_active=True,
            )
            v_only = _mirror_recorder_digest(
                {guard_plugin.VENDOR_GATE_POLICY_ID: vendor_dig},
                inputs_digest=expected_inputs_digest,
                mode_independent=fake_config._enact_mode_independent_policies,
                ci_active=True,
            )
            both = _mirror_recorder_digest(
                {
                    attested_plugin.POLICY_ID: attested_plugin.POLICY_DIGEST,
                    guard_plugin.VENDOR_GATE_POLICY_ID: vendor_dig,
                },
                inputs_digest=expected_inputs_digest,
                mode_independent=fake_config._enact_mode_independent_policies,
                ci_active=True,
            )
            self.assertEqual(digests, [q_only, v_only, both])

            # Non-CI mode emits ONLY quarantine-only, byte-identical to CI quarantine-only.
            non_ci_digests = ci.compute_collection_identities(
                conftest,
                cloud_utils_path=cloud_utils,
                exclusions_path=EXCLUSIONS_PATH,
                repo_root=OVERLAY_ROOT,
                ci=False,
                vendor_credential_tests=None,
            )
            self.assertEqual(non_ci_digests, [q_only])

    def test_plugins_agree_on_inputs_digest_and_preserve_mode_independent_set(self) -> None:
        cfg_a = SimpleNamespace(rootpath=OVERLAY_ROOT)
        cfg_b = SimpleNamespace(rootpath=OVERLAY_ROOT)
        attested_plugin.pytest_configure(cfg_a)
        guard_plugin.pytest_configure(cfg_b)
        helper_digest = ci_inputs.compute_collection_inputs_digest(OVERLAY_ROOT)
        self.assertEqual(cfg_a._enact_collection_inputs_digest, helper_digest)
        self.assertEqual(cfg_b._enact_collection_inputs_digest, helper_digest)
        self.assertEqual(
            cfg_a._enact_mode_independent_policies, {attested_plugin.POLICY_ID}
        )
        self.assertEqual(cfg_b._enact_mode_independent_policies, set())

        # Pre-existing mode-independent entries from another plugin must be preserved.
        cfg_c = SimpleNamespace(
            rootpath=OVERLAY_ROOT,
            _enact_mode_independent_policies={"other-plugin"},
        )
        attested_plugin.pytest_configure(cfg_c)
        guard_plugin.pytest_configure(cfg_c)
        self.assertEqual(
            cfg_c._enact_mode_independent_policies,
            {"other-plugin", attested_plugin.POLICY_ID},
        )

        # Missing input leaves _enact_collection_inputs_digest unset (fail closed).
        with tempfile.TemporaryDirectory() as td:
            cfg_missing = SimpleNamespace(rootpath=Path(td))
            attested_plugin.pytest_configure(cfg_missing)
            guard_plugin.pytest_configure(cfg_missing)
            self.assertIsNone(
                getattr(cfg_missing, "_enact_collection_inputs_digest", None)
            )

    def test_is_ci_mirrors_github_actions_is_not_none(self) -> None:
        self.assertFalse(ci_inputs.is_ci_env({}))
        self.assertTrue(ci_inputs.is_ci_env({"GITHUB_ACTIONS": ""}))
        self.assertTrue(ci_inputs.is_ci_env({"GITHUB_ACTIONS": "false"}))
        self.assertTrue(ci_inputs.is_ci_env({"GITHUB_ACTIONS": "true"}))
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}, clear=True):
            self.assertTrue(guard_plugin._is_ci())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(guard_plugin._is_ci())

    def test_fail_closed_on_vendor_env_without_ci_or_missing_or_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            conftest, cloud_utils = self._write_synth_repo(tmp)
            with self.assertRaises(ValueError):
                ci.compute_collection_identities(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=EXCLUSIONS_PATH,
                    repo_root=OVERLAY_ROOT,
                    ci=False,
                    vendor_credential_tests="snowflake",
                )
            with self.assertRaises(ValueError):
                ci.compute_collection_identities(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=EXCLUSIONS_PATH,
                    repo_root=OVERLAY_ROOT,
                    ci=False,
                    vendor_credential_tests="",
                )
            with self.assertRaises(FileNotFoundError):
                ci.compute_collection_identities(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=tmp / "missing_exclusions.py",
                    repo_root=OVERLAY_ROOT,
                    ci=True,
                )
            cloud_utils.write_text("def is_ci():\n    return True\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ci.compute_collection_identities(
                    conftest,
                    cloud_utils_path=cloud_utils,
                    exclusions_path=EXCLUSIONS_PATH,
                    repo_root=OVERLAY_ROOT,
                    ci=True,
                )

    def test_portfolio_contract_inputs_match_ci_cue_and_cover_all_components(self) -> None:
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

        # _pyCollectionIdentity.inputs in .enact/ci.cue must equal Python canonical list.
        m_ci = re.search(
            r"_pyCollectionIdentity:\s*\{.*?inputs:\s*\[(.*?)\]",
            ci_cue,
            re.DOTALL,
        )
        self.assertIsNotNone(m_ci, "_pyCollectionIdentity.inputs missing from .enact/ci.cue")
        cue_inputs = re.findall(r'"([^"]+)"', m_ci.group(1))
        self.assertEqual(cue_inputs, list(ci_inputs.COLLECTION_INPUTS))

        # pyproject.toml must remain free of [tool.pytest...] sections while omitted.
        pyproject_text = (OVERLAY_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIsNone(
            re.search(r"^\[+tool\.pytest", pyproject_text, re.MULTILINE),
            "pyproject.toml gained [tool.pytest...]; hash only pytest settings and add to canonical inputs",
        )

        # .enact/root.cue ci-infra.watch_paths must include both producer and shared inputs helper.
        root_cue = (ENACT_DIR / "root.cue").read_text(encoding="utf-8")
        m_ci_infra = re.search(
            r'"ci-infra":\s*\{.*?watch_paths:\s*\[(.*?)\]',
            root_cue,
            re.DOTALL,
        )
        self.assertIsNotNone(m_ci_infra, "ci-infra.watch_paths missing from .enact/root.cue")
        watch_paths = re.findall(r'"([^"]+)"', m_ci_infra.group(1))
        self.assertIn("showcase/scripts/collection_identity.py", watch_paths)
        self.assertIn("showcase/scripts/collection_identity_inputs.py", watch_paths)

    def test_cli_non_ci_emits_one_line_and_fails_with_vendor_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conftest, cloud_utils = self._write_synth_repo(Path(td))
            base_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("GITHUB_ACTIONS", "POSTHOG_VENDOR_CREDENTIAL_TESTS")
            }
            proc_ok = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "collection_identity.py"),
                    "--conftest",
                    str(conftest),
                    "--cloud-utils",
                    str(cloud_utils),
                    "--exclusions",
                    str(EXCLUSIONS_PATH),
                    "--repo-root",
                    str(OVERLAY_ROOT),
                ],
                env=base_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            lines = proc_ok.stdout.splitlines()
            self.assertEqual(len(lines), 1)
            self.assertRegex(lines[0], SHA256_RE)

            vendor_env = dict(base_env, POSTHOG_VENDOR_CREDENTIAL_TESTS="snowflake")
            proc_fail = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "collection_identity.py"),
                    "--conftest",
                    str(conftest),
                    "--cloud-utils",
                    str(cloud_utils),
                    "--exclusions",
                    str(EXCLUSIONS_PATH),
                    "--repo-root",
                    str(OVERLAY_ROOT),
                ],
                env=vendor_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_fail.returncode, 0)
            self.assertEqual(proc_fail.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()

"""Verify CI binary pin consistency across .enact/ci.cue, ci.yml, and enact-promote.yml."""

from __future__ import annotations

import hashlib
import pathlib
import re
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


class TestEnactPromotePin(unittest.TestCase):
    def test_ci_binary_pin_and_promote_pins_match(self) -> None:
        ci_cue_text = (REPO_ROOT / ".enact/ci.cue").read_text(encoding="utf-8")
        ci_yml_bytes = (REPO_ROOT / ".github/workflows/ci.yml").read_bytes()
        ci_yml_text = ci_yml_bytes.decode("utf-8")

        ci_binaries_cue = REPO_ROOT / ".enact/ci_binaries.cue"
        fetch_script = REPO_ROOT / "showcase/scripts/fetch_enact_bins.sh"
        delegated = "showcase/scripts/fetch_enact_bins.sh" in ci_cue_text and fetch_script.is_file()
        if delegated:
            pin_source = fetch_script.read_text(encoding="utf-8")
            pin_label = "showcase/scripts/fetch_enact_bins.sh"
        elif ci_binaries_cue.is_file():
            pin_source = ci_binaries_cue.read_text(encoding="utf-8")
            pin_label = ".enact/ci_binaries.cue"
        else:
            pin_source = ci_cue_text
            pin_label = ".enact/ci.cue"

        cue_tag_m = re.search(
            r'tag="(enact-bin-[0-9a-f]+(?:-cb-[0-9a-f]+)?(?:-[a-z0-9]+)?)"', pin_source
        )
        x86_block_m = re.search(
            r'P=linux-x86_64[;\s]+S_enact="([0-9a-f]{64})"', pin_source
        )
        arm_block_m = re.search(
            r'P=linux-aarch64[;\s]+S_enact="([0-9a-f]{64})"', pin_source
        )
        self.assertIsNotNone(cue_tag_m, f"{pin_label} missing binary tag")
        self.assertIsNotNone(x86_block_m, f"{pin_label} missing x86_64 S_enact sha256")
        self.assertIsNotNone(arm_block_m, f"{pin_label} missing aarch64 S_enact sha256")
        assert cue_tag_m and x86_block_m and arm_block_m
        if delegated:
            self.assertIn("bash showcase/scripts/fetch_enact_bins.sh", ci_yml_text)
        else:
            self.assertIn(cue_tag_m.group(1), ci_yml_text)
            self.assertIn(x86_block_m.group(1), ci_yml_text)
            self.assertIn(arm_block_m.group(1), ci_yml_text)

        promote_path = REPO_ROOT / ".github/workflows/enact-promote.yml"
        if promote_path.exists():
            promote_text = promote_path.read_text(encoding="utf-8")
            tag_m = re.search(r"ENACT_BIN_TAG:\s*(\S+)", promote_text)
            sha_m = re.search(r"ENACT_BIN_SHA256:\s*([0-9a-f]{64})", promote_text)
            wf_m = re.search(r"ENACT_WORKFLOW_SHA256:\s*sha256:([0-9a-f]{64})", promote_text)
            self.assertIsNotNone(tag_m, "enact-promote.yml missing ENACT_BIN_TAG")
            self.assertIsNotNone(sha_m, "enact-promote.yml missing ENACT_BIN_SHA256")
            self.assertIsNotNone(wf_m, "enact-promote.yml missing ENACT_WORKFLOW_SHA256")
            assert tag_m and sha_m and wf_m
            self.assertEqual(tag_m.group(1), cue_tag_m.group(1))
            self.assertEqual(sha_m.group(1), x86_block_m.group(1))
            self.assertEqual(wf_m.group(1), hashlib.sha256(ci_yml_bytes).hexdigest())


if __name__ == "__main__":
    unittest.main()

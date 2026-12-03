"""Verify CI binary pin consistency across .enact/ci.cue, ci.yml, and enact-promote.yml."""

from __future__ import annotations

import hashlib
import pathlib
import re


REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_ci_binary_pin_and_promote_pins_match() -> None:
    ci_cue_text = (REPO_ROOT / ".enact/ci.cue").read_text(encoding="utf-8")
    ci_yml_bytes = (REPO_ROOT / ".github/workflows/ci.yml").read_bytes()
    ci_yml_text = ci_yml_bytes.decode("utf-8")

    cue_tag_m = re.search(r'tag="(enact-bin-[0-9a-f]+)"', ci_cue_text)
    x86_block_m = re.search(
        r'P=linux-x86_64\s+S_enact="([0-9a-f]{64})"', ci_cue_text
    )
    assert cue_tag_m and x86_block_m, (
        ".enact/ci.cue missing binary tag or x86_64 S_enact sha256"
    )
    assert cue_tag_m.group(1) in ci_yml_text, (
        f".github/workflows/ci.yml does not reference pinned tag {cue_tag_m.group(1)}"
    )
    assert x86_block_m.group(1) in ci_yml_text, (
        f".github/workflows/ci.yml does not reference pinned x86_64 sha256 {x86_block_m.group(1)}"
    )

    promote_path = REPO_ROOT / ".github/workflows/enact-promote.yml"
    if promote_path.exists():
        promote_text = promote_path.read_text(encoding="utf-8")
        tag_m = re.search(r"ENACT_BIN_TAG:\s*(\S+)", promote_text)
        sha_m = re.search(r"ENACT_BIN_SHA256:\s*([0-9a-f]{64})", promote_text)
        wf_m = re.search(r"ENACT_WORKFLOW_SHA256:\s*sha256:([0-9a-f]{64})", promote_text)
        assert tag_m and sha_m and wf_m, "enact-promote.yml missing pinned tag/sha256/workflow_sha256"
        assert tag_m.group(1) == cue_tag_m.group(1), (
            f"enact-promote.yml tag {tag_m.group(1)} != .enact/ci.cue tag {cue_tag_m.group(1)}"
        )
        assert sha_m.group(1) == x86_block_m.group(1), (
            f"enact-promote.yml sha256 {sha_m.group(1)} != .enact/ci.cue x86_64 S_enact sha256 {x86_block_m.group(1)}"
        )
        actual_ci_sha = hashlib.sha256(ci_yml_bytes).hexdigest()
        assert wf_m.group(1) == actual_ci_sha, (
            f"enact-promote.yml ENACT_WORKFLOW_SHA256 {wf_m.group(1)} != actual ci.yml sha256 {actual_ci_sha}"
        )

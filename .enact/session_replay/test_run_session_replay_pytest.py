"""Unit tests for `.enact/session_replay/run_session_replay_pytest.py`."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_STAGE_DIR = Path(__file__).resolve().parent
_WRAPPER_PATH = _STAGE_DIR / "run_session_replay_pytest.py"
_SPEC = importlib.util.spec_from_file_location("run_session_replay_pytest", _WRAPPER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

_CANDIDATE_RSP_PATHS = [
    _STAGE_DIR.parents[1] / "showcase/scripts/run_sharded_pytest.py"
    if len(_STAGE_DIR.parents) >= 2
    else Path("/nonexistent"),
]
_RSP_PATH = next((p for p in _CANDIDATE_RSP_PATHS if p.is_file()), None)
if _RSP_PATH is None:
    raise FileNotFoundError(
        f"Expected showcase/scripts/run_sharded_pytest.py relative to {_STAGE_DIR}"
    )
_RSP_SPEC = importlib.util.spec_from_file_location("run_sharded_pytest_ref", _RSP_PATH)
assert _RSP_SPEC is not None and _RSP_SPEC.loader is not None
_RSP = importlib.util.module_from_spec(_RSP_SPEC)
sys.modules[_RSP_SPEC.name] = _RSP
_RSP_SPEC.loader.exec_module(_RSP)

_GUARD_PATH = _RSP_PATH.parents[1] / "pytest_plugins/pytest_empty_operand_guard.py"
_GUARD_SPEC = importlib.util.spec_from_file_location("pytest_empty_operand_guard_ref", _GUARD_PATH)
assert _GUARD_SPEC is not None and _GUARD_SPEC.loader is not None
_GUARD = importlib.util.module_from_spec(_GUARD_SPEC)
sys.modules[_GUARD_SPEC.name] = _GUARD
_GUARD_SPEC.loader.exec_module(_GUARD)


def _select_bucket_nodeids(bucket: tuple[str, ...], all_nodeids: list[str]) -> list[str]:
    deselects: list[str] = []
    operands: list[str] = []
    for tok in bucket:
        if tok.startswith("--deselect="):
            deselects.append(tok.split("=", 1)[1])
        elif not tok.startswith("-"):
            operands.append(tok)
    selected: list[str] = []
    for nid in all_nodeids:
        matched = any(nid == op or nid.startswith(f"{op}::") for op in operands)
        if matched and not any(nid.startswith(p) for p in deselects):
            selected.append(nid)
    return selected


def _witness(
    worker: str,
    *,
    collected: list[str],
    selected: list[str],
    deselected_split_class_0: list[str] | None = None,
    deselected_attested: dict[str, list[str]] | None = None,
    deselected_unexplained: list[str] | None = None,
    finished_clean: list[str] | None = None,
    failed: list[str] | None = None,
    exit_code: int = 0,
    testsfailed: int = 0,
    cid: str | None = None,
) -> dict:
    return {
        "schema": 1,
        "worker": worker,
        "exit_code": exit_code,
        "testsfailed": testsfailed,
        "collected": collected,
        "selected": selected,
        "deselected_split_class_0": deselected_split_class_0 or [],
        "deselected_attested": deselected_attested or {},
        "deselected_unexplained": deselected_unexplained or [],
        "finished_clean": finished_clean if finished_clean is not None else selected,
        "failed": failed or [],
        "collection_identity": cid,
    }


class SessionReplayWrapperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tf = _MOD.TARGET_FILE
        weights_path = _STAGE_DIR / "py_session_replay.json"
        if not weights_path.is_file():
            weights_path = _STAGE_DIR.parent / "timings/py_session_replay.json"
        self.weights = json.loads(weights_path.read_text(encoding="utf-8"))
        self.other_files = [
            "products/session_replay/backend/queries/test/test_recordings_query_runner.py",
            "products/session_replay/backend/tests/test_fetch_recording_blocks.py",
            "products/session_replay/backend/tests/test_session_recording_throttle.py",
        ]

    def _plan(self, args: list[str]) -> tuple[list[tuple[str, ...]], list[int] | None]:
        res = _MOD.plan_one_class_plus_remainder(
            args, 2, self.weights, flag_takes_value=_RSP._PYTEST_FLAG_TAKES_VALUE
        )
        assert res is not None
        return res

    def test_case1_four_classes_balanced_zero_duplicates(self) -> None:
        all_ids = (
            [f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_{i}" for i in range(157)]
            + [f"{self.tf}::TestSessionRecordingsListFromQuery_1::test_{i}" for i in range(157)]
            + [f"{self.tf}::TestClickhouseSessionRecordingsListFromQuery::test_{i}" for i in range(39)]
            + [f"{self.tf}::TestNoEventSessionPersonPropertyFiltering::test_{i}" for i in range(4)]
        )
        buckets, loads = self._plan(["-v", "--tb=short", self.tf, *self.other_files])
        self.assertEqual(len(buckets), 2)
        assert loads is not None
        self.assertEqual(loads, [98_356, 114_660])
        w0 = _select_bucket_nodeids(buckets[0], all_ids)
        w1 = _select_bucket_nodeids(buckets[1], all_ids)
        self.assertEqual(len(w0), 157)
        self.assertEqual(len(w1), 200)
        self.assertEqual(set(w0) & set(w1), set())
        self.assertEqual(set(w0) | set(w1), set(all_ids))

    def test_case2_third_param_set_and_prefix_collision_land_in_worker_b(self) -> None:
        all_ids = [
            f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a",
            f"{self.tf}::TestSessionRecordingsListFromQuery_00::test_collision",
            f"{self.tf}::TestSessionRecordingsListFromQuery_2::test_new_param",
        ]
        buckets, _ = self._plan([self.tf])
        w0 = _select_bucket_nodeids(buckets[0], all_ids)
        w1 = _select_bucket_nodeids(buckets[1], all_ids)
        self.assertEqual(w0, [f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a"])
        self.assertEqual(
            set(w1),
            {
                f"{self.tf}::TestSessionRecordingsListFromQuery_00::test_collision",
                f"{self.tf}::TestSessionRecordingsListFromQuery_2::test_new_param",
            },
        )

    def test_case3_new_plain_class_lands_in_worker_b(self) -> None:
        all_ids = [
            f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a",
            f"{self.tf}::TestBrandNewReplayListing::test_x",
        ]
        buckets, _ = self._plan([self.tf])
        w0 = _select_bucket_nodeids(buckets[0], all_ids)
        w1 = _select_bucket_nodeids(buckets[1], all_ids)
        self.assertEqual(w0, [f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a"])
        self.assertEqual(w1, [f"{self.tf}::TestBrandNewReplayListing::test_x"])

    def test_case4_missing_class_0_is_flagged_by_empty_operand_guard(self) -> None:
        buckets, _ = self._plan([self.tf])
        remaining_ids = [
            f"{self.tf}::TestSessionRecordingsListFromQuery_1::test_a",
            f"{self.tf}::TestClickhouseSessionRecordingsListFromQuery::test_b",
        ]
        empty = _GUARD.find_empty_operands(
            args=list(buckets[0]),
            collected_nodeids=remaining_ids,
            rootpath="/repo",
            invocation_dir="/repo",
        )
        self.assertEqual(empty, [_MOD.CLASS_0])

    def test_case5_target_file_not_selected_no_split(self) -> None:
        self.assertFalse(_MOD.should_split_targets(self.other_files, {}, ast_ok=True, os_name="Linux"))

    def test_case6_single_class_or_test_selected_no_split(self) -> None:
        cls_target = f"{self.tf}::TestClickhouseSessionRecordingsListFromQuery"
        fn_target = f"{cls_target}::test_foo"
        for targets in ([cls_target], [fn_target], [self.tf, cls_target]):
            self.assertFalse(_MOD.should_split_targets(targets, {}, ast_ok=True, os_name="Linux"))

    def test_case7_recording_modes_os_and_guards(self) -> None:
        self.assertTrue(_MOD.should_split_targets([self.tf], {}, ast_ok=True, os_name="Linux"))
        self.assertFalse(_MOD.should_split_targets([self.tf], {}, ast_ok=True, os_name="Darwin"))
        self.assertTrue(
            _MOD.should_split_targets(
                [self.tf], {"ENACT_FOOTPRINT_DIR": "/tmp/fp", "ENACT_RECORD": "auto"}, ast_ok=True, os_name="Linux"
            )
        )
        self.assertTrue(
            _MOD.should_split_targets(
                [self.tf],
                {"ENACT_FOOTPRINT_DIR": "/tmp/fp", "ENACT_FOOTPRINT_TARGETS": "/tmp/t.txt"},
                ast_ok=True,
                os_name="Linux",
            )
        )
        self.assertFalse(
            _MOD.should_split_targets([self.tf], {"ENACT_FOOTPRINT_DIR": "/tmp/fp"}, ast_ok=True, os_name="Linux")
        )
        self.assertFalse(
            _MOD.should_split_targets(
                [self.tf],
                {"ENACT_FOOTPRINT_DIR": "/tmp/fp", "ENACT_RECORD": "every", "ENACT_FOOTPRINT_TARGETS": "/tmp/t.txt"},
                ast_ok=True,
                os_name="Linux",
            )
        )
        self.assertFalse(_MOD.should_split_targets([self.tf], {"ENACT_COLLECT_ONLY": "1"}, ast_ok=True, os_name="Linux"))
        self.assertFalse(_MOD.should_split_targets([self.tf], {}, ast_ok=False, os_name="Linux"))

    def test_timing_marker_suppressed_only_for_split_file(self) -> None:
        sibling = "products/session_replay/backend/tests/test_fetch_recording_blocks.py"
        report = {
            "schema": 1,
            "exit_code": 0,
            "run_id": "r1",
            "tests": {
                f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a": {
                    "call": {"outcome": "passed", "seconds": 80.5, "attempts": 1}
                },
                f"{sibling}::test_ok": {"call": {"outcome": "passed", "seconds": 1.25, "attempts": 1}},
            },
        }
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "timings.json"
            tp.write_text(json.dumps(report), encoding="utf-8")
            emitted = _MOD.emit_clean_target_ms_suppressing_split(
                tp,
                ".",
                extract_fn=_RSP.extract_clean_target_ms,
                prefix=_RSP.TARGET_TIMING_PREFIX,
                suppressed_file=self.tf,
                expected_run_id="r1",
                write_fn=stdout_lines.append,
                stderr_write_fn=stderr_lines.append,
            )
        self.assertEqual(emitted, 1)
        self.assertEqual(stdout_lines, [f"{_RSP.TARGET_TIMING_PREFIX}{sibling}\t1250"])
        self.assertIn("80500ms", stderr_lines[0])

    def _run_reconcile(
        self,
        root: Path,
        label: str,
        map_specs: list[tuple[str, int, object, str | None]],
        *,
        child_rc: int = 0,
        w0: dict | None = None,
        w1: dict | None = None,
        include_witness_dir: bool = True,
    ) -> tuple[bool, Path]:
        sdir = root / f"stage_{label}"
        odir = root / f"out_{label}"
        sdir.mkdir()
        for name, unrec, outcome, cid in map_specs:
            entry: dict = {"outcome": outcome}
            if cid is not None:
                entry["collection_identity"] = cid
            payload = {
                "child_diagnostics": {"children_unrecorded": unrec},
                "targets": {
                    self.tf: entry,
                    "sibling.py": {"outcome": None, "collection_identity": "sha256:sib"},
                },
            }
            (sdir / name).write_text(json.dumps(payload), encoding="utf-8")
        wdir: Path | None = None
        if include_witness_dir:
            wdir = root / f"witness_{label}"
            wdir.mkdir()
            if w0 is not None:
                (wdir / "witness-gw0.json").write_text(json.dumps(w0), encoding="utf-8")
            if w1 is not None:
                (wdir / "witness-gw1.json").write_text(json.dumps(w1), encoding="utf-8")
        ok = _MOD.reconcile_staged_footprints(
            sdir, odir, target_file=self.tf, child_rc=child_rc, repo_root=root, is_ci=True, witness_dir=wdir
        )
        return ok, odir

    def test_witness_reconciliation_positive_and_negative_matrix(self) -> None:
        c0_a = f"{self.tf}::TestSessionRecordingsListFromQuery_0::test_a"
        c1_b = f"{self.tf}::TestSessionRecordingsListFromQuery_1::test_b"
        c1_x = f"{self.tf}::TestSessionRecordingsListFromQuery_1::test_excluded"

        clean_w0 = _witness("gw0", collected=[c0_a], selected=[c0_a])
        clean_w1 = _witness("gw1", collected=[c0_a, c1_b], selected=[c1_b], deselected_split_class_0=[c0_a])
        std_maps = [
            ("shard2-gw0.json", 0, {"incomplete": {"exit": 1}}, None),
            ("shard2-gw1.json", 0, {"incomplete": {"exit": 1}}, None),
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # Positive 1: clean, no exclusions -> complete, no collection_identity on TARGET_FILE.
            ok, odir = self._run_reconcile(root, "ok_plain", std_maps, w0=clean_w0, w1=clean_w1)
            self.assertTrue(ok)
            for name in ("shard2-gw0.json", "shard2-gw1.json"):
                m = json.loads((odir / name).read_text(encoding="utf-8"))
                self.assertIsNone(m["targets"][self.tf]["outcome"])
                self.assertNotIn("collection_identity", m["targets"][self.tf])
                self.assertEqual(m["targets"]["sibling.py"]["collection_identity"], "sha256:sib")

            # Positive 2: attested exclusion used + matching identity on both workers -> complete, identity preserved.
            excl_w1 = _witness(
                "gw1",
                collected=[c0_a, c1_b, c1_x],
                selected=[c1_b],
                deselected_split_class_0=[c0_a],
                deselected_attested={c1_x: ["pol", "dig"]},
                cid="sha256:match",
            )
            excl_w0 = _witness("gw0", collected=[c0_a], selected=[c0_a], cid="sha256:match")
            ok_id, odir_id = self._run_reconcile(root, "ok_id", std_maps, w0=excl_w0, w1=excl_w1)
            self.assertTrue(ok_id)
            for name in ("shard2-gw0.json", "shard2-gw1.json"):
                m = json.loads((odir_id / name).read_text(encoding="utf-8"))
                self.assertIsNone(m["targets"][self.tf]["outcome"])
                self.assertEqual(m["targets"][self.tf]["collection_identity"], "sha256:match")

            # Negative matrix: every case must stay incomplete with no collection_identity.
            neg_cases = [
                ("missing_witness_dir", std_maps, 0, clean_w0, clean_w1, False),
                ("missing_w1_witness", std_maps, 0, clean_w0, None, True),
                (
                    "exclusion_missing_identity_in_gw0",
                    std_maps,
                    0,
                    clean_w0,
                    excl_w1,
                    True,
                ),
                (
                    "exclusion_conflicting_identity",
                    std_maps,
                    0,
                    _witness("gw0", collected=[c0_a], selected=[c0_a], cid="sha256:other"),
                    excl_w1,
                    True,
                ),
                (
                    "silent_extra_deselect_in_b",
                    std_maps,
                    0,
                    clean_w0,
                    _witness(
                        "gw1",
                        collected=[c0_a, c1_b, c1_x],
                        selected=[c1_b],
                        deselected_split_class_0=[c0_a],
                        deselected_unexplained=[c1_x],
                    ),
                    True,
                ),
                (
                    "unfinished_in_a",
                    std_maps,
                    0,
                    _witness("gw0", collected=[c0_a], selected=[c0_a], finished_clean=[]),
                    clean_w1,
                    True,
                ),
                (
                    "unfinished_in_b",
                    std_maps,
                    0,
                    clean_w0,
                    _witness(
                        "gw1",
                        collected=[c0_a, c1_b],
                        selected=[c1_b],
                        deselected_split_class_0=[c0_a],
                        finished_clean=[],
                    ),
                    True,
                ),
                (
                    "disagree_on_class_0",
                    std_maps,
                    0,
                    clean_w0,
                    _witness("gw1", collected=[c0_a, c1_b], selected=[c1_b], deselected_split_class_0=[]),
                    True,
                ),
                ("one_map_only", [std_maps[0]], 0, clean_w0, clean_w1, True),
                (
                    "two_maps_same_worker",
                    [("shard2-gw0-a.json", 0, None, None), ("shard2-gw0-b.json", 0, None, None)],
                    0,
                    clean_w0,
                    clean_w1,
                    True,
                ),
                (
                    "three_maps",
                    [*std_maps, ("shard2-gw1-extra.json", 0, None, None)],
                    0,
                    clean_w0,
                    clean_w1,
                    True,
                ),
                (
                    "unrecorded_children",
                    [("shard2-gw0.json", 0, None, None), ("shard2-gw1.json", 1, None, None)],
                    0,
                    clean_w0,
                    clean_w1,
                    True,
                ),
                ("nonzero_child_rc", std_maps, 1, clean_w0, clean_w1, True),
            ]
            for label, maps, rc, w0, w1, has_wdir in neg_cases:
                with self.subTest(case=label):
                    res, odir_n = self._run_reconcile(
                        root, label, maps, child_rc=rc, w0=w0, w1=w1, include_witness_dir=has_wdir
                    )
                    self.assertFalse(res)
                    for name, _, _, _ in maps:
                        m = json.loads((odir_n / name).read_text(encoding="utf-8"))
                        self.assertEqual(m["targets"][self.tf]["outcome"], {"incomplete": {"exit": rc or 1}})
                        self.assertNotIn("collection_identity", m["targets"][self.tf])

    def test_witness_plugin_schema2_collection_identity_parity(self) -> None:
        witness_path = _STAGE_DIR / "session_replay_witness_plugin.py"
        wspec = importlib.util.spec_from_file_location("session_replay_witness_plugin_ref", witness_path)
        assert wspec is not None and wspec.loader is not None
        witness_mod = importlib.util.module_from_spec(wspec)
        wspec.loader.exec_module(witness_mod)

        ci_path = _RSP_PATH.parent / "collection_identity.py"
        cspec = importlib.util.spec_from_file_location("collection_identity_ref", ci_path)
        assert cspec is not None and cspec.loader is not None
        ci_mod = importlib.util.module_from_spec(cspec)
        cspec.loader.exec_module(ci_mod)

        # `_is_ci()` must mirror `GITHUB_ACTIONS is not None` strictly (not `CI=true` or non-empty check).
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(witness_mod._is_ci())
        with mock.patch.dict(os.environ, {"CI": "true"}, clear=True):
            self.assertFalse(witness_mod._is_ci())
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}, clear=True):
            self.assertTrue(witness_mod._is_ci())

        inputs_digest = "sha256:" + "a" * 64
        q_pol = ("posthog-base-core-quarantine", "qdig")
        v_pol = (ci_mod.VENDOR_GATE_POLICY_ID, "vdig")
        mode_indep = {q_pol[0]}

        # Missing or malformed inputs digest fails closed (returns None).
        for bad_inputs in (None, "", "sha256:short"):
            cfg_bad = SimpleNamespace(
                _enact_collection_inputs_digest=bad_inputs,
                _enact_mode_independent_policies=mode_indep,
                option=SimpleNamespace(markexpr="", keyword="", deselect=None),
            )
            self.assertIsNone(witness_mod._compute_collection_identity(cfg_bad, {"t::1": list(q_pol)}))

        # Per-target attested policy only (not session-wide _enact_active_collection_policies!).
        cfg = SimpleNamespace(
            _enact_collection_inputs_digest=inputs_digest,
            _enact_mode_independent_policies=mode_indep,
            _enact_active_collection_policies={q_pol[0]: q_pol[1], v_pol[0]: v_pol[1]},
            option=SimpleNamespace(markexpr="", keyword="", deselect=None),
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            got_q_non_ci = witness_mod._compute_collection_identity(cfg, {"t::1": list(q_pol)})
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True):
            got_q_ci = witness_mod._compute_collection_identity(cfg, {"t::1": list(q_pol)})
            got_v_ci = witness_mod._compute_collection_identity(cfg, {"t::1": list(v_pol)})
            got_both_ci = witness_mod._compute_collection_identity(
                cfg, {"t::1": list(q_pol), "t::2": list(v_pol)}
            )

        want_q = ci_mod.format_collection_identity_digest(
            policies={q_pol[0]: q_pol[1]},
            inputs_digest=inputs_digest,
            mode_independent_policies=mode_indep,
            ci=False,
        )
        want_v = ci_mod.format_collection_identity_digest(
            policies={v_pol[0]: v_pol[1]},
            inputs_digest=inputs_digest,
            mode_independent_policies=mode_indep,
            ci=True,
        )
        want_both = ci_mod.format_collection_identity_digest(
            policies={q_pol[0]: q_pol[1], v_pol[0]: v_pol[1]},
            inputs_digest=inputs_digest,
            mode_independent_policies=mode_indep,
            ci=True,
        )
        self.assertEqual(got_q_non_ci, want_q)
        self.assertEqual(got_q_ci, want_q)
        self.assertEqual(got_v_ci, want_v)
        self.assertEqual(got_both_ci, want_both)


if __name__ == "__main__":
    unittest.main()

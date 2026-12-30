#!/usr/bin/env python3
"""Scoped wrapper for `py_session_replay:test`: splits the monolithic
`test_session_recording_list_from_query.py` file across 2 ClickHouse-isolated workers
using one-class-plus-remainder partitioning without modifying `showcase/scripts/run_sharded_pytest.py`
or `showcase/pytest_plugins/` (which would age all 48 Python suites) and without a separate
`--collect-only` subprocess:

  - Worker A (`gw0`): `<file>::TestSessionRecordingsListFromQuery_0`
  - Worker B (`gw1`): `<file>` with `--deselect=<file>::TestSessionRecordingsListFromQuery_0::`
    (any new parameterized set or plain class lands in Worker B automatically; the trailing
    `::` prevents prefix collisions such as `_00`).
  - All other shard files are assigned onto the 2 buckets via deterministic LPT.

While split is active (Linux only):
  - `__ENACT_TARGET_MS__` for `TARGET_FILE` is suppressed on stdout so a single worker's
    half-workload timing never overwrites the whole-file timing weight; sibling files still
    emit `__ENACT_TARGET_MS__` normally.
  - Recording runs split ONLY when `ENACT_RECORD=auto` or `ENACT_FOOTPRINT_TARGETS` is set
    (never on `ENACT_RECORD=every` or plain `enact reach record` without `ENACT_FOOTPRINT_TARGETS`).
  - Loads `session_replay_witness_plugin.py` (co-located beside this script) to record each
    worker's `collected`, `selected`, `deselected_split_class_0`, `deselected_attested`,
    `deselected_unexplained`, `finished_clean`, `failed`, and `collection_identity`.
  - Reconciles staged raw-v2 maps fail-closed: exact count == 2 (`gw0` + `gw1`), zero
    unrecorded children, **mandatory** cross-worker witness agreement, and identity
    preservation iff attested exclusions were used (missing/conflicting -> incomplete).
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Callable, Mapping, Sequence

TARGET_FILE = (
    "products/session_replay/backend/queries/test/listing_recordings/"
    "test_session_recording_list_from_query.py"
)
CLASS_0 = f"{TARGET_FILE}::TestSessionRecordingsListFromQuery_0"
DESELECT_CLASS_0_PREFIX = f"{CLASS_0}::"
TIMINGS_CACHE = ".enact/timings/py_session_replay.json"

DEFAULT_CLASS_0_MS = 80_930
DEFAULT_REMAINDER_MS = 114_660

_WORKER_TAG_RE = re.compile(r"(?:^|-)gw([01])(?:[-.]|$)")


def _repo_root() -> Path:
    env_root = os.environ.get("ENACT_REPO_ROOT") or os.environ.get("POSTHOG_REPO_ROOT")
    return Path(env_root).resolve() if env_root else Path.cwd().resolve()


def _parse_targets(argv: Sequence[str]) -> list[str]:
    targets: list[str] = []
    for tok in argv:
        if tok.startswith("@") and len(tok) > 1:
            arg_path = Path(tok[1:])
            if arg_path.is_file():
                for line in arg_path.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if s:
                        targets.append(s)
            else:
                targets.append(tok)
        elif tok.strip():
            targets.append(tok.strip())
    return targets


def _separate_flags_and_operands(
    args: Sequence[str],
    flag_takes_value: frozenset[str],
) -> tuple[list[str], list[str]]:
    flags: list[str] = []
    operands: list[str] = []
    value_next = False
    for arg in args:
        if value_next:
            flags.append(arg)
            value_next = False
        elif arg.startswith("-"):
            flags.append(arg)
            value_next = arg in flag_takes_value
        else:
            operands.append(arg)
    return flags, operands


def _file_allows_one_class_split(path: Path, rsp_fn: Callable[[Path], bool]) -> bool:
    """Require both the upstream AST guard and zero `requires_vendor_credentials` markers."""
    if not rsp_fn(path):
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return "requires_vendor_credentials" not in text


def should_split_targets(
    targets: Sequence[str],
    env: Mapping[str, str],
    *,
    ast_ok: bool,
    os_name: str | None = None,
) -> bool:
    """Return True iff `targets`, `env`, and OS permit one-class-plus-remainder splitting."""
    if (os_name if os_name is not None else platform.system()) != "Linux":
        return False
    if env.get("ENACT_COLLECT_ONLY", "0") == "1":
        return False
    record_mode = env.get("ENACT_RECORD", "").strip()
    if record_mode == "every":
        return False
    if env.get("ENACT_FOOTPRINT_DIR", "").strip():
        if record_mode != "auto" and not env.get("ENACT_FOOTPRINT_TARGETS", "").strip():
            return False
    if TARGET_FILE not in targets:
        return False
    if any(t.startswith(f"{TARGET_FILE}::") for t in targets):
        return False
    return ast_ok


def plan_one_class_plus_remainder(
    args: Sequence[str],
    num_workers: int,
    file_durations_ms: Mapping[str, int] | None,
    *,
    flag_takes_value: frozenset[str],
    target_file: str = TARGET_FILE,
    class_0: str = CLASS_0,
    deselect_prefix: str = DESELECT_CLASS_0_PREFIX,
) -> tuple[list[tuple[str, ...]], list[int] | None] | None:
    """Build 2-bucket one-class-plus-remainder partition, or return None to fall back."""
    if num_workers < 2:
        return None
    flags, operands = _separate_flags_and_operands(args, flag_takes_value)
    if target_file not in operands:
        return None
    if any(op.startswith(f"{target_file}::") for op in operands):
        return None

    durations = file_durations_ms or {}
    class_0_ms = int(durations.get(class_0, DEFAULT_CLASS_0_MS))
    remainder_entries = [
        int(v)
        for k, v in durations.items()
        if k.startswith(f"{target_file}::") and k != class_0 and isinstance(v, (int, float)) and v > 0
    ]
    remainder_ms = sum(remainder_entries) if remainder_entries else DEFAULT_REMAINDER_MS

    siblings_by_file: dict[str, list[str]] = {}
    sibling_order: list[str] = []
    for op in operands:
        if op == target_file:
            continue
        file_key = op.split("::", 1)[0]
        if file_key not in siblings_by_file:
            siblings_by_file[file_key] = []
            sibling_order.append(file_key)
        siblings_by_file[file_key].append(op)

    def _unit_ms(file_key: str, ops: Sequence[str]) -> int:
        if file_key in durations and durations[file_key] > 0:
            return int(durations[file_key])
        return sum(int(durations[o]) for o in ops if o in durations and durations[o] > 0)

    known_sibling_ms = {k: _unit_ms(k, siblings_by_file[k]) for k in sibling_order}
    matched = sorted(v for v in known_sibling_ms.values() if v > 0)
    median_ms = matched[len(matched) // 2] if matched else 1_000

    bucket_ops: list[list[str]] = [[class_0], [target_file]]
    bucket_extra_flags: list[list[str]] = [[], [f"--deselect={deselect_prefix}"]]
    bucket_load: list[int] = [class_0_ms, remainder_ms]
    bucket_units: list[int] = [1, 1]

    ranked = sorted(
        ((known_sibling_ms[k] if known_sibling_ms[k] > 0 else median_ms, k) for k in sibling_order),
        key=lambda item: (-item[0], item[1]),
    )
    for dur_ms, file_key in ranked:
        target_idx = min(range(2), key=lambda i: (bucket_load[i], bucket_units[i], i))
        bucket_ops[target_idx].extend(siblings_by_file[file_key])
        bucket_load[target_idx] += dur_ms
        bucket_units[target_idx] += 1

    out_buckets = [
        (*flags, *bucket_extra_flags[0], *bucket_ops[0]),
        (*flags, *bucket_extra_flags[1], *bucket_ops[1]),
    ]
    return out_buckets, bucket_load


def emit_clean_target_ms_suppressing_split(
    timings_path: Path,
    directory: str,
    *,
    extract_fn: Callable[..., list[tuple[str, int]]],
    prefix: str,
    suppressed_file: str = TARGET_FILE,
    expected_run_id: str | None = None,
    write_fn: Callable[[str], None] | None = None,
    stderr_write_fn: Callable[[str], None] | None = None,
) -> int:
    """Emit `__ENACT_TARGET_MS__` for clean sibling files, suppressing `suppressed_file`."""
    try:
        report = json.loads(timings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 0
    if not isinstance(report, Mapping):
        return 0
    entries = extract_fn(report, directory, expected_run_id=expected_run_id)
    writer = write_fn or (lambda line: print(line, flush=True))
    err_writer = stderr_write_fn or (lambda line: print(line, file=sys.stderr, flush=True))
    emitted = 0
    for repo_file, ms in entries:
        if repo_file == suppressed_file:
            err_writer(f"ℹ session_replay split worker timing: {repo_file}\t{ms}ms")
        else:
            writer(f"{prefix}{repo_file}\t{ms}")
            emitted += 1
    return emitted


def _is_acceptable_node_filtered_outcome(outcome: object) -> bool:
    return outcome is None or outcome == {"incomplete": {"exit": 1}}


def _worker_id_of_map(filename: str) -> str | None:
    m = _WORKER_TAG_RE.search(filename)
    return f"gw{m.group(1)}" if m else None


def _load_witness(witness_dir: Path, worker: str) -> dict | None:
    path = witness_dir / f"witness-{worker}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("worker") != worker:
        return None
    return data


def _verify_cross_worker_witness(
    witness_dir: Path | None,
    maps_by_worker: Mapping[str, dict],
    *,
    target_file: str,
    class_0: str,
) -> tuple[bool, bool, str | None, str | None]:
    """Verify mandatory cross-worker witness completeness and collection identity.

    Returns `(ok, exclusions_used, resolved_cid, fail_reason)`.
    """
    if witness_dir is None:
        return False, False, None, "witness_dir missing"
    w0 = _load_witness(witness_dir, "gw0")
    w1 = _load_witness(witness_dir, "gw1")
    if w0 is None or w1 is None:
        return False, False, None, f"missing/invalid witness file (gw0={'ok' if w0 else 'bad'}, gw1={'ok' if w1 else 'bad'})"

    for w in (w0, w1):
        if w.get("exit_code") != 0 or w.get("testsfailed") != 0:
            return False, False, None, f"{w.get('worker')} exit_code={w.get('exit_code')} testsfailed={w.get('testsfailed')}"
        if w.get("failed") or w.get("deselected_unexplained"):
            return False, False, None, f"{w.get('worker')} failed={len(w.get('failed') or ())} unexplained_deselect={len(w.get('deselected_unexplained') or ())}"

    prefix0 = f"{class_0}::"
    w0_collected = set(w0.get("collected") or ())
    w0_selected = set(w0.get("selected") or ())
    w0_split_desel = set(w0.get("deselected_split_class_0") or ())
    w0_attested = w0.get("deselected_attested") or {}
    w0_finished = set(w0.get("finished_clean") or ())

    w1_collected = set(w1.get("collected") or ())
    w1_selected = set(w1.get("selected") or ())
    w1_split_desel = set(w1.get("deselected_split_class_0") or ())
    w1_attested = w1.get("deselected_attested") or {}
    w1_finished = set(w1.get("finished_clean") or ())

    if not isinstance(w0_attested, dict) or not isinstance(w1_attested, dict):
        return False, False, None, "deselected_attested is not a dict"

    # Worker A (gw0): only CLASS_0::*, zero split deselections, all kept finished.
    if not w0_collected or not all(nid.startswith(prefix0) for nid in w0_collected):
        return False, False, None, "gw0 collected empty or outside class_0"
    if w0_split_desel:
        return False, False, None, f"gw0 unexpected split deselections ({len(w0_split_desel)})"
    if w0_selected != (w0_collected - set(w0_attested.keys())):
        return False, False, None, "gw0 selected != collected - attested"
    if w0_finished != w0_selected:
        return False, False, None, f"gw0 finished_clean ({len(w0_finished)}) != selected ({len(w0_selected)})"

    # Worker B (gw1) & cross-worker rules (346-opus-witness-rule).
    if not w1_collected or not w1_selected:
        return False, False, None, "gw1 collected or selected empty"
    if any(nid.startswith(prefix0) for nid in w1_selected):
        return False, False, None, "gw1 selected contains class_0 node"
    if w0_finished & w1_finished:
        return False, False, None, f"gw0 and gw1 finished_clean overlap ({len(w0_finished & w1_finished)})"
    # Rule 1: tests B left out for split == tests A finished.
    if w1_split_desel != w0_finished:
        return False, False, None, f"rule1 gw1 split_desel ({len(w1_split_desel)}) != gw0 finished ({len(w0_finished)})"
    # Rule 2: every test B kept also finished.
    if w1_selected != (w1_collected - w1_split_desel - set(w1_attested.keys())):
        return False, False, None, "rule2 gw1 selected != collected - split_desel - attested"
    if w1_finished != w1_selected:
        return False, False, None, f"rule2 gw1 finished_clean ({len(w1_finished)}) != selected ({len(w1_selected)})"
    # Rule 3: union of finished + attested exclusions == B's full collection.
    if (w0_finished | w1_finished | set(w1_attested.keys())) != w1_collected:
        return False, False, None, "rule3 union(gw0_finished, gw1_finished, gw1_attested) != gw1_collected"

    # Identity rule (346-opus-identity-and-placement).
    map0_cid = (maps_by_worker["gw0"]["targets"][target_file].get("collection_identity") or "").strip()
    map1_cid = (maps_by_worker["gw1"]["targets"][target_file].get("collection_identity") or "").strip()
    w0_cid = (w0.get("collection_identity") or "").strip()
    w1_cid = (w1.get("collection_identity") or "").strip()
    exclusions_used = bool(w0_attested or w1_attested or map0_cid or map1_cid or w0_cid or w1_cid)
    if not exclusions_used:
        return True, False, None, None

    worker0_cids = {c for c in (w0_cid, map0_cid) if c}
    worker1_cids = {c for c in (w1_cid, map1_cid) if c}
    if not worker0_cids or not worker1_cids:
        return False, True, None, "attested exclusions used but collection_identity missing on one worker"
    all_cids = worker0_cids | worker1_cids
    if len(all_cids) != 1:
        return False, True, None, f"collection_identity mismatch across workers ({len(all_cids)} distinct)"
    return True, True, next(iter(all_cids)), None


def reconcile_staged_footprints(
    stage_dir: Path,
    outer_dir: Path,
    *,
    target_file: str,
    child_rc: int,
    repo_root: Path,
    is_ci: bool,
    witness_dir: Path | None = None,
    snapshot_dir: Path | None = None,
) -> bool:
    """Reconcile staged raw-v2 JSON maps atomically into `outer_dir`.

    Returns True iff `target_file` was promoted to complete (`outcome = None`).
    Requires exact count == 2 maps holding `target_file` (`gw0` + `gw1`), zero
    unrecorded children, **mandatory** cross-worker witness proof, and matching
    `collection_identity` whenever attested exclusions were used.
    """
    del repo_root, is_ci
    outer_dir.mkdir(parents=True, exist_ok=True)
    json_files = sorted(p for p in stage_dir.glob("*.json") if p.is_file())
    loaded: list[tuple[Path, dict]] = []
    target_maps: list[tuple[Path, dict]] = []
    for jf in json_files:
        data = json.loads(jf.read_text(encoding="utf-8"))
        loaded.append((jf, data))
        targets = data.get("targets")
        if isinstance(targets, dict) and target_file in targets and isinstance(targets[target_file], dict):
            target_maps.append((jf, data))

    worker_ids = [_worker_id_of_map(jf.name) for jf, _ in target_maps]
    has_both_distinct_workers = len(target_maps) == 2 and set(worker_ids) == {"gw0", "gw1"}

    all_ok = child_rc == 0 and has_both_distinct_workers
    exclusions_used = False
    resolved_cid: str | None = None
    refusal_reason: str | None = None
    if child_rc != 0:
        refusal_reason = f"child_rc={child_rc}"
    elif not has_both_distinct_workers:
        refusal_reason = f"expected gw0+gw1 maps for split file, got {worker_ids}"

    if all_ok:
        maps_by_worker: dict[str, dict] = {}
        for (jf, data), wid in zip(target_maps, worker_ids):
            assert wid is not None
            diag = data.get("child_diagnostics") or {}
            if diag.get("children_unrecorded", 0) != 0:
                all_ok = False
                refusal_reason = f"{wid} children_unrecorded={diag.get('children_unrecorded')}"
                break
            outcome = data["targets"][target_file].get("outcome")
            if not _is_acceptable_node_filtered_outcome(outcome):
                all_ok = False
                refusal_reason = f"{wid} unexpected outcome={outcome!r}"
                break
            maps_by_worker[wid] = data
        if all_ok:
            all_ok, exclusions_used, resolved_cid, refusal_reason = _verify_cross_worker_witness(
                witness_dir,
                maps_by_worker,
                target_file=target_file,
                class_0=f"{target_file}::TestSessionRecordingsListFromQuery_0",
            )

    if not all_ok:
        print(
            f"⚠ session_replay witness refused promotion for {target_file}: {refusal_reason or 'unknown'}",
            file=sys.stderr,
            flush=True,
        )

    fail_exit = child_rc if child_rc > 0 else 1
    for _, data in target_maps:
        entry = data["targets"][target_file]
        if all_ok:
            entry["outcome"] = None
            if exclusions_used and resolved_cid:
                entry["collection_identity"] = resolved_cid
            else:
                entry.pop("collection_identity", None)
        else:
            entry["outcome"] = {"incomplete": {"exit": fail_exit}}
            entry.pop("collection_identity", None)

    for jf, data in loaded:
        dest = outer_dir / jf.name
        tmp = outer_dir / f".{jf.name}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, dest)

    for sf in sorted(stage_dir.glob("*.stats")):
        if sf.is_file():
            dest = outer_dir / sf.name
            tmp = outer_dir / f".{sf.name}.{os.getpid()}.tmp"
            shutil.copy2(sf, tmp)
            os.replace(tmp, dest)

    if snapshot_dir is not None:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        for jf, data in loaded:
            (snapshot_dir / jf.name).write_text(json.dumps(data), encoding="utf-8")
        if witness_dir is not None and witness_dir.is_dir():
            for wf in sorted(witness_dir.glob("witness-*.json")):
                if wf.is_file():
                    shutil.copy2(wf, snapshot_dir / wf.name)

    return all_ok


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    repo_root = _repo_root()
    scripts_dir = str(repo_root / "showcase" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    wrapper_sh = str(repo_root / "showcase" / "scripts" / "run_sharded_pytest.sh")

    if os.environ.get("ENACT_COLLECT_ONLY", "0") == "1":
        os.execvpe("bash", ["bash", wrapper_sh, *args], dict(os.environ))

    import run_sharded_pytest as rsp  # type: ignore[import-not-found]

    targets = _parse_targets(args)
    ast_ok = False
    if TARGET_FILE in targets:
        try:
            ast_ok = _file_allows_one_class_split(repo_root / TARGET_FILE, rsp._file_allows_class_split)
        except Exception as exc:
            print(f"⚠ session_replay class split: AST guard unavailable ({exc}); keeping whole file", file=sys.stderr)
            ast_ok = False

    split_active = should_split_targets(targets, os.environ, ast_ok=ast_ok)
    if not split_active:
        os.execvpe("bash", ["bash", wrapper_sh, *args], dict(os.environ))

    plugin_dir = str(Path(__file__).resolve().parent)
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    existing_pp = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = f"{plugin_dir}:{existing_pp}" if existing_pp else plugin_dir

    os.environ["ENACT_PYTEST_XDIST_WORKERS"] = os.environ.get("ENACT_PYTEST_XDIST_WORKERS", "").strip() or "2"
    os.environ["ENACT_PYTEST_CLASS_SPLIT"] = "1"
    os.environ["ENACT_PYTEST_TIMINGS_CACHE"] = TIMINGS_CACHE

    orig_build_plugins = rsp.build_plugins
    orig_partition = rsp._partition_args_with_loads

    def _wrapped_build_plugins(env: Mapping[str, str]) -> list[str]:
        plugins = list(orig_build_plugins(env))
        if env.get("ENACT_SR_WITNESS_DIR"):
            plugins.extend(["-p", "session_replay_witness_plugin"])
        return plugins

    def _wrapped_partition(
        run_args: Sequence[str],
        num_workers: int,
        file_durations_ms: Mapping[str, int] | None = None,
        *,
        group_by_class: bool = False,
        root: Path | None = None,
        allowed_class_split_files=rsp._CLASS_SPLIT_ALLOWED_FILES,
    ):
        planned = plan_one_class_plus_remainder(
            run_args,
            num_workers,
            file_durations_ms,
            flag_takes_value=rsp._PYTEST_FLAG_TAKES_VALUE,
        )
        if planned is not None:
            return planned
        return orig_partition(
            run_args,
            num_workers,
            file_durations_ms,
            group_by_class=group_by_class,
            root=root,
            allowed_class_split_files=allowed_class_split_files,
        )

    def _wrapped_emit(
        timings_path: Path,
        directory: str,
        *,
        expected_run_id: str | None = None,
        write_fn: Callable[[str], None] | None = None,
    ) -> int:
        return emit_clean_target_ms_suppressing_split(
            timings_path,
            directory,
            extract_fn=rsp.extract_clean_target_ms,
            prefix=rsp.TARGET_TIMING_PREFIX,
            suppressed_file=TARGET_FILE,
            expected_run_id=expected_run_id,
            write_fn=write_fn,
        )

    rsp.build_plugins = _wrapped_build_plugins
    rsp._partition_args_with_loads = _wrapped_partition
    rsp.emit_clean_target_ms = _wrapped_emit

    outer_fp_dir_raw = os.environ.get("ENACT_FOOTPRINT_DIR", "").strip()
    is_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    if outer_fp_dir_raw:
        snap_raw = os.environ.get("ENACT_SR_STAGE_SNAPSHOT_DIR", "").strip()
        snapshot_dir = Path(snap_raw) if snap_raw else None

        with tempfile.TemporaryDirectory(prefix="sr-fp-stage-") as stage_tmp:
            stage_fp_dir = Path(stage_tmp) / "stage-fp"
            witness_dir = Path(stage_tmp) / "witness"
            stage_fp_dir.mkdir(parents=True, exist_ok=True)
            witness_dir.mkdir(parents=True, exist_ok=True)
            os.environ["ENACT_FOOTPRINT_DIR"] = str(stage_fp_dir)
            os.environ["ENACT_SR_WITNESS_DIR"] = str(witness_dir)
            os.environ["ENACT_SR_TARGET_FILE"] = TARGET_FILE
            os.environ["ENACT_SR_CLASS_0"] = CLASS_0
            try:
                rc = int(rsp.main(args))
            finally:
                os.environ["ENACT_FOOTPRINT_DIR"] = outer_fp_dir_raw
                os.environ.pop("ENACT_SR_WITNESS_DIR", None)
            reconcile_staged_footprints(
                stage_fp_dir,
                Path(outer_fp_dir_raw),
                target_file=TARGET_FILE,
                child_rc=rc,
                repo_root=repo_root,
                is_ci=is_ci,
                witness_dir=witness_dir,
                snapshot_dir=snapshot_dir,
            )
            return rc

    return int(rsp.main(args))


if __name__ == "__main__":
    raise SystemExit(main())

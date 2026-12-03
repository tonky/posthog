#!/usr/bin/env python3
"""Merge precomputed static Rust Cargo footprints with runtime eBPF trace maps.

Used by `run_rust_tests.sh` when prebuilt archives + static build-graph footprints
from `rust_services:test_build` (`.enact/state/rust-test-archives/static-footprints/rust_passed.json`)
are present, eliminating redundant per-crate `cargo test --no-run` invocations on
downstream test shards while preserving identical `enact trace cargo-footprint`
provenance and fail-closed semantics.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _join_trie_prefix(prefix: str, key: str) -> str:
    if not prefix:
        return key
    if not key or key == ".":
        return prefix
    return f"{prefix}/{key}"


def _trie_paths(node: Any, prefix: str, out: set[str]) -> None:
    if node is None:
        return
    if isinstance(node, str):
        p = _join_trie_prefix(prefix, node)
        if p:
            out.add(p)
    elif isinstance(node, list):
        for item in node:
            _trie_paths(item, prefix, out)
    elif isinstance(node, dict):
        for k, child in node.items():
            _trie_paths(child, _join_trie_prefix(prefix, k), out)


def _is_enact_trace(rec: str) -> bool:
    return rec == "enact-trace" or rec.startswith("enact-trace/")


def _find_enact_trace_recorder(reach: dict[str, Any]) -> str | None:
    targets = reach.get("targets")
    if not isinstance(targets, dict) or not targets:
        return None
    for fp in targets.values():
        if isinstance(fp, dict):
            recs = fp.get("recorders")
            if isinstance(recs, list):
                for rec in recs:
                    if isinstance(rec, str) and _is_enact_trace(rec):
                        return rec
    top_rec = reach.get("recorder")
    if isinstance(top_rec, str) and _is_enact_trace(top_rec):
        return top_rec
    return None


def _merge_recorders(fp: dict[str, Any], previous: str | None, recorder: str) -> None:
    recs: set[str] = set()
    existing = fp.get("recorders")
    if isinstance(existing, list):
        for r in existing:
            if isinstance(r, str):
                recs.add(r)
    elif previous:
        recs.add(previous)
    recs.add(recorder)
    fp["recorders"] = sorted(recs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static", required=True, help="Path to precomputed rust_passed.json")
    parser.add_argument("--recorder", required=True, help="Recorder tag, e.g. rust_footprint.py/3")
    parser.add_argument("--out", required=True, help="Output footprint directory")
    parser.add_argument("--binary", action="append", default=[], help="TARGET=BINARY_ROOT alias")
    parser.add_argument("--passed", action="append", default=[], help="Passed target root")
    parser.add_argument("maps", nargs="*", help="Runtime eBPF trace map JSON files")
    args = parser.parse_args(argv)

    static_data = json.loads(Path(args.static).read_text(encoding="utf-8"))
    raw_targets = static_data.get("targets")
    if not isinstance(raw_targets, dict):
        print(f"merge_rust_footprints: invalid static map {args.static}", file=sys.stderr)
        return 1

    static_inputs: dict[str, set[str]] = {}
    for target, fp in raw_targets.items():
        if isinstance(fp, dict):
            files: set[str] = set()
            _trie_paths(fp.get("files"), "", files)
            static_inputs[target] = files

    aliases: dict[str, str] = {}
    for spec in args.binary:
        if "=" not in spec:
            print(f"merge_rust_footprints: invalid --binary '{spec}'", file=sys.stderr)
            return 1
        tgt, bin_root = spec.split("=", 1)
        aliases[tgt] = bin_root

    def lookup_static(target: str) -> set[str] | None:
        key = aliases.get(target, target)
        return static_inputs.get(key)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    status = 0
    mapped: set[str] = set()
    trace_recorder: str | None = None

    for map_arg in args.maps:
        map_path = Path(map_arg)
        reach = json.loads(map_path.read_text(encoding="utf-8"))
        if not isinstance(reach, dict):
            continue
        if trace_recorder is None:
            trace_recorder = _find_enact_trace_recorder(reach)
        previous = reach.get("recorder") if isinstance(reach.get("recorder"), str) else None
        reach["recorder"] = args.recorder
        targets = reach.get("targets")
        if isinstance(targets, dict):
            for target, fp in targets.items():
                if not isinstance(fp, dict):
                    continue
                mapped.add(target)
                _merge_recorders(fp, previous, args.recorder)
                built = lookup_static(target)
                if built is None:
                    print(f"rust_footprint: {target} is no test binary of the build")
                    fp.setdefault("outcome", "partial")
                    status = 1
                    continue
                merged_files: set[str] = set()
                _trie_paths(fp.get("files"), "", merged_files)
                merged_files.update(built)
                fp["files"] = sorted(merged_files)
        (out_dir / map_path.name).write_text(json.dumps(reach), encoding="utf-8")

    unread: dict[str, Any] = {}
    if trace_recorder is not None:
        unread_recorders = sorted({trace_recorder, args.recorder})
        unread_outcome = "complete"
    else:
        unread_recorders = [args.recorder]
        unread_outcome = "partial"

    for root in args.passed:
        if root in mapped:
            continue
        built = lookup_static(root)
        if built is None:
            print(f"rust_footprint: {root} is no test binary of the build")
            status = 1
            continue
        unread[root] = {
            "files": sorted(built),
            "recorders": unread_recorders,
            "outcome": unread_outcome,
        }

    if unread:
        reach_passed = {
            "version": 1,
            "outcomes": True,
            "recorder": args.recorder,
            "targets": unread,
        }
        (out_dir / "rust_passed.json").write_text(json.dumps(reach_passed), encoding="utf-8")

    return status


if __name__ == "__main__":
    raise SystemExit(main())

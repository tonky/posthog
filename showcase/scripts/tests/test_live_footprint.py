"""live_footprint.py's shared footprint holds what the job that recorded it ran: its own run
script (not the other live stack's), and the frontend build's inputs only when its app served
the build's outputs (the e2e specs' browser), never the desktop app's stylesheets, a workspace
of their own the bundle never takes in. Every e2e and MCP spec holds the shared footprint, so a
file in it that the job never read selects its whole suite. A spec's own footprint takes in
node_reads.mjs's records of its Node.js processes and their worker threads (NodeReadsTest).
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hermetic import helper_env  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]

CORE = (
    Path(os.environ["ENACT_FOOTPRINT_CORE"])
    if os.environ.get("ENACT_FOOTPRINT_CORE")
    else Path(__file__).resolve().parents[6] / "crates/enact-runner/recorders/python/enact_footprint.py"
    if (Path(__file__).resolve().parents[6] / "crates/enact-runner/recorders/python/enact_footprint.py").exists()
    else SCRIPTS.parent / "pytest_plugins/enact_footprint.py"
)
spec = importlib.util.spec_from_file_location("provenance_core", CORE)
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)

class ChildRecorderProvenanceTest(unittest.TestCase):
    def test_actual_and_unknown_recorder_ids_survive_every_merge_boundary(self):
        old = core.Footprint.load({"reads": ["child.txt"], "recorders": ["enact-trace/1", "custom/7"]}, native=True)
        current = core.Footprint.load({"recorders": ["enact-trace/2"]}, native=True)
        merged = core.Footprint.load(old.copy().dump())
        merged.update(current)
        entry = core._raw_target_v2(merged)
        self.assertEqual(set(entry["recorders"]), {"enact-trace/1", "enact-trace/2", "custom/7"})
        self.assertIn("child.txt", entry["reads"])
        self.assertFalse(merged.opaque)

    def test_a_legacy_native_record_without_provenance_is_incomplete(self):
        child = core.Footprint.load({"reads": ["child.txt"]}, native=True)
        self.assertTrue(any("kernel recorder provenance" in why for why in child.opaque))
        entry = core._raw_target_v2(child)
        self.assertIn("child.txt", entry["reads"])
        self.assertNotIn("enact-trace/2", entry.get("recorders", ()))

    def test_python_children_do_not_invent_native_coverage(self):
        child = core.Footprint.load({"reads": ["python.txt"]})
        self.assertFalse(child.opaque)
        self.assertNotIn("recorders", core._raw_target_v2(child))

    def test_socket_connect_attributes_loopback_services_and_emits_target_service_deps(self):
        fp = core.footprints.setdefault("api/test_db.py", core.Footprint())
        fp.services.clear()
        fp.duration_sec = 0.25
        prev = core.current
        core.current = fp
        try:
            core._audit_socket_connect((None, ("127.0.0.1", 5432)))
            core._audit_socket_connect((None, ("localhost", 6379)))
            core._audit_socket_connect((None, ("127.0.0.1", 9092)))
            core._audit_socket_connect((None, ("8.8.8.8", 5432)))
        finally:
            core.current = prev
        self.assertEqual(fp.services, {"postgres", "redis", "kafka"})
        entry = core._raw_target_v2(fp, is_shared=False)
        self.assertEqual(entry.get("duration_ms"), 250)
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = core.write_raw_v2(tmp, "v2-")
            raw_v2 = json.loads(Path(v2_path).read_text())
            self.assertEqual(raw_v2.get("version"), 2)
            self.assertEqual(
                raw_v2["targets"]["api/test_db.py"].get("services"),
                ["kafka", "postgres", "redis"],
            )
            self.assertEqual(raw_v2["targets"]["api/test_db.py"].get("duration_ms"), 250)
        core.footprints.pop("api/test_db.py", None)


FILES = [
    "showcase/scripts/live_posthog.sh",
    "showcase/scripts/live_posthog.py",
    "showcase/scripts/run_e2e_tests.sh",
    "showcase/scripts/build_e2e.sh",
    "showcase/scripts/run_mcp_integration.sh",
    "pyproject.toml",
    "frontend/build.mjs",
    "frontend/src/styles/base.scss",
    "products/desktop/apps/code/global.css",
    "products/web_analytics/manifest.tsx",
]


class LiveFootprintTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        for file in FILES:
            (self.repo / file).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / file).write_text("x\n")
        # A production build's record: the frontend counts as built.
        (self.repo / "frontend/app-esbuild-meta.json").write_text('{"outputs": {}}')
        self.recording = self.repo / "recording"
        for sub in ("records", "node/1"):
            (self.recording / sub).mkdir(parents=True)

    def shared(self, job: str, served: bool) -> set[str]:
        if served:
            records = self.recording / "records"
            (records / "1.started").write_text("<shared>\n")
            (records / "1.json").write_text(json.dumps({"footprint": {"reads": ["frontend/dist/index.html"]}}))
        return set(self.written_map(job)["shared"]["files"])

    def written_map(self, job: str) -> dict:
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": job}
        subprocess.run(
            [sys.executable, str(SCRIPTS / "live_footprint.py"), "write", str(self.recording), "spec.ts=0"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        return json.loads(written.read_text())

    def native_shared_map(self, recorders=None) -> dict:
        records = self.recording / "records"
        (records / "1.started").write_text("spec.ts\n")
        (records / "1.json").write_text(json.dumps({"footprint": {"reads": ["app.py"]}}))
        (records / "2-xnative.started").write_text("<shared>\nexec:sh\n")
        child = {"reads": ["native.txt"]}
        if recorders is not None:
            child["recorders"] = recorders
        (records / "xnative.json").write_text(json.dumps({"footprint": child}))
        node = self.recording / "node/1"
        (node / "1.started").write_text("node\n")
        (node / "1.json").write_text(json.dumps({"reads": ["spec.ts"]}))
        return self.written_map("run_mcp_integration.sh")

    def test_native_shared_provenance_survives_alongside_both_adapter_stamps(self):
        raw = self.native_shared_map(["enact-trace/2", "external/9"])
        expected = {core.RECORDER, "live_footprint.py/3", "enact-trace/2", "external/9"}
        self.assertEqual(set(raw["shared"]["recorders"]), expected)
        # Shared metadata is laid over the spec by the normal map reader.
        self.assertEqual(set(raw["targets"]["spec.ts"]["recorders"]), {core.RECORDER, "live_footprint.py/3"})
        self.assertNotEqual(raw["targets"]["spec.ts"].get("outcome"), "partial")

    def test_a_shared_legacy_native_record_cannot_leave_a_complete_spec(self):
        raw = self.native_shared_map()
        self.assertEqual(raw["targets"]["spec.ts"]["outcome"], "partial")
        stats = next((self.repo / "maps").glob("*.stats"))
        reasons = json.loads(stats.read_text())["opaque"]["spec.ts"]
        self.assertTrue(any("kernel recorder provenance" in reason for reason in reasons), reasons)

    def test_the_mcp_job_holds_its_own_script_and_no_build(self):
        shared = self.shared("run_mcp_integration.sh", served=False)
        self.assertIn("showcase/scripts/run_mcp_integration.sh", shared)
        self.assertIn("showcase/scripts/live_posthog.sh", shared)
        for file in ["showcase/scripts/run_e2e_tests.sh", "showcase/scripts/build_e2e.sh", "frontend/build.mjs"]:
            self.assertNotIn(file, shared)
        self.assertFalse([f for f in shared if f.endswith((".css", ".scss"))], shared)

    def test_a_served_build_holds_its_inputs_but_not_the_desktop_app(self):
        shared = self.shared("run_e2e_tests.sh", served=True)
        for file in [
            "showcase/scripts/run_e2e_tests.sh",
            "showcase/scripts/build_e2e.sh",
            "frontend/build.mjs",
            "frontend/src/styles/base.scss",
            "products/web_analytics/manifest.tsx",
        ]:
            self.assertIn(file, shared)
        self.assertNotIn("showcase/scripts/run_mcp_integration.sh", shared)
        self.assertNotIn("products/desktop/apps/code/global.css", shared)

    def test_an_unknown_job_holds_every_script(self):
        shared = self.shared("", served=False)
        for file in ["showcase/scripts/run_e2e_tests.sh", "showcase/scripts/run_mcp_integration.sh"]:
            self.assertIn(file, shared)

    def test_staticfiles_resolve_against_restored_dist_esbuild_meta(self):
        # On a frontend:build cache hit, only frontend/dist (with .enact-esbuild-meta/) is restored.
        (self.repo / "frontend/app-esbuild-meta.json").unlink()
        meta_dir = self.repo / "frontend/dist/.enact-esbuild-meta"
        meta_dir.mkdir(parents=True)
        (self.repo / "frontend/src/App.tsx").parent.mkdir(parents=True, exist_ok=True)
        (self.repo / "frontend/src/App.tsx").write_text("export {}\n")
        (self.repo / "frontend/dist/index.js").write_text("console.log(1);\n")
        (meta_dir / "posthog-app-esbuild-meta.json").write_text(
            json.dumps(
                {
                    "inputs": {"src/App.tsx": {}},
                    "outputs": {"dist/index.js": {"inputs": {"src/App.tsx": {"bytesInOutput": 10}}}},
                }
            )
        )
        (self.repo / "staticfiles").mkdir(parents=True, exist_ok=True)
        (self.repo / "staticfiles/staticfiles.json").write_text(
            json.dumps({"paths": {"index.js": "index.abc123.js"}})
        )
        records = self.recording / "records"
        (records / "1.started").write_text("spec.ts\n")
        (records / "1.json").write_text(json.dumps({"footprint": {"reads": ["staticfiles/index.abc123.js"]}}))
        node = self.recording / "node/1"
        (node / "1.started").write_text("node\n")
        (node / "1.json").write_text(json.dumps({"reads": ["spec.ts"]}))
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_e2e_tests.sh"}
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "live_footprint.py"), "write", str(self.recording), "spec.ts=0"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertNotIn("read a build output without the build's record", result.stderr)
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        target = json.loads(written.read_text())["targets"]["spec.ts"]
        self.assertNotIn("outcome", target)
        self.assertIn("frontend/src/App.tsx", target["files"])

    def test_playwright_skip_records_mark_skipped_on_and_missing_records_are_partial(self):
        records = self.recording / "records"
        for idx, spec in enumerate(["pass.spec.ts", "skip.spec.ts", "unreported.spec.ts"], 1):
            (records / f"{idx}.started").write_text(f"{spec}\n")
            (records / f"{idx}.json").write_text(json.dumps({"footprint": {"reads": ["app.py"]}}))
            node = self.recording / f"node/{idx}"
            node.mkdir(parents=True, exist_ok=True)
            (node / "1.started").write_text("node\n")
            (node / "1.json").write_text(json.dumps({"reads": [spec]}))
        skips = self.recording / "skips"
        skips.mkdir(parents=True, exist_ok=True)
        (skips / "1.jsonl").write_text(
            json.dumps({"target": "pass.spec.ts", "outcome": "passed", "skipped": False, "reads": []}) + "\n"
        )
        (skips / "2.jsonl").write_text(
            json.dumps({"target": "skip.spec.ts", "outcome": "passed", "skipped": True, "reads": []}) + "\n"
        )
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_e2e_tests.sh"}
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "live_footprint.py"),
                "write",
                str(self.recording),
                "pass.spec.ts=0",
                "skip.spec.ts=0",
                "unreported.spec.ts=0",
            ],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        targets = json.loads(written.read_text())["targets"]
        platform = "linux" if sys.platform.startswith("linux") else sys.platform
        self.assertNotIn("skipped_on", targets["pass.spec.ts"])
        self.assertNotIn("outcome", targets["pass.spec.ts"])
        self.assertEqual(targets["skip.spec.ts"].get("skipped_on"), [platform])
        self.assertNotIn("outcome", targets["skip.spec.ts"])
        self.assertNotIn("skipped_on", targets["unreported.spec.ts"])
        self.assertEqual(targets["unreported.spec.ts"].get("outcome"), "partial")

    def test_mcp_skip_records_mark_skipped_and_missing_empty_or_invalid_records_are_partial(self):
        records = self.recording / "records"
        specs = [
            "pass.integration.test.ts",
            "pass_abs.integration.test.ts",
            "mixed_skip.integration.test.ts",
            "skip.integration.test.ts",
            "missing.integration.test.ts",
            "empty.integration.test.ts",
            "invalid_json.integration.test.ts",
            "empty_obj.integration.test.ts",
            "unknown_outcome.integration.test.ts",
            "string_skipped.integration.test.ts",
            "wrong_module.integration.test.ts",
        ]
        for idx, spec in enumerate(specs, 1):
            (records / f"{idx}.started").write_text(f"{spec}\n")
            (records / f"{idx}.json").write_text(json.dumps({"footprint": {"reads": ["app.py"]}}))
            node = self.recording / f"node/{idx}"
            node.mkdir(parents=True, exist_ok=True)
            (node / "1.started").write_text("node\n")
            (node / "1.json").write_text(json.dumps({"reads": [spec]}))
        skips = self.recording / "skips"
        skips.mkdir(parents=True, exist_ok=True)
        (skips / "1.jsonl").write_text(
            json.dumps({"target": specs[0], "outcome": "passed", "skipped": False, "reads": []}) + "\n"
        )
        (skips / "2.jsonl").write_text(
            json.dumps({"target": str(self.repo / specs[1]), "outcome": "passed", "skipped": False, "reads": []}) + "\n"
        )
        (skips / "3.jsonl").write_text(
            json.dumps({"target": str(self.repo / specs[2]), "outcome": "passed", "skipped": True, "reads": []}) + "\n"
        )
        (skips / "4.jsonl").write_text(
            json.dumps({"target": str(self.repo / specs[3]), "outcome": "skipped", "skipped": True, "reads": []}) + "\n"
        )
        # 5.jsonl intentionally missing
        (skips / "6.jsonl").write_text("\n   \n")
        (skips / "7.jsonl").write_text("{not valid json\n")
        (skips / "8.jsonl").write_text("{}\n")
        (skips / "9.jsonl").write_text(
            json.dumps({"target": specs[8], "outcome": "bogus", "skipped": False, "reads": []}) + "\n"
        )
        (skips / "10.jsonl").write_text(
            json.dumps({"target": specs[9], "outcome": "passed", "skipped": "false", "reads": []}) + "\n"
        )
        (skips / "11.jsonl").write_text(
            json.dumps({"target": "some/other.integration.test.ts", "outcome": "passed", "skipped": False, "reads": []}) + "\n"
        )
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_mcp_integration.sh"}
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "live_footprint.py"),
                "write",
                str(self.recording),
                *(f"{spec}=0" for spec in specs),
            ],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        targets = json.loads(written.read_text())["targets"]
        platform = "linux" if sys.platform.startswith("linux") else sys.platform
        for ok in specs[:2]:
            self.assertNotIn("skipped_on", targets[ok], ok)
            self.assertNotIn("outcome", targets[ok], ok)
        self.assertEqual(targets[specs[2]].get("skipped_on"), [platform])
        self.assertNotIn("outcome", targets[specs[2]])
        self.assertEqual(targets[specs[3]].get("skipped_on"), [platform])
        self.assertEqual(targets[specs[3]].get("outcome"), "partial")
        for bad in specs[4:]:
            self.assertNotIn("skipped_on", targets[bad], bad)
            self.assertEqual(targets[bad].get("outcome"), "partial", bad)

    def test_shared_files_dirs_and_loaded_are_deduplicated_from_targets(self):
        records = self.recording / "records"
        (records / "1.started").write_text("<shared>\n")
        (records / "1.json").write_text(
            json.dumps({"footprint": {"reads": ["app.py"], "dirs": ["posthog"], "loaded": ["mod_shared"]}})
        )
        (records / "2.started").write_text("spec.ts\n")
        (records / "2.json").write_text(
            json.dumps(
                {
                    "footprint": {
                        "reads": ["app.py", "spec_only.py"],
                        "dirs": ["posthog", "spec_dir"],
                        "loaded": ["mod_shared", "mod_spec"],
                    }
                }
            )
        )
        node = self.recording / "node/1"
        (node / "1.started").write_text("node\n")
        (node / "1.json").write_text(json.dumps({"reads": ["spec.ts"]}))
        raw = self.written_map("run_mcp_integration.sh")
        self.assertIn("app.py", raw["shared"]["files"])
        self.assertIn("posthog", raw["shared"]["dirs"])
        self.assertIn("mod_shared", raw["shared"]["loaded"])
        target = raw["targets"]["spec.ts"]
        self.assertNotIn("app.py", target["files"])
        self.assertIn("spec_only.py", target["files"])
        self.assertEqual(target["dirs"], ["spec_dir"])
        self.assertEqual(target["loaded"], ["mod_spec"])

    def test_stable_by_file_reverse_map_frontend_select_and_unrelated_skip_controls(self):
        """Reverse-mapping hashed bundles through frontend/dist/meta.json stableByFile selects
        specs on mapped frontend edits, skips unrelated frontend/backend edits, and fails closed
        on unmapped or dangling aliases."""
        (self.repo / "frontend/app-esbuild-meta.json").unlink()
        dist = self.repo / "frontend/dist"
        dist.mkdir(parents=True)
        for rel in [
            "frontend/src/App.tsx",
            "frontend/src/Unrelated.tsx",
            "products/billing/frontend/Billing.tsx",
            "posthog/api/billing.py",
            "posthog/api/unrelated_backend.py",
        ]:
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text("export {}\n")
        for asset in [
            "App-S1DB24489F6.js",
            "Unknown-SDEADBEEF01.js",
            "Broken-S0000000000.js",
            "EmptyAlias-S1111111111.js",
        ]:
            (dist / asset).write_text("console.log(1);\n")
        (dist / "meta.json").write_text(
            json.dumps(
                {
                    "inputs": {
                        "src/App.tsx": {},
                        "../products/billing/frontend/Billing.tsx": {},
                        "src/Unrelated.tsx": {},
                    },
                    "outputs": {
                        "dist/App-ABCD1234.js": {
                            "entryPoint": "src/index.tsx",
                            "inputs": {
                                "src/App.tsx": {"bytesInOutput": 100},
                                "../products/billing/frontend/Billing.tsx": {"bytesInOutput": 50},
                            },
                        },
                        "dist/Other-99999999.js": {
                            "inputs": {"src/Unrelated.tsx": {"bytesInOutput": 40}},
                        },
                        "dist/Empty-11111111.js": {
                            "inputs": {},
                        },
                    },
                    "stableByFile": {
                        "App-ABCD1234.js": "App-S1DB24489F6.js",
                        "Other-99999999.js": "Other-S9999999999.js",
                        "Missing-00000000.js": "Broken-S0000000000.js",
                        "Empty-11111111.js": "EmptyAlias-S1111111111.js",
                    },
                }
            )
        )
        specs = [
            ("billing.spec.ts", ["staticfiles/App-S1DB24489F6.js", "posthog/api/billing.py"]),
            ("unmapped.spec.ts", ["staticfiles/Unknown-SDEADBEEF01.js"]),
            ("broken_alias.spec.ts", ["staticfiles/Broken-S0000000000.js"]),
            ("empty_alias.spec.ts", ["staticfiles/EmptyAlias-S1111111111.js"]),
        ]
        records = self.recording / "records"
        for idx, (spec, reads) in enumerate(specs, 1):
            (records / f"{idx}.started").write_text(f"{spec}\n")
            (records / f"{idx}.json").write_text(json.dumps({"footprint": {"reads": reads}}))
            node = self.recording / f"node/{idx}"
            node.mkdir(parents=True, exist_ok=True)
            (node / "1.started").write_text("node\n")
            (node / "1.json").write_text(json.dumps({"reads": [spec]}))
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_e2e_tests.sh"}
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "live_footprint.py"),
                "write",
                str(self.recording),
                *(f"{spec}=0" for spec, _ in specs),
            ],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        raw = json.loads(written.read_text())
        stats = json.loads(next(out.glob("*.stats")).read_text())
        shared_files = set(raw["shared"]["files"])
        billing = raw["targets"]["billing.spec.ts"]
        billing_files = shared_files | set(billing["files"])
        # Frontend-select control: mapped frontend sources select billing.spec.ts, complete.
        self.assertNotIn("outcome", billing)
        self.assertIn("frontend/src/App.tsx", billing_files)
        self.assertIn("products/billing/frontend/Billing.tsx", billing_files)
        self.assertIn("posthog/api/billing.py", billing_files)
        # Backend-skip / unrelated-frontend control: unrelated files do NOT select billing.spec.ts.
        self.assertNotIn("frontend/src/Unrelated.tsx", billing_files)
        self.assertNotIn("posthog/api/unrelated_backend.py", billing_files)
        # Fail-closed fallback: unmapped, dangling, and empty-input aliases stay partial.
        for bad, asset in [
            ("unmapped.spec.ts", "staticfiles/Unknown-SDEADBEEF01.js"),
            ("broken_alias.spec.ts", "staticfiles/Broken-S0000000000.js"),
            ("empty_alias.spec.ts", "staticfiles/EmptyAlias-S1111111111.js"),
        ]:
            self.assertEqual(raw["targets"][bad].get("outcome"), "partial", bad)
            self.assertTrue(
                any(asset in reason for reason in stats["opaque"].get(bad, [])),
                (bad, stats["opaque"].get(bad)),
            )

    def test_manifest_css_group_without_producer_inputs_stays_partial(self):
        """Regression for 742-sol: a static CSS read backed by a manifest CSS group with JS-only
        esbuild metadata and a normal backend read MUST stay partial, never complete with zero CSS
        edges."""
        (self.repo / "frontend/app-esbuild-meta.json").unlink()
        dist = self.repo / "frontend/dist"
        meta_dir = dist / ".enact-esbuild-meta"
        meta_dir.mkdir(parents=True)
        for rel in [
            "frontend/src/index.tsx",
            "posthog/views.py",
        ]:
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text("x\n")
        for asset in ["styles-12345678.css", "lazy-87654321.css"]:
            (dist / asset).write_text("body { color: red; }\n")
        # JS-only esbuild metadata: no CSS outputs or CSS inputs recorded.
        (meta_dir / "posthog-app-esbuild-meta.json").write_text(
            json.dumps(
                {
                    "inputs": {"src/index.tsx": {}},
                    "outputs": {
                        "dist/App-ABCD1234.js": {
                            "entryPoint": "src/index.tsx",
                            "inputs": {"src/index.tsx": {"bytesInOutput": 100}},
                        },
                    },
                }
            )
        )
        (dist / "stable-chunks-manifest.json").write_text(
            json.dumps(
                {
                    "imports": {
                        "@css/lazy": "static/lazy-87654321.css",
                    },
                    "eagerCss": ["static/styles-12345678.css"],
                }
            )
        )
        specs = [
            ("eager_css.spec.ts", ["staticfiles/styles-12345678.css", "posthog/views.py"]),
            ("lazy_css.spec.ts", ["staticfiles/lazy-87654321.css", "posthog/views.py"]),
        ]
        records = self.recording / "records"
        for idx, (spec, reads) in enumerate(specs, 1):
            (records / f"{idx}.started").write_text(f"{spec}\n")
            (records / f"{idx}.json").write_text(json.dumps({"footprint": {"reads": reads}}))
            node = self.recording / f"node/{idx}"
            node.mkdir(parents=True, exist_ok=True)
            (node / "1.started").write_text("node\n")
            (node / "1.json").write_text(json.dumps({"reads": [spec]}))
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_e2e_tests.sh"}
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "live_footprint.py"),
                "write",
                str(self.recording),
                *(f"{spec}=0" for spec, _ in specs),
            ],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        raw = json.loads(written.read_text())
        stats = json.loads(next(out.glob("*.stats")).read_text())
        for spec, asset in [
            ("eager_css.spec.ts", "staticfiles/styles-12345678.css"),
            ("lazy_css.spec.ts", "staticfiles/lazy-87654321.css"),
        ]:
            self.assertEqual(raw["targets"][spec].get("outcome"), "partial", spec)
            self.assertTrue(
                any(asset in reason for reason in stats["opaque"].get(spec, [])),
                (spec, stats["opaque"].get(spec)),
            )

    def test_playwright_reporter_outcome_controls_all_skipped_mixed_and_executed(self):
        """All-skipped Playwright specs stay partial even when app startup/health reads were
        recorded; mixed and genuinely executed specs stay complete."""
        specs = [
            "products/billing/frontend/e2e/organization-billing-api.spec.ts",
            "mixed.spec.ts",
            "executed.spec.ts",
            "multi_mixed.spec.ts",
            "multi_all_skipped.spec.ts",
        ]
        records = self.recording / "records"
        for idx, spec in enumerate(specs, 1):
            (records / f"{idx}.started").write_text(f"{spec}\n")
            # App process recorded startup/health reads for every spec, including all-skipped ones.
            (records / f"{idx}.json").write_text(json.dumps({"footprint": {"reads": ["posthog/views.py"]}}))
            node = self.recording / f"node/{idx}"
            node.mkdir(parents=True, exist_ok=True)
            (node / "1.started").write_text("node\n")
            (node / "1.json").write_text(json.dumps({"reads": [spec]}))
        skips = self.recording / "skips"
        skips.mkdir(parents=True, exist_ok=True)
        # 1. All-skipped (zero test bodies executed)
        (skips / "1.jsonl").write_text(
            json.dumps({"target": specs[0], "outcome": "skipped", "skipped": True, "reads": []}) + "\n"
        )
        # 2. Mixed (some executed, some skipped)
        (skips / "2.jsonl").write_text(
            json.dumps({"target": specs[1], "outcome": "passed", "skipped": True, "reads": []}) + "\n"
        )
        # 3. Genuinely executed (zero skipped)
        (skips / "3.jsonl").write_text(
            json.dumps({"target": specs[2], "outcome": "passed", "skipped": False, "reads": []}) + "\n"
        )
        # 4. Multi-line mixed (one skipped, one passed)
        (skips / "4.jsonl").write_text(
            json.dumps({"target": specs[3], "outcome": "skipped", "skipped": True, "reads": []})
            + "\n"
            + json.dumps({"target": specs[3], "outcome": "passed", "skipped": False, "reads": []})
            + "\n"
        )
        # 5. Multi-line all-skipped
        (skips / "5.jsonl").write_text(
            json.dumps({"target": specs[4], "outcome": "skipped", "skipped": True, "reads": []})
            + "\n"
            + json.dumps({"target": specs[4], "outcome": "skipped", "skipped": True, "reads": []})
            + "\n"
        )
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_e2e_tests.sh"}
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "live_footprint.py"),
                "write",
                str(self.recording),
                *(f"{spec}=0" for spec in specs),
            ],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        targets = json.loads(written.read_text())["targets"]
        stats = json.loads(next(out.glob("*.stats")).read_text())
        platform = "linux" if sys.platform.startswith("linux") else sys.platform

        # All-skipped: retains skipped_on AND stays partial.
        for all_skipped_spec in (specs[0], specs[4]):
            self.assertEqual(targets[all_skipped_spec].get("skipped_on"), [platform], all_skipped_spec)
            self.assertEqual(targets[all_skipped_spec].get("outcome"), "partial", all_skipped_spec)
            self.assertIn("all tests in spec were skipped", stats["opaque"].get(all_skipped_spec, []))

        # Mixed: retains skipped_on and stays complete.
        for mixed_spec in (specs[1], specs[3]):
            self.assertEqual(targets[mixed_spec].get("skipped_on"), [platform], mixed_spec)
            self.assertNotIn("outcome", targets[mixed_spec], mixed_spec)

        # Genuinely executed: no skipped_on and complete.
        self.assertNotIn("skipped_on", targets[specs[2]])
        self.assertNotIn("outcome", targets[specs[2]])


# The spec's runner: reads a.txt, starts a worker that reads b.txt and then never returns (as
# esbuild's thread), and exits as soon as the worker has read.
MAIN = """
import fs from 'node:fs'
import { Worker } from 'node:worker_threads'
fs.readFileSync('a.txt')
const worker = process.argv[2] === 'eval'
    ? new Worker(fs.readFileSync('worker.cjs', 'utf8'), { eval: true })
    : new Worker(new URL('./worker.cjs', import.meta.url))
worker.unref()
worker.once('message', () => process.exit(0))
"""
WORKER = """
const fs = require('fs')
const { parentPort } = require('worker_threads')
fs.readFileSync('b.txt')
parentPort.postMessage('read')
setInterval(() => {}, 1000)
"""


class NodeReadsTest(unittest.TestCase):
    """node_reads.mjs records a spec's Node.js processes and their worker threads (live_footprint.py
    turns the records into its footprint). A worker thread can end with its process without an exit
    event: esbuild's sync-transform thread, which tsx starts on a cold cache (the first
    copy-instructions.ts run of each mcp recording), never returns. Its reads count, and the spec is
    complete when every worker recorded; a worker that never ran the preload (an eval worker) leaves
    the spec incomplete.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        for name, text in [("a.txt", "a\n"), ("b.txt", "b\n"), ("main.mjs", MAIN), ("worker.cjs", WORKER)]:
            (self.repo / name).write_text(text)
        # No production build: the app served none.
        (self.repo / "frontend").mkdir()
        self.recording = self.repo / "recording"
        (self.recording / "records").mkdir(parents=True)
        # The app's record for the spec: it ran some Python.
        (self.recording / "records/1.started").write_text("spec.ts\n")
        (self.recording / "records/1.json").write_text(json.dumps({"footprint": {"reads": ["app.py"]}}))

    def footprint(self, mode: str) -> dict:
        env = helper_env() | {
            "ENACT_NODE_READS": str(self.recording / "node/1"),
            "ENACT_FOOTPRINT_ROOT": str(self.repo),
            "NODE_OPTIONS": f"--import {SCRIPTS / 'node_reads.mjs'}",
        }
        subprocess.run(["node", "main.mjs", mode], cwd=self.repo, env=env, check=True, timeout=60)
        out = self.repo / "maps"
        env = helper_env() | {"ENACT_FOOTPRINT_DIR": str(out), "LIVE_JOB": "run_mcp_integration.sh"}
        env.pop("NODE_OPTIONS", None)
        subprocess.run(
            [sys.executable, str(SCRIPTS / "live_footprint.py"), "write", str(self.recording), "spec.ts=0"],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
        )
        (written,) = [p for p in out.iterdir() if p.suffix == ".json"]
        return json.loads(written.read_text())["targets"]["spec.ts"]

    def test_a_worker_ending_with_its_process_records_its_reads(self):
        target = self.footprint("file")
        self.assertNotIn("outcome", target)
        for file in ["a.txt", "b.txt", "worker.cjs", "main.mjs"]:
            self.assertIn(file, target["files"])

    def test_a_worker_without_the_preload_leaves_the_spec_incomplete(self):
        target = self.footprint("eval")
        self.assertIn("outcome", target)
        self.assertNotIn("b.txt", target["files"])
        self.assertTrue(os.listdir(self.recording / "node/1"))


class PytestFootprintOutcomesTest(unittest.TestCase):
    """Contract matrix for pytest_footprint._outcomes_and_skipped (Astra 201)."""

    def _load_plugin(self):
        import importlib.util
        import types

        repo_root = Path(__file__).resolve().parents[5]
        plugin_path = Path(__file__).resolve().parents[2] / "pytest_plugins" / "pytest_footprint.py"
        core_path = repo_root / "crates" / "enact-runner" / "recorders" / "python" / "enact_footprint.py"
        old_dir = os.environ.pop("ENACT_FOOTPRINT_DIR", None)
        old_core = os.environ.get("ENACT_FOOTPRINT_CORE")
        stubbed_pytest = False
        if "pytest" not in sys.modules:
            try:
                __import__("pytest")
            except ModuleNotFoundError:
                stub = types.ModuleType("pytest")
                stub.hookimpl = lambda *a, **kw: (lambda fn: fn)
                stub.Module = type("Module", (), {})
                sys.modules["pytest"] = stub
                stubbed_pytest = True
        if core_path.is_file():
            os.environ["ENACT_FOOTPRINT_CORE"] = str(core_path)
        try:
            spec = importlib.util.spec_from_file_location("pytest_footprint_unit", plugin_path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        finally:
            if stubbed_pytest:
                sys.modules.pop("pytest", None)
            if old_dir is not None:
                os.environ["ENACT_FOOTPRINT_DIR"] = old_dir
            if old_core is not None:
                os.environ["ENACT_FOOTPRINT_CORE"] = old_core
            elif core_path.is_file():
                os.environ.pop("ENACT_FOOTPRINT_CORE", None)

    def test_completion_witness_contract_matrix(self):
        mod = self._load_plugin()
        # Clean session: passing, failed, deselected, module-skipped
        mod.collected.clear()
        mod.finished.clear()
        mod.failed.clear()
        mod.collection_failed.clear()
        mod.collected_modules.clear()
        mod.deselected.clear()
        mod.skipped.clear()
        mod.session_collection_failed = False
        mod.session_exitstatus = 0

        mod.collected.update({"t_pass.py": 2, "t_fail.py": 1, "t_partial.py": 2})
        mod.finished.update({"t_pass.py": 2, "t_fail.py": 1, "t_partial.py": 1})
        mod.failed.add("t_fail.py")
        mod.deselected.add("t_deselected.py")
        mod.skipped.add("t_mod_skip.py")
        mod.collected_modules.update({"t_empty_clean.py", "t_deselected.py"})

        targets = [
            "t_pass.py",
            "t_fail.py",
            "t_partial.py",
            "t_deselected.py",
            "t_mod_skip.py",
            "t_empty_clean.py",
            "t_unwitnessed.py",
        ]
        outcomes, skipped_dict = mod._outcomes_and_skipped(targets)
        self.assertNotIn("t_pass.py", outcomes)
        self.assertNotIn("t_mod_skip.py", outcomes)
        self.assertNotIn("t_empty_clean.py", outcomes)
        self.assertEqual([mod.PLATFORM], skipped_dict["t_mod_skip.py"])
        for bad in ("t_fail.py", "t_partial.py", "t_deselected.py", "t_unwitnessed.py"):
            self.assertIn(bad, outcomes, f"{bad} must be incomplete")
            self.assertIn("incomplete", outcomes[bad])

        # Unfinished session (exitstatus is None, e.g. crash before sessionfinish):
        # cleanly collected empty module cannot claim completion.
        mod.session_exitstatus = None
        outcomes_crash, _ = mod._outcomes_and_skipped(["t_empty_clean.py", "t_mod_skip.py"])
        self.assertIn("t_empty_clean.py", outcomes_crash)
        self.assertIn("t_mod_skip.py", outcomes_crash)

        # Collection-failed session (exit 2): collection error + unrun sibling + module-skip + empty all incomplete
        mod.collected.clear()
        mod.finished.clear()
        mod.failed.clear()
        mod.collection_failed.clear()
        mod.collected_modules.clear()
        mod.deselected.clear()
        mod.skipped.clear()
        mod.session_collection_failed = True
        mod.session_exitstatus = 2
        mod.collection_failed.add("t_err.py")
        mod.collected["t_sibling.py"] = 3
        mod.skipped.add("t_mod_skip.py")
        mod.collected_modules.add("t_empty_clean.py")

        outcomes2, _ = mod._outcomes_and_skipped(
            ["t_err.py", "t_sibling.py", "t_mod_skip.py", "t_empty_clean.py"]
        )
        self.assertEqual(
            outcomes2,
            {
                "t_err.py": {"incomplete": {"exit": 2}},
                "t_sibling.py": {"incomplete": {"exit": 2}},
                "t_mod_skip.py": {"incomplete": {"exit": 2}},
                "t_empty_clean.py": {"incomplete": {"exit": 2}},
            },
        )

    def test_partial_file_selection_three_row_table(self):
        """Astra 225 3-row regression table: whole file -> complete, -k first -> incomplete,
        explicit file.py::test_first -> incomplete; whole-file or enclosing-dir operands override ::."""
        mod = self._load_plugin()

        def reset():
            mod.collected.clear()
            mod.finished.clear()
            mod.failed.clear()
            mod.collection_failed.clear()
            mod.collected_modules.clear()
            mod.deselected.clear()
            mod.node_filtered.clear()
            mod.skipped.clear()
            mod.session_collection_failed = False
            mod.session_exitstatus = 0

        # Row 1: Whole file (2 passed) -> complete
        reset()
        mod.collected["tests/test_pair.py"] = 2
        mod.finished["tests/test_pair.py"] = 2
        outcomes, _ = mod._outcomes_and_skipped(["tests/test_pair.py"])
        self.assertNotIn("tests/test_pair.py", outcomes)

        # Row 2: Same file with `-k first` (1 passed, 1 deselected) -> incomplete
        reset()
        mod.collected["tests/test_pair.py"] = 1
        mod.finished["tests/test_pair.py"] = 1
        mod.deselected.add("tests/test_pair.py")
        outcomes, _ = mod._outcomes_and_skipped(["tests/test_pair.py"])
        self.assertEqual(outcomes, {"tests/test_pair.py": {"incomplete": {"exit": 1}}})

        # Row 3: Explicit `tests/test_pair.py::test_first` (1 passed, no deselection hook) -> incomplete
        reset()
        mod.collected["tests/test_pair.py"] = 1
        mod.finished["tests/test_pair.py"] = 1
        mod.node_filtered.update(mod._node_only_files(["tests/test_pair.py::test_first"]))
        self.assertIn("tests/test_pair.py", mod.node_filtered)
        outcomes, _ = mod._outcomes_and_skipped(["tests/test_pair.py"])
        self.assertEqual(outcomes, {"tests/test_pair.py": {"incomplete": {"exit": 1}}})

        # Whole-file or enclosing-directory operands alongside :: restore whole-file completeness.
        self.assertEqual(
            mod._node_only_files(["tests/test_pair.py", "tests/test_pair.py::test_first"]),
            set(),
        )
        self.assertEqual(
            mod._node_only_files(["tests", "tests/test_pair.py::test_first"]),
            set(),
        )
        self.assertEqual(
            mod._node_only_files(["tests/test_pair.py::TestCls::test_first"]),
            {"tests/test_pair.py"},
        )


if __name__ == "__main__":
    unittest.main()

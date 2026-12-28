import sys
import unittest
from pathlib import Path

OVERLAY_DIR = Path(__file__).resolve().parents[3]
ENACT_DIR = OVERLAY_DIR / ".enact"
SCRIPTS_DIR = OVERLAY_DIR / "showcase" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import native_addon_cache  # noqa: E402


class BuiltDistGuardsTest(unittest.TestCase):
    def test_nodejs_addons_watches_all_six_crate_trees_without_workspace_cargo_lock(self) -> None:
        addons_cue = (ENACT_DIR / "comp_nodejs_addons.cue").read_text(encoding="utf-8")
        watch_section = addons_cue.split("watch_paths:", 1)[1].split("depends_on:", 1)[0]
        for expected in (
            '"rust/common/hogvm/Cargo.toml"',
            '"rust/common/hogvm/build.rs"',
            '"rust/common/hogvm/src/**"',
            '"rust/common/hogvm/node/**"',
            '"rust/replay-anonymizer/Cargo.toml"',
            '"rust/replay-anonymizer/src/**"',
            '"rust/replay-anonymizer-node/**"',
            '"rust/ai-research/replay-core-v4/Cargo.toml"',
            '"rust/ai-research/replay-core-v4/src/**"',
            '"rust/ai-research/replay-core-v4-node/**"',
        ):
            self.assertIn(expected, watch_section)
        self.assertNotIn('"rust/Cargo.lock"', watch_section)
        self.assertNotIn('"rust/Cargo.toml"', watch_section)

        key_section = addons_cue.split("let _addonsKey =", 1)[1].split("name:", 1)[0]
        self.assertIn('"rust/Cargo.toml"', key_section)
        self.assertIn('"rust/Cargo.lock"', key_section)

        for name, spec in native_addon_cache.ADDONS.items():
            self.assertIn(
                ".enact/env/nodejs-rust/enve.lock",
                spec.inputs,
                f"{name} missing .enact/env/nodejs-rust/enve.lock",
            )

    def test_e2e_rust_bins_include_worker_routing(self) -> None:
        e2e_cue = (ENACT_DIR / "comp_e2e.cue").read_text(encoding="utf-8")
        self.assertIn('"rust/ingestion/worker-routing/**"', e2e_cue)
        self.assertIn("rust/ingestion-worker-proto rust/ingestion/worker-routing", e2e_cue)

    def test_plugin_transpiler_watches_esbuilder(self) -> None:
        pt_cue = (ENACT_DIR / "comp_plugin_transpiler.cue").read_text(encoding="utf-8")
        watch_section = pt_cue.split("watch_paths:", 1)[1].split("jobs:", 1)[0]
        self.assertIn('"common/esbuilder/**"', watch_section)

    def test_mcp_shared_copied_inputs_are_watched_scoped_and_derived(self) -> None:
        mcp_cue = (ENACT_DIR / "comp_mcp.cue").read_text(encoding="utf-8")
        ci_cue = (ENACT_DIR / "ci.cue").read_text(encoding="utf-8")
        for path in (
            "products/posthog_ai/skills/querying-posthog-data/references/guidelines.md",
            "products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
        ):
            self.assertGreaterEqual(mcp_cue.count(f'"{path}"'), 2, f"{path} must be in watch_paths and workspace_scope")
            self.assertIn(f'"{path}"', ci_cue)
        self.assertNotIn('"products/*/skills/**"', mcp_cue)
        self.assertIn('"services/mcp/shared/guidelines.md"', ci_cue)
        self.assertIn('"services/mcp/shared/parser_recipe_examples.yaml"', ci_cue)

    def test_frontend_watches_agent_contracts(self) -> None:
        fe_cue = (ENACT_DIR / "comp_frontend.cue").read_text(encoding="utf-8")
        watch_section = fe_cue.split("watch_paths:", 1)[1].split("workspace_scope:", 1)[0]
        self.assertIn('"packages/agent/packages/agent-contracts/**"', watch_section)


if __name__ == "__main__":
    unittest.main()

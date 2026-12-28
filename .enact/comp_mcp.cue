package replay

pipeline: components: mcp: {
	name:        "mcp"
	kind:        "service"
	root:        "services/mcp"
	depends_on:  ["js-root", "quill", "frontend"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"services/mcp/**",
		"products/posthog_ai/skills/querying-posthog-data/references/guidelines.md",
		"products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
		".enact/comp_mcp.cue",
		".enact/vitest/**",
	]
	workspace_scope: include: [
		"services/mcp",
		"frontend/package.json",
		"frontend/src/mocks/fixtures/api/projects/team_id/insights",
		"products/*/package.json",
		"products/*/mcp",
		"products/product_analytics/frontend/insights/funnels/shared",
		"products/posthog_ai/skills/querying-posthog-data/references/guidelines.md",
		"products/ai_observability/backend/prompts/parser_recipe_examples.yaml",
		"packages/quill",
		"packages/llm-normalizer",
		"patches",
		"bin",
	]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: {
		full_component_paths: [
			".enact/vitest/run_mcp_unit_tests.sh",
			".enact/vitest/vitest.sh",
			".enact/vitest/mcp.noglobal.config.mts",
			"services/mcp/tests/global-setup.ts",
			"services/mcp/vitest.config.mts",
		]
		tests: ["services/mcp/tests/unit/**/*.test.ts"]
	}
	shards: 4
	record_resources: {cpus: 4, memory_mb: 8192}
	resources: {cpus: 4, memory_mb: 6144}
	lint: "pnpm --filter=@posthog/mcp lint"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "bash -c 'pnpm --filter @posthog/quill-charts build && exec ../../.enact/vitest/run_mcp_unit_tests.sh {relative_targets}'"}]
	}
}

package replay

import "list"

// Minimal frontend files referenced statically by scripts/fixtures under services/mcp
// so mcp_hono and mcp_workers pass clean sparse-cone checks without depending on frontend.
_mcpFrontendConeExtras: [
	"frontend/bin/ci-report/update-ci-report.mjs",
	"frontend/src/mocks/fixtures/api/projects/team_id/insights",
	"frontend/src/lib/agentScopes.generated.ts",
	"frontend/src/queries/schema.json",
	"frontend/src/products.tsx",
	"frontend/src/scenes/settings/types.ts",
	"frontend/src/taxonomy/core-filter-definitions-by-group.json",
]

pipeline: components: {
	mcp: {
		name:             "mcp"
		kind:             "service"
		root:             "services/mcp"
		depends_on:       ["js-root", "quill", "frontend"]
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
			tests: ["services/mcp/tests/**/*.test.ts"]
			exclude: [
				"services/mcp/tests/workers/**",
				"services/mcp/tests/hono/**",
			]
			not_run: [
				{
					tests:  ["services/mcp/tests/**/*.integration.test.ts"]
					reason: "upstream's ci-mcp.yml:integration-tests requires a live PostHog stack (Postgres, Persons DB, ClickHouse, Redis, Kafka, SeaweedFS, Temporal, Rust feature-flags/personhog, Django granian, Celery, generate_demo_data, UI apps build)"
				},
				{
					tests:  ["services/mcp/tests/live/**"]
					reason: "upstream's scheduled ci-mcp-live-canary.yml downloads the live context-mill release archive over the network"
				},
			]
		}
		shards:           4
		record_resources: {cpus: 4, memory_mb: 8192}
		resources:        {cpus: 4, memory_mb: 6144}
		lint:             "pnpm --filter=@posthog/mcp lint"
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{command: "bash -c 'pnpm --filter @posthog/quill-charts build && exec ../../.enact/vitest/run_mcp_unit_tests.sh {relative_targets}'"}]
		}
	}

	mcp_hono: {
		name:             "mcp_hono"
		kind:             "service"
		root:             "services/mcp"
		depends_on:       ["js-root"]
		technology:       "typescript"
		environment_file: ".enact/env/node/enve.cue"
		watch_paths: [
			"services/mcp/**",
			"products/*/mcp/**",
			"products/notebooks/notebook-widget-catalog.json",
			"products/notebooks/notebookResultPreview.ts",
			"packages/llm-normalizer/**",
			".enact/comp_mcp.cue",
			".enact/vitest/**",
		]
		workspace_scope: include: list.Concat([[
			"services/mcp",
			"frontend/package.json",
			"products/*/package.json",
			"products/*/mcp",
			"products/notebooks/notebook-widget-catalog.json",
			"products/notebooks/notebookResultPreview.ts",
			"packages/quill",
			"packages/llm-normalizer",
			"patches",
			"bin",
		], _mcpFrontendConeExtras])
		recorder:    "own_linux"
		recorded_by: ["enact-node"]
		target_scope: {
			full_component_paths: [
				".enact/vitest/vitest.sh",
				"services/mcp/vitest.hono.config.mts",
				"services/mcp/tests/hono/setup.ts",
			]
			tests: ["services/mcp/tests/hono/**/*.test.ts"]
		}
		shards:           1
		record_resources: {cpus: 4, memory_mb: 6144}
		resources:        {cpus: 3, memory_mb: 5120}
		jobs: test: {
			pr_pass_reuse: true
			// Vitest's default is one worker per CPU the container may burst to, less one: 11 on
			// a 4-CPU row, where the tool catalog's 10 s beforeAll hooks time out. This is the
			// count enact derives from the job's CPUs and memory.
			tasks: [{command: #"bash -c 'exec ../../.enact/vitest/vitest.sh run --config vitest.hono.config.mts --maxWorkers="${ENACT_SHARD_WORKERS:-2}" "$@"' _ {relative_targets}"#}]
		}
	}

	mcp_workers: {
		name:             "mcp_workers"
		kind:             "service"
		root:             "services/mcp"
		depends_on:       ["js-root"]
		technology:       "typescript"
		environment_file: ".enact/env/node/enve.cue"
		watch_paths: [
			"services/mcp/**",
			"products/notebooks/notebook-widget-catalog.json",
			".enact/comp_mcp.cue",
		]
		workspace_scope: include: list.Concat([[
			"services/mcp",
			"frontend/package.json",
			"products/*/package.json",
			"products/*/mcp",
			"products/notebooks/notebook-widget-catalog.json",
			"packages/quill",
			"packages/llm-normalizer",
			"patches",
			"bin",
		], _mcpFrontendConeExtras])
		recorder: "trace"
		target_scope: {
			full_component_paths: [
				"services/mcp/vitest.workers.config.mts",
				"services/mcp/wrangler.jsonc",
				"services/mcp/tests/workers/fixtures/handlers.ts",
			]
			tests: ["services/mcp/tests/workers/**/*.test.ts"]
		}
		shards:           1
		record_resources: {cpus: 2, memory_mb: 4096}
		resources:        {cpus: 2, memory_mb: 4096}
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{command: "pnpm exec vitest run --config vitest.workers.config.mts {relative_targets}"}]
		}
	}
}

package replay

// Complete last 129 frontend targets (fe-4 99 + fe-5 30) on ax102 512 MiB (77c6e55662).

pipeline: components: frontend: {
	name:        "frontend"
	kind:        "service"
	root:        "."
	depends_on:  ["js-root", "quill", "replay_shared", "hogvm"]
	technology:       "typescript"
	toolchain: node: {
		package_manager: "pnpm"
		workspaces: ["frontend", "common/storybook"]
	}
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"frontend/**",
		"products/*/frontend/**",
		"products/*/*.{ts,tsx,json}",
		"docs/onboarding/**",
		"common/esbuilder/**",
		"common/storybook/**",
		"common/tailwind/**",
		"packages/llm-normalizer/**",
		"products/*/mcp/**",
		".kearc",
		"posthog.json",
		"postcss.config.js",
		".github/scripts/jest-retries.cjs",
		"posthog/hogql_queries/utils/breakdowns.py",
		".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
		"playwright/playwright.quarantine.ts",
		"services/mcp/src/tools/generated/logs.ts",
		"services/mcp/schema/generated-tool-definitions.json",
		"bin/lint-complexity.mjs",
		"showcase/scripts/run_frontend_tests.sh",
		".enact/comp_frontend.cue",
	]
	workspace_scope: include: [
		"frontend",
		"products",
		"packages",
		"common",
		"docs/onboarding",
		".github/scripts/jest-retries.cjs",
		"posthog/hogql_queries/utils/breakdowns.py",
		".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
		"playwright/playwright.quarantine.ts",
		"services/mcp/src/tools/generated/logs.ts",
		"services/mcp/schema/generated-tool-definitions.json",
		"patches",
		"showcase/scripts",
		"bin",
	]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: {
		tests: [
			"frontend/src/**/*.test.ts",
			"frontend/src/**/*.test.tsx",
			"frontend/src/**/*.spec.ts",
			"frontend/src/**/*.spec.tsx",
			"frontend/bin/**/*.test.ts",
			"frontend/bin/**/*.test.tsx",
			"frontend/plugins/**/*.test.ts",
			"frontend/plugins/**/*.test.tsx",
			"products/*/frontend/**/*.test.ts",
			"products/*/frontend/**/*.test.tsx",
			"products/*/*.test.ts",
			"products/*/*.test.tsx",
			"products/product_analytics/frontend/insights/insightScene/InsightPageHeader.spec.tsx",
			"packages/llm-normalizer/src/**/*.test.ts",
			"packages/llm-normalizer/src/**/*.test.tsx",
			"products/*/mcp/**/*.test.ts",
			"products/*/mcp/**/*.test.tsx",
			"common/esbuilder/**/*.test.ts",
			"common/esbuilder/**/*.test.tsx",
			"common/storybook/**/*.test.ts",
			"common/storybook/**/*.test.tsx",
		]
		incidental_reads: [
			".gitignore",
			"**/.gitignore",
			"products/desktop/**",
			"products/mobile/**",
			"products/visual_review/cli/**",
			"products/canvas/packages/canvas_builder/package.json",
			"playwright/package.json",
			"playwright/playwright.quarantine.reporter.ts",
		]
	}
	shards: 16
	record_resources: resources
	resources: {cpus: 3, memory_mb: 4608}
	jobs: test: {
		pr_pass_reuse: true
		// Drop files that passed on an earlier push of the PR before sharding.
		pr_pass_reuse_files: true
		tasks: [{command: "bash -c 'showcase/scripts/exclusive.sh frontend-build-products pnpm --dir frontend build:products && ENACT_JEST_BATCHED_MARKER=1 exec showcase/scripts/run_frontend_tests.sh @{targets_file}'"}]
	}
}

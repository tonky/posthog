package replay

// Complete last 129 frontend targets (fe-4 99 + fe-5 30) on ax102 512 MiB (77c6e55662).

pipeline: components: frontend: {
	name:        "frontend"
	kind:        "service"
	root:        "frontend"
	depends_on:  ["js-root", "quill", "replay_shared", "hogvm"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: [
		"frontend/**",
		"products/*/frontend/**",
		"products/*/*.{ts,tsx,json}",
		"docs/onboarding/**",
		"common/esbuilder/**",
		"common/tailwind/**",
		"packages/llm-normalizer/**",
		".kearc",
		"posthog.json",
		"postcss.config.js",
		".github/scripts/jest-retries.cjs",
		"posthog/hogql_queries/utils/breakdowns.py",
		".agents/skills/modifying-taxonomic-filter/references/telemetry-contract.md",
		"playwright/playwright.quarantine.ts",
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
		"patches",
		"showcase/scripts",
		"bin",
	]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: tests: ["frontend/src/**/*.test.ts", "frontend/src/**/*.test.tsx"]
	shards: 8
	record_resources: resources
	resources: {cpus: 3, memory_mb: 4608}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "bash -c '../showcase/scripts/exclusive.sh frontend-build-products pnpm build:products && ENACT_JEST_BATCHED_MARKER=1 exec ../showcase/scripts/run_frontend_tests.sh @{targets_file}'"}]
	}
}

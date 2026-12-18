package replay

pipeline: components: frontend: {
	name:        "frontend"
	kind:        "service"
	root:        "frontend"
	depends_on:  ["js-root", "quill", "replay_shared", "hogvm"]
	technology:  "typescript"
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
		"bin",
	]
	target_scope: tests: ["frontend/src/**/*.test.ts", "frontend/src/**/*.test.tsx"]
	shards: 8
	resources: {cpus: 4, memory_mb: 6144}
	test: #"bash -c 'pnpm build:products && args=(); for t in "$@"; do args+=("${t#frontend/}"); done; exec pnpm exec jest --forceExit --maxWorkers=3 "${args[@]}"' _ {targets}"#
}
// gh-hosted verification

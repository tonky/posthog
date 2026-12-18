package replay

pipeline: components: mcp: {
	name:        "mcp"
	kind:        "service"
	root:        "services/mcp"
	depends_on:  ["js-root", "quill", "frontend"]
	technology:  "typescript"
	watch_paths: ["services/mcp/**", ".enact/comp_mcp.cue"]
	workspace_scope: include: ["services/mcp", "frontend", "products", "packages/quill", "packages/llm-normalizer", "patches", "bin"]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: tests: ["services/mcp/tests/unit/**/*.test.ts"]
	shards: 4
	record_resources: resources
	resources: {cpus: 4, memory_mb: 4096}
	lint: "pnpm --filter=@posthog/mcp lint"
	test: "bash -c 'pnpm --filter @posthog/quill-charts build && exec ../../.enact/vitest/vitest.sh run --testTimeout=30000 {relative_targets}'"
}

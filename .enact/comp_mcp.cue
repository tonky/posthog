package replay

pipeline: components: mcp: {
	name:        "mcp"
	kind:        "service"
	root:        "services/mcp"
	depends_on:  ["js-root", "quill", "frontend"]
	technology:  "typescript"
	watch_paths: ["services/mcp/**", ".enact/comp_mcp.cue"]
	workspace_scope: include: ["services/mcp", "frontend", "products", "packages/quill", "packages/llm-normalizer", "patches", "bin"]
	target_scope: tests: ["services/mcp/tests/unit/**/*.test.ts"]
	shards: 4
	resources: {cpus: 4, memory_mb: 4096}
	lint: "pnpm --filter=@posthog/mcp lint"
	test: #"bash -c '[ -d ../../packages/quill/packages/charts/dist ] || pnpm --filter @posthog/quill-charts build; args=(); for t in "$@"; do args+=("${t#services/mcp/}"); done; exec pnpm exec vitest run "${args[@]}"' _ {targets}"#
}

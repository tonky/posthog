package replay

pipeline: components: agent: {
	name:        "agent"
	kind:        "service"
	root:        "packages/agent"
	depends_on:  ["js-root"]
	technology:  "typescript"
	watch_paths: ["packages/agent/**", ".enact/comp_agent.cue"]
	workspace_scope: include: ["packages/agent", "patches", "bin"]
	shards: 1
	resources: {cpus: 4, memory_mb: 6144}
	test: "bash -c 'unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0; pnpm install --frozen-lockfile --prefer-offline --trust-lockfile && pnpm test'"
}
// gh-hosted verification

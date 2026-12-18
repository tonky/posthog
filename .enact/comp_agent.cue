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
	test: "GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.com bash -c 'pnpm install --frozen-lockfile --prefer-offline --trust-lockfile && pnpm test'"
}

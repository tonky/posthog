package replay

// Complete remaining 510 partial + agent in single-attempt 512 MiB pass (77c6e55662).

pipeline: components: agent: {
	name:        "agent"
	kind:        "service"
	root:        "packages/agent"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["packages/agent/**", ".enact/comp_agent.cue", ".enact/vitest/**", "showcase/scripts/agent_vitest.sh"]
	workspace_scope: include: ["packages/agent", "showcase/scripts", "patches", "bin"]
	recorder:    "own_linux"
	recorded_by: ["enact-node"]
	target_scope: {
		full_component_paths: [
			"showcase/scripts/agent_vitest.sh",
			".enact/vitest/vitest.sh",
		]
		tests: [
			"packages/agent/packages/*/src/**/*.test.ts",
			"packages/agent/packages/*/src/**/*.test.tsx",
			"packages/agent/apps/*/src/**/*.test.ts",
			"packages/agent/apps/*/src/**/*.test.tsx",
		]
	}
	shards: 1
	record_resources: {cpus: 3, memory_mb: 4096}
	resources: {cpus: 3, memory_mb: 2560}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "bash -c 'unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0; pnpm install --frozen-lockfile --prefer-offline --trust-lockfile && pnpm build && exec ../../showcase/scripts/agent_vitest.sh {relative_targets}'"}]
	}
}

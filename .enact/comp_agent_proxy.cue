package replay

pipeline: components: agent_proxy: {
	name:        "agent_proxy"
	kind:        "service"
	root:        "services/agent-proxy"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["services/agent-proxy/**", "ee/hogai/sandbox/turn_event_contract.json", ".enact/comp_agent_proxy.cue"]
	workspace_scope: include: ["services/agent-proxy", "ee/hogai/sandbox", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["services/agent-proxy/tests/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	lint:      "pnpm --filter=@posthog/agent-proxy lint"
	typecheck: "pnpm --filter=@posthog/agent-proxy typecheck"
	build:     "pnpm --filter=@posthog/agent-proxy build"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'exec pnpm exec vitest run "${@#services/agent-proxy/}"' _ {targets}"#}]
	}
}

package replay

pipeline: components: oauth_proxy: {
	name:        "oauth_proxy"
	kind:        "service"
	root:        "services/oauth-proxy"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["services/oauth-proxy/**", ".enact/comp_oauth_proxy.cue"]
	workspace_scope: include: ["services/oauth-proxy", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["services/oauth-proxy/tests/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	typecheck: "pnpm --filter=@posthog/auth-proxy typecheck"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'exec ./node_modules/.bin/vitest run "${@#services/oauth-proxy/}"' _ {targets}"#}]
	}
}

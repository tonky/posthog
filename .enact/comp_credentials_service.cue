package replay

pipeline: components: credentials_service: {
	name:        "credentials_service"
	kind:        "service"
	root:        "services/credentials-service"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["services/credentials-service/**", "posthog/integrations/catalogue_generated.json", ".enact/comp_credentials_service.cue"]
	workspace_scope: include: ["services/credentials-service", "posthog/integrations", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["services/credentials-service/tests/unit/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	lint:      "pnpm --filter=@posthog/credentials-service lint"
	typecheck: "pnpm --filter=@posthog/credentials-service typecheck"
	build:     "pnpm --filter=@posthog/credentials-service build"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'args=(); for t in "$@"; do args+=("${t#services/credentials-service/}"); done; [ ${#args[@]} -eq 0 ] && args=(tests/unit); exec pnpm exec vitest run "${args[@]}"' _ {targets}"#}]
	}
}

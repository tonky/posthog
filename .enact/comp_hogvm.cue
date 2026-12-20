package replay

pipeline: components: hogvm: {
	name:        "hogvm"
	kind:        "library"
	root:        "common/hogvm/typescript"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["common/hogvm/**", ".enact/comp_hogvm.cue"]
	workspace_scope: include: ["common/hogvm", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["common/hogvm/typescript/src/__tests__/**/*.test.ts"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	typecheck: "pnpm --filter=@posthog/hogvm typecheck"
	build:     "pnpm --filter=@posthog/hogvm build"
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'args=(); for t in "$@"; do args+=("${t#common/hogvm/typescript/}"); done; exec pnpm exec jest --runInBand --forceExit "${args[@]}"' _ {targets}"#}]
	}
}

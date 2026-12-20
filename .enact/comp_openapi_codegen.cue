package replay

pipeline: components: openapi_codegen: {
	name:        "openapi_codegen"
	kind:        "library"
	root:        "tools/openapi-codegen"
	depends_on:  ["js-root"]
	technology:       "typescript"
	environment_file: ".enact/env/node/enve.cue"
	watch_paths: ["tools/openapi-codegen/**", ".enact/comp_openapi_codegen.cue"]
	workspace_scope: include: ["tools/openapi-codegen", "patches", "bin"]
	recorder: "trace"
	target_scope: tests: ["tools/openapi-codegen/tests/**/*.test.mjs"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'exec pnpm exec vitest run "${@#tools/openapi-codegen/}"' _ {targets}"#}]
	}
}

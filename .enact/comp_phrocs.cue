package replay

pipeline: components: phrocs: {
	name:        "phrocs"
	kind:        "service"
	root:        "tools/phrocs"
	depends_on:  ["go-root"]
	technology:       "go"
	environment_file: ".enact/env/go/enve.cue"
	watch_paths: ["tools/phrocs/**", ".enact/comp_phrocs.cue", ".enact/env/go/**", "showcase/scripts/run_go_tests.sh"]
	workspace_scope: include: ["tools/phrocs", "showcase/scripts", "bin", ".enact/env/go"]
	recorder: "trace"
	target_scope: tests: ["tools/phrocs/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "../../showcase/scripts/run_go_tests.sh {targets}"}]
	}
}

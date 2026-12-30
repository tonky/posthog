package replay

pipeline: components: livestream: {
	name:        "livestream"
	kind:        "service"
	root:        "livestream"
	depends_on:  ["go-root"]
	technology:       "go"
	environment_file: ".enact/env/go/enve.cue"
	watch_paths: ["livestream/**", ".enact/comp_livestream.cue", ".enact/env/go/**", "showcase/scripts/run_go_tests.sh"]
	workspace_scope: include: ["livestream", "showcase/scripts", "bin", ".enact/env/go"]
	recorder: "trace"
	target_scope: tests: ["livestream/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 4, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "GOFLAGS=-p=2 ../showcase/scripts/run_go_tests.sh {targets}"}]
	}
}

package replay

pipeline: components: livestream: {
	name:        "livestream"
	kind:        "service"
	root:        "livestream"
	depends_on:  ["root"]
	technology:  "go"
	watch_paths: ["livestream/**", ".enact/comp_livestream.cue"]
	workspace_scope: include: ["livestream", "showcase/scripts", "bin"]
	recorder: "trace"
	target_scope: tests: ["livestream/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 4, memory_mb: 2048}
	test: "GOFLAGS=-p=2 ../showcase/scripts/run_go_tests.sh {targets}"
}

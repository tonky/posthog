package replay

pipeline: components: egress_proxy: {
	name:        "egress_proxy"
	kind:        "service"
	root:        "products/tasks/services/egress-proxy"
	depends_on:  ["go-root"]
	technology:       "go"
	environment_file: ".enact/env/go/enve.cue"
	watch_paths: ["products/tasks/services/egress-proxy/**", ".enact/comp_egress_proxy.cue", ".enact/env/go/**", "showcase/scripts/run_go_tests.sh"]
	workspace_scope: include: ["products/tasks/services/egress-proxy", "showcase/scripts", "bin", ".enact/env/go"]
	recorder: "trace"
	target_scope: tests: ["products/tasks/services/egress-proxy/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "../../../../showcase/scripts/run_go_tests.sh {targets}"}]
	}
}

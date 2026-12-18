package replay

pipeline: components: egress_proxy: {
	name:        "egress_proxy"
	kind:        "service"
	root:        "products/tasks/services/egress-proxy"
	depends_on:  ["root"]
	technology:  "go"
	watch_paths: ["products/tasks/services/egress-proxy/**", ".enact/comp_egress_proxy.cue"]
	workspace_scope: include: ["products/tasks/services/egress-proxy", "showcase/scripts", "bin"]
	recorder: "trace"
	target_scope: tests: ["products/tasks/services/egress-proxy/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: "../../../../showcase/scripts/run_go_tests.sh {targets}"}]
	}
}

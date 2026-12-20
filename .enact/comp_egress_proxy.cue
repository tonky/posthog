package replay

pipeline: components: egress_proxy: {
	name:        "egress_proxy"
	kind:        "service"
	root:        "products/tasks/services/egress-proxy"
	depends_on:  ["root"]
	technology:       "go"
	environment_file: ".enact/env/go/enve.cue"
	watch_paths: ["products/tasks/services/egress-proxy/**", ".enact/comp_egress_proxy.cue", ".enact/env/go/**"]
	workspace_scope: include: ["products/tasks/services/egress-proxy", "showcase/scripts", "bin", ".enact/env/go"]
	recorder: "trace"
	target_scope: tests: ["products/tasks/services/egress-proxy/**/*_test.go"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		// Go targets are pkg::TestName while outcomes/step.rs credits *_test.go; disable pass-reuse until fixed.
		pr_pass_reuse: false
		tasks: [{command: "../../../../showcase/scripts/run_go_tests.sh {targets}"}]
	}
}

package replay

pipeline: components: stripe_mock: {
	name:        "stripe_mock"
	kind:        "service"
	root:        "services/stripe-mock"
	depends_on:  ["py-root"]
	technology:  "python"
	watch_paths: ["services/stripe-mock/**", ".enact/comp_stripe_mock.cue"]
	workspace_scope: include: ["services/stripe-mock", "bin"]
	recorder: "trace"
	target_scope: tests: ["services/stripe-mock/tests/test_*.py"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'args=(); for t in "$@"; do args+=("${t#services/stripe-mock/}"); done; [ ${#args[@]} -eq 0 ] && args=(tests); exec uv run --extra test --frozen pytest "${args[@]}"' _ {targets}"#}]
	}
}

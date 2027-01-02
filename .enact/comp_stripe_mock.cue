package replay

pipeline: components: stripe_mock: {
	name:        "stripe_mock"
	kind:        "service"
	root:             "services/stripe-mock"
	depends_on:       ["py-root"]
	technology:       "python"
	environment_file: ".enact/env/py-uv/enve.cue"
	watch_paths: ["services/stripe-mock/**", ".enact/comp_stripe_mock.cue", ".enact/env/py-uv/**"]
	workspace_scope: include: ["services/stripe-mock", "bin", ".enact/env/py-uv"]
	recorder: "trace"
	target_scope: tests: ["services/stripe-mock/tests/test_*.py"]
	record_resources: resources
	resources: {cpus: 2, memory_mb: 2048}
	jobs: test: {
		pr_pass_reuse: true
		tasks: [{command: #"bash -c 'if [ -f ../../.enact/state/py-wheelhouse/.restored-reqs.txt ] && [ ! -d .venv ]; then uv venv --python "$(command -v python3)" .venv && uv pip install --python .venv/bin/python --offline --no-index --find-links ../../.enact/state/py-wheelhouse --no-deps -r ../../.enact/state/py-wheelhouse/.restored-reqs.txt; fi; args=(); for t in "$@"; do args+=("${t#services/stripe-mock/}"); done; [ ${#args[@]} -eq 0 ] && args=(tests); if [ -x .venv/bin/pytest ]; then PYTHONPATH=src exec .venv/bin/pytest -v "${args[@]}"; else exec uv run --python "$(command -v python3)" --extra test --frozen pytest -v "${args[@]}"; fi' _ {targets}"#}]
	}
}

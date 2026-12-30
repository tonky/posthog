package replay

pipeline: components: {
	"py_experiments": {
		name:             "py_experiments"
		title:            "PostHog Experiments backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/experiments/backend/**",
			"products/experiments/stats/**",
			"products/experiments/skills/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_experiments.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py",
		]
		recorder:         "own"
		shards:           3
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/experiments/backend"
			tests: [
				"products/experiments/backend/**/test_*.py",
				"products/experiments/backend/**/*_test.py",
				"products/experiments/stats/tests/**/test_*.py",
			]
			exclude: [
				"products/experiments/backend/temporal/recalculation/test_helpers.py",
			]
			not_run: [
				{
					tests:  ["products/experiments/backend/temporal/recalculation/test_helpers.py"]
					reason: "Shared helper module declaring zero test functions or classes; imported by adjacent test_activities.py, test_progress.py, and test_run_state.py."
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/experiments/backend products/experiments/stats/tests; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs"]
			}]
		}
		uses: _pyBackendServices
	}
}

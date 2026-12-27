package replay

pipeline: components: {
	"py_feature_flags": {
		name:             "py_feature_flags"
		title:            "PostHog Feature Flags backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/feature_flags/backend/**",
			"rust/feature-flags/tests/fixtures/flags_cache_config_formats.json",
			"rust/feature-flags/tests/fixtures/flags_cache_invalidation_v1.json",
			"rust/feature-flags/tests/fixtures/flags_cache_invalidation_v1_cohort.json",
			"rust/feature-flags/tests/fixtures/flags_cache_invalidation_v1_refresh.json",
			"rust/feature-flags/tests/fixtures/flags_cache_invalidation_v1_shadow.json",
			"rust/feature-flags/tests/fixtures/hypercache_contract.json",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_feature_flags.cue",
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
		shards:           2
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/feature_flags/backend"
			tests: [
				"products/feature_flags/backend/**/test_*.py",
				"products/feature_flags/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/feature_flags/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs"]
			}]
		}
		uses: _pyBackendServices
	}
}

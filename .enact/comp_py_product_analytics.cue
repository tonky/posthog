package replay

pipeline: components: {
	"py_product_analytics": {
		name:             "py_product_analytics"
		title:            "PostHog Product Analytics backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/product_analytics/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_product_analytics.cue",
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
		shards:           4
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/product_analytics/backend"
			tests: [
				"products/product_analytics/backend/**/test_*.py",
				"products/product_analytics/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			reviewed_skips: [
				{
					file: "products/product_analytics/backend/hogql_queries/funnels/test/test_funnel.py"
					reasons: [#"Using "Other" as a breakdown is not yet implemented in HogQL Actors Queries"#]
				},
				{
					file: "products/product_analytics/backend/hogql_queries/funnels/test/test_funnel_unordered.py"
					reasons: [#"Using "Other" as a breakdown is not yet implemented in HogQL Actors Queries"#]
				},
				{
					file: "products/product_analytics/backend/hogql_queries/funnels/test/test_funnel_strict.py"
					reasons: [#"Using "Other" as a breakdown is not yet implemented in HogQL Actors Queries"#]
				},
			]
			tasks: [{
				command:          "bash -c 'if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/product_analytics/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs"]
			}]
		}
		uses: _pyBackendServices
	}
}

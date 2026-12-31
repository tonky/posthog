package replay

pipeline: components: {
	"warehouse_sources": {
		name:             "warehouse_sources"
		title:            "Warehouse source vendors (pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-uv/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src"]
		watch_paths: [
			"products/warehouse_sources/sources/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_warehouse_sources.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products/db_routing.yaml", "products/*/backend", "products/warehouse_sources", "common",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py-uv",
		]
		recorder:         "own"
		shards:           4
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       8
		shard_groups:     {by: "products/warehouse_sources/sources/*/", overhead_s: 0}
		resources:        {cpus: 2.0, memory_mb: 3072}
		record_resources: {cpus: 2.0, memory_mb: 3072}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"products/warehouse_sources/sources/**/test_*.py",
				"products/warehouse_sources/sources/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			pr_pass_reuse: true
			tasks: [{
				command:          "bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         []
			}]
		}
	}
}

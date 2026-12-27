package replay

import "enact.dev/schema"

pipeline: components: {
	"py_warehouse_data": {
		name:             "py_warehouse_data"
		title:            "PostHog Warehouse & Data products backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/data_modeling/backend/**",
			"products/managed_warehouse/backend/**",
			"products/data_quality/backend/**",
			"products/data_catalog/backend/**",
			"products/data_catalog/scripts/**",
			"products/warehouse_sources_queue/backend/**",
			"products/managed_migrations/backend/**",
			"products/data_tools/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/scripts/pytest_warehouse_s3_endpoint.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_warehouse_data.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           4
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/data_modeling/backend"
			tests: [
				"products/data_modeling/backend/**/test_*.py",
				"products/data_modeling/backend/**/*_test.py",
				"products/managed_warehouse/backend/**/test_*.py",
				"products/managed_warehouse/backend/**/*_test.py",
				"products/data_quality/backend/**/test_*.py",
				"products/data_quality/backend/**/*_test.py",
				"products/data_catalog/backend/**/test_*.py",
				"products/data_catalog/backend/**/*_test.py",
				"products/data_catalog/scripts/**/test_*.py",
				"products/warehouse_sources_queue/backend/**/test_*.py",
				"products/warehouse_sources_queue/backend/**/*_test.py",
				"products/managed_migrations/backend/**/test_*.py",
				"products/managed_migrations/backend/**/*_test.py",
				"products/data_tools/backend/**/test_*.py",
				"products/data_tools/backend/**/*_test.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'export PYTHONPATH=\"$PWD/showcase/scripts:${PYTHONPATH:-}\"; export PYTEST_ADDOPTS=\"-p pytest_warehouse_s3_endpoint ${PYTEST_ADDOPTS:-}\"; if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/data_modeling/backend products/managed_warehouse/backend products/data_quality/backend products/data_catalog/backend products/data_catalog/scripts products/warehouse_sources_queue/backend products/managed_migrations/backend products/data_tools/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs", "temporal"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
			{protocol: schema.#Protocol.Http, target: pipeline.services.temporal},
		]
	}
}

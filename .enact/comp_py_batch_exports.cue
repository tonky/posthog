package replay

import "enact.dev/schema"

pipeline: components: {
	"py_batch_exports": {
		name:             "py_batch_exports"
		title:            "PostHog Batch Exports backend (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-full/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/batch_exports/backend/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_py_batch_exports.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-full",
		]
		recorder:         "own"
		shards:           2
		resources:        {cpus: 2, memory_mb: 4096}
		record_resources: {cpus: 2, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			default_target: "products/batch_exports/backend"
			tests: [
				"products/batch_exports/backend/**/test_*.py",
				"products/batch_exports/backend/**/*_test.py",
			]
			exclude: [
				// Owned by the dedicated py_batch_exports_temporal suite (disjoint scopes; both watch backend/**).
				"products/batch_exports/backend/tests/temporal/**",
			]
			not_run: [
				{
					tests: [
						"products/batch_exports/backend/tests/destination_tests/test_bigquery_destination_tests.py",
						"products/batch_exports/backend/tests/destination_tests/test_databricks_destination_tests.py",
						"products/batch_exports/backend/tests/destination_tests/test_snowflake_destination_tests.py",
					]
					reason: "Need live cloud credentials this CI doesn't have. posthog/conftest.py deselects every test in them."
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "bash -c 'export BATCH_EXPORTS_TASK_QUEUE=\"batch-exports-shard-${ENACT_SHARD_INDEX:-1}\"; if [ \"$1\" = \"@\" ]; then exec bash showcase/scripts/run_sharded_pytest.sh products/batch_exports/backend; else exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"; fi' _ @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "kafka", "seaweedfs", "temporal", "azurite"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
			{protocol: schema.#Protocol.Http, target: pipeline.services.temporal},
			{protocol: schema.#Protocol.Http, target: pipeline.services.azurite},
		]
	}
}

package replay

import "enact.dev/schema"

pipeline: components: {
	"py_batch_exports_temporal": {
		name:             "py_batch_exports_temporal"
		title:            "PostHog Batch Exports Temporal destination workflows (Django/pytest)"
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
			".enact/comp_py_batch_exports_temporal.cue",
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
		shards:           4
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       8
		resources:        {cpus: 2, memory_mb: 5120}
		record_resources: {cpus: 2, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"products/batch_exports/backend/tests/temporal/**/test_*.py",
				"products/batch_exports/backend/tests/temporal/**/*_test.py",
			]
			// Every test in these is marked `requires_vendor_credentials`, which `posthog/conftest.py`
			// deselects in CI: they never report a result, so nothing can prove the shard ran whole.
			// Upstream runs the Snowflake ones in ci-warehouse-destinations.yml, with credentials.
			not_run: [{
				tests: [
					"products/batch_exports/backend/tests/temporal/destinations/azure_blob/test_workflow_with_azure_account.py",
					"products/batch_exports/backend/tests/temporal/destinations/bigquery/test_activity.py",
					"products/batch_exports/backend/tests/temporal/destinations/bigquery/test_workflow.py",
					"products/batch_exports/backend/tests/temporal/destinations/databricks/test_workflow.py",
					"products/batch_exports/backend/tests/temporal/destinations/file_download/test_file_download_activity.py",
					"products/batch_exports/backend/tests/temporal/destinations/redshift/test_copy_activity.py",
					"products/batch_exports/backend/tests/temporal/destinations/s3/test_activity_with_gcs_bucket.py",
					"products/batch_exports/backend/tests/temporal/destinations/s3/test_activity_with_role_assumption.py",
					"products/batch_exports/backend/tests/temporal/destinations/s3/test_workflow_with_gcs_bucket.py",
					"products/batch_exports/backend/tests/temporal/destinations/s3/test_workflow_with_s3_bucket.py",
					"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_activity_e2e.py",
					"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_client.py",
					"products/batch_exports/backend/tests/temporal/destinations/snowflake/test_workflow_e2e.py",
				]
				reason: "Need live cloud credentials this CI doesn't have; posthog/conftest.py deselects every test in them"
			}]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			reviewed_skips: [
				{
					file: "products/batch_exports/backend/tests/temporal/pipeline/test_internal_stage.py"
					reasons: [
						"No need to test backfill within last 6 days for non-backfill",
						"A backfill's table depends on its start, not on when its run ends",
					]
				},
				{
					file: "products/batch_exports/backend/tests/temporal/destinations/postgres/test_activity.py"
					reasons: [
						"Unnecessary test case as persons batch export is not affected by 'exclude_events'",
						"Unnecessary test case as sessions batch export is not affected by 'exclude_events'",
					]
				},
				{
					file: "products/batch_exports/backend/tests/temporal/destinations/postgres/test_workflow.py"
					reasons: [
						"Unnecessary test case as person batch export is not affected by 'exclude_events'",
					]
				},
			]
			tasks: [{
				// Every export starts new worker processes. Without compiled files, which a fresh
				// checkout lacks, each compiles thousands of modules again (~14 s on a CI runner).
				command:          "bash -c 'export BATCH_EXPORTS_TASK_QUEUE=\"batch-exports-temporal-shard-${ENACT_SHARD_INDEX:-1}\"; if [ -n \"${ENVE_SERVICE_AZURITE_PORT:-}\" ]; then export AZURITE_URL=\"http://127.0.0.1:${ENVE_SERVICE_AZURITE_PORT}\" AZURITE_PORT=\"${ENVE_SERVICE_AZURITE_PORT}\"; fi; export PYTHONDONTWRITEBYTECODE=; exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"' _ @{targets_file}"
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

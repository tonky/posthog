package replay

import "enact.dev/schema"

pipeline: components: {
	"py_warehouse_sources_catalog": {
		name:             "py_warehouse_sources_catalog"
		title:            "PostHog Warehouse Sources catalog & e2e (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"products/warehouse_sources/backend/**",
			"products/warehouse_sources/skills/**",
			// test_source_catalog_invariants.py uses SourceIconFinder on source icons and frontend/public.
			"products/warehouse_sources/sources/*/icon.png",
			"frontend/public/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/scripts/pytest_warehouse_s3_endpoint.py",
			"showcase/scripts/pytest_warehouse_catalog_no_docker.py",
			"showcase/pytest_plugins/**",
			// test_stripe_source.py compares the source's permissions with this manifest.
			"services/stripe-app/stripe-app.json",
			".enact/comp_py_warehouse_sources_catalog.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/public", "frontend/src/products.json", "frontend/src/queries/schema.json",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"services/stripe-app/stripe-app.json",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py", ".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           2
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       4
		resources:        {cpus: 2, memory_mb: 5120}
		record_resources: {cpus: 2, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"products/warehouse_sources/backend/temporal/data_imports/sources/tests/**/test_*.py",
				"products/warehouse_sources/backend/temporal/data_imports/sources/tests/**/*_test.py",
				"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/**/test_*.py",
				"products/warehouse_sources/backend/temporal/data_imports/tests/e2e/**/*_test.py",
				"products/warehouse_sources/backend/migration/catalog/tests/test_catalog.py",
				"products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_credential_auth_type.py",
				"products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_credential_kind.py",
				"products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_resumable.py",
				"products/warehouse_sources/backend/temporal/data_imports/workflow_activities/tests/test_import_data_sync.py",
				"products/warehouse_sources/backend/tests/api/test_external_data_source.py",
				"products/warehouse_sources/backend/tests/api/test_public_source_configs.py",
				"products/warehouse_sources/backend/tests/api/test_external_data_source_end_to_end.py",
				// Invoke load_all_sources() via SourceRegistry; owned here so py_warehouse_sources shards
				// never inherit ~6,336 warehouse source modules into unrelated tests.
				"products/warehouse_sources/backend/temporal/data_imports/sources/common/test/test_aws_auth.py",
				"products/warehouse_sources/backend/tests/api/test_external_data_schema.py",
				"products/warehouse_sources/backend/tests/api/test_schema_discovery_executor.py",
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			reviewed_skips: [
				{
					file: "products/warehouse_sources/backend/temporal/data_imports/sources/tests/test_job_input_classification_invariants.py"
					reasons: ["source holds no credential reference"]
				},
				{
					file: "products/warehouse_sources/backend/temporal/data_imports/tests/e2e/test_end_to_end.py"
					reasons: ["Requires Docker/testcontainers MySQL daemon (absent in daemonless Enact)"]
				},
				{
					file: "products/warehouse_sources/backend/temporal/data_imports/tests/e2e/test_mysql_source.py"
					reasons: ["Requires Docker/testcontainers MySQL daemon (absent in daemonless Enact)"]
				},
			]
			tasks: [{
				command:          "bash -c 'export PYTHONPATH=\"$PWD/showcase/scripts:${PYTHONPATH:-}\"; export AWS_S3_ALLOW_UNSAFE_RENAME=true; export PYTEST_ADDOPTS=\"-p pytest_warehouse_s3_endpoint -p pytest_warehouse_catalog_no_docker ${PYTEST_ADDOPTS:-}\"; exec bash showcase/scripts/run_sharded_pytest.sh \"$1\"' _ @{targets_file}"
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

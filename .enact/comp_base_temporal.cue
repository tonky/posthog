package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"base_temporal": {
		name:             "base_temporal"
		title:            "PostHog Temporal Workflows (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py-temporal/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"posthog/temporal/**",
			"posthog/api/test/test_team_deletion.py",
			"posthog/management/commands/test/test_rotate_temporal_schedule_encryption_key.py",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_base_temporal.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin", ".enact/env/py",
			".enact/env/py-temporal",
		]
		recorder:         "own"
		shards:           8
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       10
		resources:        {cpus: 2.0, memory_mb: 5120}
		record_resources: {cpus: 2.0, memory_mb: 5120}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			placeholder_files: _pyPlaceholderFiles
			tests: [
				"posthog/temporal/**/test_*.py",
				"posthog/temporal/**/*_test.py",
				"posthog/api/test/test_team_deletion.py",
				"posthog/management/commands/test/test_rotate_temporal_schedule_encryption_key.py",
			]
			not_run: [
				{
					tests: [
						"posthog/temporal/ingestion_acceptance_test/test_cases_discovery.py",
						"posthog/temporal/common/test_utils.py",
					]
					reason: "Holds no tests. Pytest collects zero items."
				},
			]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			reviewed_skips: [
				{
					file: "posthog/temporal/tests/common/test_error_tracking.py"
					reasons: ["Skipping test because fail is False and capture_additional_properties is True"]
				},
			]
			tasks: [{
				command:          "ENACT_PYTEST_XDIST_WORKERS=1 bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "seaweedfs", "kafka", "temporal"]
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

package replay

import (
	"enact.dev/schema"
)

pipeline: components: {
	"base_models": {
		name:             "base_models"
		title:            "PostHog Models (Django/pytest)"
		kind:             "service"
		technology:       "python"
		environment_file: ".enact/env/py/enve.cue"
		root:             "."
		depends_on:       ["py-root", "base_src", "test_db"]
		watch_paths: [
			"posthog/models/**",
			"showcase/scripts/run_sharded_pytest.sh",
			"showcase/scripts/compiled_modules.py",
			"showcase/scripts/run_sharded_pytest.py",
			"showcase/scripts/product_pytest.py",
			"showcase/pytest_plugins/**",
			".enact/comp_base_models.cue",
		]
		workspace_scope: include: [
			"posthog", "ee", "products", "common", "rust",
			"packages/owners-yaml", "packages/personhog-proto",
			"tools/hogli", "tools/hogli-commands",
			"frontend/src/products.json", "frontend/src/queries/schema.json",
			"services/mcp/schema",
			"conftest.py", "manage.py", "pyproject.toml", "uv.lock",
			"docker", "infra", "showcase/scripts", "showcase/pytest_plugins", "bin",
			".enact/env/py",
		]
		recorder:         "own"
		shards:           4
		// Its command needs a list of tests, which a suite run whole does not get.
		min_shards:       2
		max_shards:       6
		resources:        {cpus: 2.0, memory_mb: 4096}
		record_resources: {cpus: 2.0, memory_mb: 4096}
		target_scope: {
			full_component_paths: _pyFullComponentPaths
			tests: [
				"posthog/models/**/test_*.py",
				"posthog/models/**/*_test.py",
			]
			// Helper module matching `test_*.py` with no tests: pytest collects nothing, so the
			// shard could never prove its roster and its receipt would stay unbound.
			exclude: ["posthog/models/ai_events/test_util.py"]
			fallback: "none"
		}
		jobs: test: {
			needs:         ["test_db:template"]
			pr_pass_reuse: true
			tasks: [{
				command:          "ENACT_PYTEST_XDIST_WORKERS=1 bash showcase/scripts/run_sharded_pytest.sh @{targets_file}"
				timeout:          "30m"
				error_exit_codes: [2, 3, 4, 5]
				services:         ["postgres", "redis", "clickhouse", "seaweedfs", "kafka"]
			}]
		}
		uses: [
			{protocol: schema.#Protocol.Sql, target: pipeline.services.postgres},
			{protocol: schema.#Protocol.Redis, target: pipeline.services.redis},
			{protocol: schema.#Protocol.Http, target: pipeline.services.clickhouse},
			{protocol: schema.#Protocol.Http, target: pipeline.services.seaweedfs},
			{protocol: schema.#Protocol.Kafka, target: pipeline.services.kafka},
		]
	}
}
